"""Bulk write path of the product import.

The importer has already loaded and validated everything, so this applies the plan with batched
Core statements (no per-row lookups, no ORM objects in the identity map). It writes exactly what
the catalogue and pricing services write, built from the same helpers (search text, audit
payloads), and takes the same locks: existing products are locked FOR UPDATE before they change.
Before any product it takes the supply lock exclusively (R24): the supply import (suppliers/
supply_csv.py) locks products in two passes, so the two imports must not run side by side.
"""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, insert, select, update

from supermarket.audit import service as audit
from supermarket.catalogue.csv_io import ProductRow
from supermarket.catalogue.models import Barcode, Product
from supermarket.catalogue.service import (
    UNIT_TYPE_IN_USE,
    barcode_audit_after,
    build_search_text,
    get_or_create_category_path,
    product_snapshot,
    supplied_products,
)
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.pricing.models import Price
from supermarket.pricing.service import price_snapshot
from supermarket.stock.models import StockMovement
from supermarket.stores.models import Store
from supermarket.suppliers.service import lock_all_supply

WRITE_CHUNK = 2000
LOCK_CHUNK = 5000

CategoryKey = tuple[UUID | None, str]  # (parent id, lower-cased default-locale name)


@dataclass
class Existing:
    id: UUID
    sku: str
    name: dict[str, str]
    brand: str | None
    category_id: UUID | None
    unit_type: str
    tax_class_id: UUID
    status: str
    plu: str | None
    track_expiry: bool | None  # never changed by the import; for the audit payload


@dataclass
class Plan:
    row: ProductRow
    existing: Existing | None
    tax_id: UUID | None = None
    patch: dict[str, Any] = field(default_factory=dict)  # product fields that change
    new_barcodes: list[str] = field(default_factory=list)
    price_minor: int | None = None  # set only when the price changes


def lookup_category(path: list[str], known: dict[CategoryKey, UUID]) -> UUID | None:
    """The existing category a path points at, or None if any step would have to be created."""
    parent: UUID | None = None
    for segment in path:
        parent = known.get((parent, segment.lower()))
        if parent is None:
            return None
    return parent


def diff_plan(plan: Plan, ex: Existing, category_of: Callable[[list[str]], UUID | None]) -> None:
    """Fill plan.patch with the fields the row would change on `ex`."""
    row = plan.row
    plan.patch = patch = {}
    merged = ex.name | row.names
    if merged != ex.name:
        patch["name"] = merged
    if row.brand is not None and row.brand != ex.brand:
        patch["brand"] = row.brand
    if row.plu is not None and row.plu != ex.plu:
        patch["plu"] = row.plu
    if row.unit_type is not None and row.unit_type != ex.unit_type:
        patch["unit_type"] = row.unit_type
    if plan.tax_id is not None and plan.tax_id != ex.tax_class_id:
        patch["tax_class_id"] = plan.tax_id
    if row.status is not None and row.status != ex.status:
        patch["status"] = row.status
    if row.category_path:
        found = category_of(row.category_path)
        if found is None or found != ex.category_id:
            patch["category_path"] = row.category_path


def _slices[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class _Categories:
    """Category ids by path: existing ones come from the preloaded map, missing ones are created
    once per distinct path through the service."""

    def __init__(self, ctx: Ctx, known: dict[CategoryKey, UUID]) -> None:
        self.ctx = ctx
        self.known = known
        self.by_path: dict[tuple[str, ...], UUID] = {}

    def __call__(self, path: list[str]) -> UUID:
        key = tuple(s.lower() for s in path)
        if key not in self.by_path:
            found = lookup_category(path, self.known)
            self.by_path[key] = (
                found if found is not None else get_or_create_category_path(self.ctx, path).id
            )
        return self.by_path[key]


def apply_plans(
    ctx: Ctx,
    plans: list[Plan],
    *,
    store: Store,
    tax_codes: dict[UUID, str],
    categories: dict[CategoryKey, UUID],
) -> None:
    lock_all_supply(ctx.session)
    category_of = _Categories(ctx, categories)
    # Existing products first, in id order over every chunk (then the new ones, in file order):
    # a price list being scheduled share-locks products in id order, so neither waits in a ring.
    existing = sorted(
        (p for p in plans if p.existing is not None),
        key=lambda p: p.existing.id,  # type: ignore[union-attr]
    )
    plans = existing + [p for p in plans if p.existing is None]
    for chunk in _slices(plans, WRITE_CHUNK):
        _write_chunk(ctx, chunk, store, tax_codes, category_of)
    ctx.session.expire_all()  # Core writes bypassed the ORM; drop anything cached


def _lock_and_refresh(
    ctx: Ctx, chunk: Sequence[Plan], category_of: Callable[[list[str]], UUID | None]
) -> None:
    """Lock the existing products about to change, re-read them, and recompute their patches."""
    changing = {p.existing.id: p for p in chunk if p.existing is not None and p.patch}
    ids = sorted(changing)
    for ids_chunk in _slices(ids, LOCK_CHUNK):
        t = Product.__table__.c
        rows = ctx.session.execute(
            select(
                t.id,
                t.sku,
                t.name,
                t.brand,
                t.category_id,
                t.unit_type,
                t.tax_class_id,
                t.status,
                t.plu,
                t.track_expiry,
            )
            .where(t.id.in_(ids_chunk))
            .order_by(t.id)
            .with_for_update()
        )
        fresh = {r.id: Existing(*r) for r in rows}
        for pid, plan in changing.items():
            if pid not in fresh or pid not in ids_chunk:
                continue
            plan.existing = fresh[pid]
            diff_plan(plan, plan.existing, category_of)
        locked = [
            pid for pid in ids_chunk if pid in changing and "unit_type" in changing[pid].patch
        ]
        if locked:
            moved = ctx.session.scalars(
                select(StockMovement.product_id)
                .where(StockMovement.product_id.in_(locked))
                .limit(1)
            ).first()
            if moved is not None:
                raise ValidationFailed(
                    "The unit type cannot change once the product has stock movements",
                    code="unit_type_locked",
                )
            if supplied_products(ctx.session, locked):
                raise Conflict(UNIT_TYPE_IN_USE, code="unit_type_in_use")


def _write_chunk(
    ctx: Ctx,
    chunk: Sequence[Plan],
    store: Store,
    tax_codes: dict[UUID, str],
    category_of: _Categories,
) -> None:
    now = ctx.clock.now()
    _lock_and_refresh(ctx, chunk, category_of)
    creates: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    barcodes: list[dict[str, Any]] = []
    prices: list[dict[str, Any]] = []
    trail: list[dict[str, Any]] = []

    def audit_entry(**kw: Any) -> None:
        trail.append(audit.entry_values(ctx, **kw))

    for plan in chunk:
        row, ex = plan.row, plan.existing
        if ex is None:
            assert plan.tax_id is not None and row.unit_type is not None and row.tax_class
            product_id = uuid7()
            sku, status = row.sku, row.status or "active"
            category_id = category_of(row.category_path) if row.category_path else None
            creates.append(
                {
                    "id": product_id,
                    "sku": sku,
                    "name": row.names,
                    "brand": row.brand,
                    "plu": row.plu,
                    "category_id": category_id,
                    "unit_type": row.unit_type,
                    "tax_class_id": plan.tax_id,
                    "status": status,
                    "search_text": build_search_text(sku, row.names, row.brand),
                    "created_at": now,
                    "updated_at": now,
                }
            )
            audit_entry(
                action="product.created",
                entity_type="product",
                entity_id=product_id,
                after=product_snapshot(
                    sku=sku,
                    name=row.names,
                    brand=row.brand,
                    plu=row.plu,
                    category_id=category_id,
                    unit_type=row.unit_type,
                    tax_class_code=row.tax_class,
                    status=status,
                    track_expiry=None,
                ),
            )
        else:
            product_id, sku = ex.id, ex.sku
            if plan.patch:
                patch = dict(plan.patch)
                if "category_path" in patch:
                    patch["category_id"] = category_of(patch.pop("category_path"))
                new = {
                    "name": ex.name,
                    "brand": ex.brand,
                    "plu": ex.plu,
                    "category_id": ex.category_id,
                    "unit_type": ex.unit_type,
                    "tax_class_id": ex.tax_class_id,
                    "status": ex.status,
                } | patch
                updates.append(
                    {
                        "b_id": ex.id,
                        **{f"b_{k}": v for k, v in new.items()},
                        "b_search_text": build_search_text(sku, new["name"], new["brand"]),
                        "b_updated_at": now,
                    }
                )
                audit_entry(
                    action="product.updated",
                    entity_type="product",
                    entity_id=ex.id,
                    before=product_snapshot(
                        sku=sku,
                        name=ex.name,
                        brand=ex.brand,
                        plu=ex.plu,
                        category_id=ex.category_id,
                        unit_type=ex.unit_type,
                        tax_class_code=tax_codes[ex.tax_class_id],
                        status=ex.status,
                        track_expiry=ex.track_expiry,
                    ),
                    after=product_snapshot(
                        sku=sku,
                        name=new["name"],
                        brand=new["brand"],
                        plu=new["plu"],
                        category_id=new["category_id"],
                        unit_type=new["unit_type"],
                        tax_class_code=tax_codes[new["tax_class_id"]],
                        status=new["status"],
                        track_expiry=ex.track_expiry,
                    ),
                )
        for code in plan.new_barcodes:
            barcodes.append({"code": code, "product_id": product_id, "created_at": now})
            audit_entry(
                action="barcode.added",
                entity_type="product",
                entity_id=product_id,
                after=barcode_audit_after(code, sku),
            )
        if plan.price_minor is not None:
            price_id = uuid7()
            prices.append(
                {
                    "id": price_id,
                    "product_id": product_id,
                    "store_id": store.id,
                    "amount_minor": plan.price_minor,
                    "effective_from": now,
                    "effective_to": None,
                    "created_by": ctx.actor.user_id,
                    "created_at": now,
                }
            )
            audit_entry(
                action="price.scheduled",
                entity_type="price",
                entity_id=price_id,
                after=price_snapshot(
                    product_id=product_id,
                    amount_minor=plan.price_minor,
                    effective_from=now,
                    effective_to=None,
                    cancelled_at=None,
                ),
            )
    session = ctx.session
    if creates:
        session.execute(insert(Product.__table__), creates)
    if updates:
        t = Product.__table__.c
        session.execute(
            update(Product.__table__)
            .where(t.id == bindparam("b_id"))
            .values(
                name=bindparam("b_name"),
                brand=bindparam("b_brand"),
                plu=bindparam("b_plu"),
                category_id=bindparam("b_category_id"),
                unit_type=bindparam("b_unit_type"),
                tax_class_id=bindparam("b_tax_class_id"),
                status=bindparam("b_status"),
                search_text=bindparam("b_search_text"),
                updated_at=bindparam("b_updated_at"),
            ),
            updates,
        )
    if barcodes:
        session.execute(insert(Barcode.__table__), barcodes)
    if prices:
        session.execute(insert(Price.__table__), prices)
    audit.record_many(ctx, trail)
