"""Product CSV import: validate the whole file against the database, then write in one go.

Lookups are batched (a bounded number of queries however many rows the file has); the writes go
through the catalogue and pricing services so audit and locking conventions stay in one place.
"""

import hashlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.csv_io import ProductRow, RowError, decode_csv_bytes, parse_product_csv
from supermarket.catalogue.models import Barcode, Category, Product
from supermarket.catalogue.service import (
    LOCALE_PATTERN,
    SKU_PATTERN,
    ProductInput,
    ProductPatch,
    add_barcode,
    create_product,
    get_or_create_category_path,
    update_product,
)
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.core.money import format_amount
from supermarket.pricing.models import TaxClass
from supermarket.pricing.service import current_prices, schedule_price
from supermarket.stock.models import StockMovement
from supermarket.stores.models import Store
from supermarket.stores.service import get_store

CHUNK = 5000
MAX_ERRORS = 1000


@dataclass
class ImportReport:
    valid: bool
    rows: int
    creates: int
    updates: int
    price_changes: int
    errors: list[RowError] = field(default_factory=list)


@dataclass
class _Existing:
    id: UUID
    sku: str
    name: dict[str, str]
    brand: str | None
    category_id: UUID | None
    unit_type: str
    tax_class_id: UUID
    status: str


@dataclass
class _Plan:
    row: ProductRow
    existing: _Existing | None
    patch: dict[str, Any] = field(default_factory=dict)  # ProductPatch fields that change
    new_barcodes: list[str] = field(default_factory=list)
    price_minor: int | None = None  # set only when the price changes


def _chunks[T](items: Sequence[T]) -> Iterator[Sequence[T]]:
    for i in range(0, len(items), CHUNK):
        yield items[i : i + CHUNK]


def _category_map(ctx: Ctx, locale: str) -> dict[tuple[UUID | None, str], UUID]:
    """(parent id, lower default-locale name) -> category id, for every category (one query)."""
    out: dict[tuple[UUID | None, str], UUID] = {}
    for cid, parent, name in ctx.session.execute(
        select(Category.id, Category.parent_id, Category.name[locale].astext)
    ):
        if name:
            out[(parent, name.lower())] = cid
    return out


def _resolve_category(path: list[str], known: dict[tuple[UUID | None, str], UUID]) -> UUID | None:
    """The existing category a path points at, or None if any step would have to be created."""
    parent: UUID | None = None
    for segment in path:
        parent = known.get((parent, segment.lower()))
        if parent is None:
            return None
    return parent


def _validate(
    ctx: Ctx, store: Store, rows: list[ProductRow], errors: list[RowError]
) -> list[_Plan]:
    session = ctx.session
    can_price = Permission.PRICES_EDIT in ctx.permissions

    def fail(row: ProductRow, column: str | None, code: str, message: str) -> None:
        if len(errors) < MAX_ERRORS:
            errors.append(RowError(row.line, column, code, message))

    tax_ids = {code: tid for code, tid in session.execute(select(TaxClass.code, TaxClass.id))}

    existing: dict[str, _Existing] = {}
    skus = [r.sku.lower() for r in rows]
    for chunk in _chunks(skus):
        for p in session.execute(
            select(
                Product.id,
                Product.sku,
                Product.name,
                Product.brand,
                Product.category_id,
                Product.unit_type,
                Product.tax_class_id,
                Product.status,
            ).where(func.lower(Product.sku).in_(chunk))
        ):
            existing[p.sku.lower()] = _Existing(*p)

    owners: dict[str, UUID] = {}
    codes = [c for r in rows for c in r.barcodes or []]
    for chunk in _chunks(codes):
        for code, owner in session.execute(
            select(Barcode.code, Barcode.product_id).where(Barcode.code.in_(chunk))
        ):
            owners[code] = owner

    categories = (
        _category_map(ctx, store.default_locale) if any(r.category_path for r in rows) else {}
    )

    plans: list[_Plan] = []
    for row in rows:
        plan = _Plan(row, existing.get(row.sku.lower()))
        plans.append(plan)
        ex = plan.existing
        ok = True
        if not SKU_PATTERN.fullmatch(row.sku):
            fail(row, "sku", "invalid_sku", "SKU must be 1 to 40 letters, digits, . - or _")
            ok = False
        for locale in row.names:
            if len(locale) > 35 or not LOCALE_PATTERN.fullmatch(locale):
                fail(row, "name", "invalid_locale", f"Invalid locale code {locale[:35]!r}")
                ok = False
        tax_id = None
        if row.tax_class is not None:
            tax_id = tax_ids.get(row.tax_class)
            if tax_id is None:
                fail(
                    row, "tax_class", "unknown_tax_class", f"Unknown tax class {row.tax_class[:40]}"
                )
                ok = False
        if ex is None:
            for column, value in (("unit_type", row.unit_type), ("tax_class", row.tax_class)):
                if value is None:
                    fail(row, column, "required_for_new", f"{column} is required for a new product")
                    ok = False
        for code in row.barcodes or []:
            owner = owners.get(code)
            if owner is not None and (ex is None or owner != ex.id):
                fail(row, "barcodes", "barcode_taken", f"Barcode {code} belongs to another product")
                ok = False
            elif owner is None:
                plan.new_barcodes.append(code)
        if not ok:
            continue
        if ex is not None:
            _diff(plan, ex, tax_id, categories)
    _check_unit_type_locks(ctx, plans, fail)
    _check_prices(ctx, plans, can_price, fail)
    return plans


def _diff(plan: _Plan, ex: _Existing, tax_id: UUID | None, categories: dict) -> None:
    row, patch = plan.row, plan.patch
    merged = ex.name | row.names
    if merged != ex.name:
        patch["name"] = merged
    if row.brand is not None and row.brand != ex.brand:
        patch["brand"] = row.brand
    if row.unit_type is not None and row.unit_type != ex.unit_type:
        patch["unit_type"] = row.unit_type
    if tax_id is not None and tax_id != ex.tax_class_id:
        patch["tax_class_code"] = row.tax_class
    if row.status is not None and row.status != ex.status:
        patch["status"] = row.status
    if row.category_path:
        found = _resolve_category(row.category_path, categories)
        if found is None or found != ex.category_id:
            patch["category_path"] = row.category_path


def _check_unit_type_locks(ctx: Ctx, plans: list[_Plan], fail: Callable[..., None]) -> None:
    changing = {p.existing.id: p for p in plans if p.existing and "unit_type" in p.patch}
    ids = list(changing)
    for chunk in _chunks(ids):
        for pid in ctx.session.scalars(
            select(StockMovement.product_id).where(StockMovement.product_id.in_(chunk)).distinct()
        ):
            plan = changing[pid]
            fail(
                plan.row,
                "unit_type",
                "unit_type_locked",
                "The unit type cannot change once the product has stock movements",
            )
            plan.patch.pop("unit_type")


def _check_prices(ctx: Ctx, plans: list[_Plan], can_price: bool, fail: Callable[..., None]) -> None:
    assert ctx.store_id is not None
    now = ctx.clock.now()
    current: dict[UUID, int] = {}
    ids = [p.existing.id for p in plans if p.existing and p.row.price_minor is not None]
    for chunk in _chunks(ids):
        current.update(
            {
                pid: price.amount_minor
                for pid, price in current_prices(ctx.session, ctx.store_id, chunk, now).items()
            }
        )
    for plan in plans:
        wanted = plan.row.price_minor
        if wanted is None:
            continue
        if plan.existing is not None and current.get(plan.existing.id) == wanted:
            continue
        if not can_price:
            fail(plan.row, "price", "forbidden_price_change", "Changing prices needs prices.edit")
            continue
        plan.price_minor = wanted


def _count(plans: list[_Plan]) -> tuple[int, int, int]:
    creates = sum(1 for p in plans if p.existing is None)
    updates = sum(1 for p in plans if p.existing is not None and (p.patch or p.new_barcodes))
    prices = sum(1 for p in plans if p.price_minor is not None)
    return creates, updates, prices


def import_products(ctx: Ctx, data: bytes, *, dry_run: bool) -> ImportReport:
    store = get_store(ctx.session, ctx.store_id) if ctx.store_id else None
    if store is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    text = decode_csv_bytes(data)
    parsed = parse_product_csv(
        text, default_locale=store.default_locale, currency_exponent=store.currency_exponent
    )
    errors = list(parsed.errors)
    plans = _validate(ctx, store, parsed.rows, errors) if parsed.rows else []
    creates, updates, price_changes = _count(plans)
    errors.sort(key=lambda e: e.line)
    report = ImportReport(
        valid=not errors,
        rows=parsed.row_count,
        creates=creates,
        updates=updates,
        price_changes=price_changes,
        errors=errors[:MAX_ERRORS],
    )
    if errors or dry_run:
        return report
    _write(ctx, plans, hashlib.sha256(data).hexdigest(), report, store.currency_exponent)
    return report


def _write(ctx: Ctx, plans: list[_Plan], digest: str, report: ImportReport, exponent: int) -> None:
    """Apply the plan atomically: any failure rolls the whole import back."""
    session = ctx.session
    try:
        with session.begin_nested():
            _apply(ctx, plans, exponent)
            audit.record(
                ctx,
                action="catalogue.imported",
                entity_type="catalogue",
                entity_id=digest,
                after={
                    "sha256": digest,
                    "rows": report.rows,
                    "creates": report.creates,
                    "updates": report.updates,
                    "price_changes": report.price_changes,
                },
            )
    except IntegrityError as exc:
        raise Conflict(
            "The catalogue changed while importing; nothing was imported, try again",
            code="import_conflict",
        ) from exc


def _apply(ctx: Ctx, plans: list[_Plan], exponent: int) -> None:
    category_ids: dict[tuple[str, ...], UUID] = {}

    def category_id(path: list[str]) -> UUID:
        key = tuple(s.lower() for s in path)
        if key not in category_ids:
            category_ids[key] = get_or_create_category_path(ctx, path).id
        return category_ids[key]

    for plan in plans:
        row = plan.row
        if plan.existing is None:
            product = create_product(
                ctx,
                ProductInput(
                    sku=row.sku,
                    name=row.names,
                    brand=row.brand,
                    category_id=category_id(row.category_path) if row.category_path else None,
                    unit_type=row.unit_type,  # type: ignore[arg-type]
                    tax_class_code=row.tax_class,  # type: ignore[arg-type]
                    status=row.status or "active",  # type: ignore[arg-type]
                ),
            )
            product_id = product.id
        else:
            product_id = plan.existing.id
            if plan.patch:
                fields = dict(plan.patch)
                if "category_path" in fields:
                    fields["category_id"] = category_id(fields.pop("category_path"))
                if "unit_type" in fields:
                    _recheck_unit_type_lock(ctx, product_id)
                update_product(ctx, product_id, ProductPatch(**fields))
        for code in plan.new_barcodes:
            add_barcode(ctx, product_id, code)
        if plan.price_minor is not None:
            schedule_price(
                ctx,
                product_id,
                amount=format_amount(plan.price_minor, exponent),
                effective_from=None,
                effective_to=None,
            )


def _recheck_unit_type_lock(ctx: Ctx, product_id: UUID) -> None:
    """Under the product row lock, make sure no movement was recorded since validation."""
    ctx.session.execute(select(Product.id).where(Product.id == product_id).with_for_update())
    if ctx.session.scalar(
        select(StockMovement.product_id).where(StockMovement.product_id == product_id).limit(1)
    ):
        raise ValidationFailed(
            "The unit type cannot change once the product has stock movements",
            code="unit_type_locked",
        )
