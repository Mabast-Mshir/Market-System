"""Purchase orders: draft, sent, partly received, received or cancelled.

A line is a snapshot of what the supplier sells (supplier SKU, pack size, pack cost) taken when
it is written. `quantity_received` is in base units and is written only by goods-in (receipts.py)
and delivery corrections: they call `lock_order`, change the lines, then call `refresh_status`.

Lock order: the order's row, then `store_counters`, then the products of the lines being
written, in id order (as the catalogue import locks them). Creating takes the number under the
counter's lock, in the transaction that writes the order, so numbers have no gaps and no
duplicates.

The known line costs of an order never add up to more than a JSON number holds exactly.

A user without costs.view can neither set nor change a cost: the known one is copied for them.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import BigInteger, Select, Uuid, any_, bindparam, cast, exists, func, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, lazyload, object_session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Product
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.rules import business_day
from supermarket.core.context import Ctx
from supermarket.core.errors import (
    Conflict,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.purchasing.order_models import PurchaseOrder, PurchaseOrderLine
from supermarket.purchasing.reorder_rules import PACKS_MAX
from supermarket.stores.models import Store
from supermarket.stores.service import get_store, lock_counter
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import Supplier, SupplierProduct

PAGE_SIZE = 50
NOTES_MAX = 1000
LINES_MAX = 5_000
OPEN = ("sent", "partly_received")
KEY_CONSTRAINT = "purchase_orders_idempotency_key_key"


class OrderLineIn(BaseModel):
    """What is left out comes from the line already on the order, else from the supplier's
    product. `supplier_sku: null` clears it; `pack_cost_minor: null` means unknown."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    packs: StrictInt
    pack_size: StrictInt | None = None  # base units
    pack_cost_minor: StrictInt | None = None
    supplier_sku: str | None = None


@dataclass(frozen=True)
class OrderSummary:
    order: PurchaseOrder
    supplier_code: str
    supplier_name: str
    line_count: int
    total_cost_minor: int | None  # null if any line's cost is unknown


def _store(ctx: Ctx) -> Store:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return get_store(ctx.session, ctx.store_id)


# ---- reading ----------------------------------------------------------------------------------


def _order_query(ctx: Ctx, order_id: UUID):
    return select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.store_id == _store(ctx).id
    )


def get_order(ctx: Ctx, order_id: UUID) -> PurchaseOrder:
    order = ctx.session.scalar(_order_query(ctx, order_id))
    if order is None:
        raise NotFound("Purchase order not found")
    return order


def lock_order(ctx: Ctx, order_id: UUID) -> PurchaseOrder:
    """The order and its lines as they are now, its row locked to the end of the transaction."""
    order = ctx.session.scalar(
        _order_query(ctx, order_id).with_for_update().execution_options(populate_existing=True)
    )
    if order is None:
        raise NotFound("Purchase order not found")
    return order


def total_cost_minor(lines: Sequence[PurchaseOrderLine]) -> int | None:
    total = 0
    for line in lines:
        if line.pack_cost_minor is None:
            return None
        total += line.packs * line.pack_cost_minor
    return total


def list_orders(
    ctx: Ctx,
    *,
    status: str | None,
    supplier_id: UUID | None,
    cursor: str | None,
    limit: int = PAGE_SIZE,
) -> tuple[list[OrderSummary], str | None]:
    """Newest first."""
    stmt = (
        select(PurchaseOrder, Supplier.code, Supplier.name)
        .join(Supplier, Supplier.id == PurchaseOrder.supplier_id)
        .where(PurchaseOrder.store_id == _store(ctx).id)
        .options(lazyload(PurchaseOrder.lines))
    )
    if status is not None:
        stmt = stmt.where(PurchaseOrder.status == status)
    if supplier_id is not None:
        stmt = stmt.where(PurchaseOrder.supplier_id == supplier_id)
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(PurchaseOrder.created_at, PurchaseOrder.id) < tuple_(at, last_id))
    rows = ctx.session.execute(
        stmt.order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id.desc()).limit(limit + 1)
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    line = PurchaseOrderLine
    totals = {
        r.order_id: r
        for r in ctx.session.execute(
            select(
                line.order_id,
                func.count().label("lines"),
                func.count(line.pack_cost_minor).label("priced"),
                func.sum(cast(line.packs, BigInteger) * line.pack_cost_minor).label("cost"),
            )
            .where(line.order_id.in_([r.PurchaseOrder.id for r in rows]))
            .group_by(line.order_id)
        )
    }
    items = []
    for order, code, name in rows:
        found = totals.get(order.id)
        count = found.lines if found else 0
        known = found is None or found.priced == found.lines
        cost = int(found.cost or 0) if found else 0
        items.append(OrderSummary(order, code, name, count, cost if known else None))
    last = items[-1].order if more else None
    return items, encode_time_cursor(last.created_at, last.id) if last else None


def still_to_come(store_id: UUID) -> Select[tuple[UUID, int]]:
    """Per product, the base units still to come on sent and partly received orders."""
    line = PurchaseOrderLine
    outstanding = func.greatest(
        cast(line.packs, BigInteger) * line.pack_size - line.quantity_received, 0
    )
    return (
        select(line.product_id, func.sum(outstanding).label("quantity"))
        .join(PurchaseOrder, PurchaseOrder.id == line.order_id)
        .where(PurchaseOrder.store_id == store_id, PurchaseOrder.status.in_(OPEN))
        .group_by(line.product_id)
    )


def on_order(session: Session, store_id: UUID, product_ids: Sequence[UUID]) -> dict[UUID, int]:
    """Base units still to come of these products; a product with none is left out."""
    wanted = bindparam("products", list(product_ids), type_=ARRAY(Uuid))
    rows = session.execute(
        still_to_come(store_id).where(PurchaseOrderLine.product_id == any_(wanted))
    )
    return {product_id: int(total) for product_id, total in rows if total}


@dataclass(frozen=True)
class DraftLine:
    order_id: UUID
    number: str
    quantity: int  # base units


def on_drafts(
    session: Session, store_id: UUID, product_ids: Sequence[UUID]
) -> dict[UUID, list[DraftLine]]:
    """The store's draft orders that hold each of these products, the newest first; a product
    on none is left out."""
    line = PurchaseOrderLine
    wanted = bindparam("products", list(product_ids), type_=ARRAY(Uuid))
    found: dict[UUID, list[DraftLine]] = {}
    for product_id, *draft in session.execute(
        select(
            line.product_id,
            PurchaseOrder.id,
            PurchaseOrder.number,
            cast(line.packs, BigInteger) * line.pack_size,
        )
        .join(PurchaseOrder, PurchaseOrder.id == line.order_id)
        .where(
            PurchaseOrder.store_id == store_id,
            PurchaseOrder.status == "draft",
            line.product_id == any_(wanted),
        )
        .order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id.desc())
    ):
        found.setdefault(product_id, []).append(DraftLine(*draft))
    return found


# ---- writing lines ----------------------------------------------------------------------------


def _need_costs(ctx: Ctx, message: str) -> None:
    if Permission.COSTS_VIEW not in ctx.permissions:
        raise PermissionDenied(message, details={"missing": [str(Permission.COSTS_VIEW)]})


def _clean_notes(notes: str | None) -> str | None:
    cleaned = (notes or "").strip() or None
    if cleaned is not None:
        if len(cleaned) > NOTES_MAX:
            raise ValidationFailed(f"At most {NOTES_MAX} characters", code="order_notes_too_long")
        refuse_card_text(cleaned)
    return cleaned


def _lock_supplier(session: Session, supplier_id: UUID) -> Supplier:
    """FOR SHARE: it cannot be deactivated before the transaction ends."""
    supplier = session.scalar(
        select(Supplier)
        .where(Supplier.id == supplier_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if supplier is None:
        raise NotFound("Supplier not found")
    return supplier


def _require_active(supplier: Supplier) -> None:
    if not supplier.active:
        raise Conflict("The supplier is inactive", code="supplier_inactive")


def _check_packs(packs: int) -> None:
    if not 1 <= packs <= PACKS_MAX:
        raise ValidationFailed(f"Packs are 1 to {PACKS_MAX}", code="packs_invalid")


def _supplied(
    session: Session, supplier_id: UUID, product_ids: Sequence[UUID]
) -> dict[UUID, SupplierProduct]:
    rows = session.scalars(
        select(SupplierProduct)
        .where(
            SupplierProduct.supplier_id == supplier_id,
            SupplierProduct.product_id.in_(product_ids),
        )
        .execution_options(populate_existing=True)
    )
    return {r.product_id: r for r in rows}


def _plan_lines(
    ctx: Ctx,
    supplier_id: UUID,
    wanted: Sequence[OrderLineIn],
    order: PurchaseOrder | None = None,
) -> list[dict[str, Any]]:
    """The values of each line to be written, in order. `order` is the draft being replaced:
    its lines keep their snapshot, unless the supplier changes."""
    if len(wanted) > LINES_MAX:
        raise ValidationFailed(f"At most {LINES_MAX} lines", code="order_too_many_lines")
    ids = [w.product_id for w in wanted]
    if len(set(ids)) != len(ids):
        raise ValidationFailed("A product is on two lines", code="duplicate_order_line")
    session = ctx.session
    products = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids)))}
    offers = _supplied(session, supplier_id, ids)
    present = {ln.product_id: ln for ln in order.lines} if order else {}
    kept = present if order and order.supplier_id == supplier_id else {}

    planned = []
    for position, line in enumerate(wanted, start=1):
        product = products.get(line.product_id)
        if product is None:
            raise NotFound("Product not found")
        if product.status == "discontinued" and product.id not in present:
            raise Conflict(
                "A discontinued product cannot be ordered",
                code="product_discontinued",
                details={"product_id": str(product.id)},
            )
        _check_packs(line.packs)
        sent = line.model_fields_set
        sources = [s for s in (kept.get(product.id), offers.get(product.id)) if s is not None]
        pack_size = line.pack_size
        if pack_size is None:
            if not sources:
                raise ValidationFailed(
                    "A pack size is needed for a product the supplier does not list",
                    code="pack_size_required",
                    details={"product_id": str(product.id)},
                )
            pack_size = sources[0].pack_size
        suppliers.check_pack_size(pack_size)
        if "supplier_sku" in sent:
            supplier_sku = suppliers.clean_supplier_sku(line.supplier_sku)
        else:
            supplier_sku = sources[0].supplier_sku if sources else None
        if "pack_cost_minor" in sent:
            _need_costs(ctx, "Setting a cost needs costs.view")
            cost = line.pack_cost_minor
            if cost is not None:
                suppliers.check_pack_cost(cost)
        else:
            # a cost belongs to a pack size: another size has no known cost
            same = next((s for s in sources if s.pack_size == pack_size), None)
            if same is None and sources and sources[0].pack_cost_minor is not None:
                _need_costs(ctx, "Changing the pack size of a known cost needs costs.view")
            cost = same.pack_cost_minor if same else None
        planned.append(
            {
                "position": position,
                "product": product,
                "supplier_sku": supplier_sku,
                "pack_size": pack_size,
                "packs": line.packs,
                "pack_cost_minor": cost,
            }
        )
    return planned


def _check_total(planned: Sequence[dict[str, Any]]) -> None:
    """No amount in the refusal: it may be made of costs the caller cannot see."""
    total = sum(v["packs"] * (v["pack_cost_minor"] or 0) for v in planned)
    if total > MAX_AMOUNT_MINOR:
        raise ValidationFailed("The order's total is too large", code="order_total_too_large")


def _lock_products(session: Session, planned: Sequence[dict[str, Any]]) -> None:
    """What writing the lines would lock one by one, in the order they were typed. The pack
    sizes were planned in the unit the product had then: refused if it has another one now."""
    units = {
        product_id: unit_type
        for product_id, unit_type in session.execute(
            select(Product.id, Product.unit_type)
            .where(Product.id.in_([v["product"].id for v in planned]))
            .order_by(Product.id)
            .with_for_update(read=True, key_share=True)
        )
    }
    for values in planned:
        product = values["product"]
        if units[product.id] != product.unit_type:
            raise Conflict(
                "The product's unit type was just changed",
                code="unit_type_changed",
                details={"product_id": str(product.id)},
            )


def _new_line(values: dict[str, Any]) -> PurchaseOrderLine:
    return PurchaseOrderLine(product_id=values["product"].id, quantity_received=0, **values)


def _snapshot(order: PurchaseOrder) -> dict[str, Any]:
    """The audit payload: notes are free text and stay out of it."""
    return {
        "number": order.number,
        "supplier_id": order.supplier_id,
        "status": order.status,
        "expected_date": order.expected_date,
        "lines": [
            {
                "product_id": ln.product_id,
                "supplier_sku": ln.supplier_sku,
                "pack_size": ln.pack_size,
                "packs": ln.packs,
                "pack_cost_minor": ln.pack_cost_minor,
            }
            for ln in order.lines
        ],
    }


def _record(
    ctx: Ctx, action: str, order: PurchaseOrder, before: dict | None, extra: dict | None = None
) -> None:
    audit.record(
        ctx,
        action=action,
        entity_type="purchase_order",
        entity_id=order.id,
        before=before,
        after=_snapshot(order) | (extra or {}),
    )


# ---- creating ---------------------------------------------------------------------------------


def hash_request(request: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()


def key_used(session: Session, key: UUID) -> bool:
    """Whether an order was made with this key: `create_order` will replay it, or refuse."""
    return session.scalar(select(exists().where(PurchaseOrder.idempotency_key == key))) or False


def _replay(ctx: Ctx, key: UUID, request_hash: str) -> PurchaseOrder | None:
    found = ctx.session.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.idempotency_key == key)
        .execution_options(populate_existing=True)
    )
    if found is None:
        return None
    if found.store_id != ctx.store_id or found.request_hash != request_hash:
        raise Conflict("This key was used for another order", code="idempotency_conflict")
    return found


def _insert(
    ctx: Ctx,
    supplier_id: UUID,
    planned: list[dict[str, Any]],
    *,
    notes: str | None,
    expected_date: date | None,
    key: UUID,
    request_hash: str,
    copied_from: str | None = None,
    left_out: list[dict[str, Any]] | None = None,
) -> tuple[PurchaseOrder, bool]:
    store = _store(ctx)
    _check_total(planned)
    # Everything is validated: only now lock the counter.
    counter = lock_counter(ctx.session, store.id)
    raced = _replay(ctx, key, request_hash)  # a retry that committed while we waited
    if raced is not None:
        return raced, False
    _lock_products(ctx.session, planned)
    now = ctx.clock.now()
    try:
        with ctx.session.begin_nested():  # a refused key gives the number back
            order = PurchaseOrder(
                store_id=store.id,
                number=f"PO-{counter.next_po_number:06d}",
                supplier_id=supplier_id,
                status="draft",
                expected_date=expected_date,
                notes=notes,
                created_by=ctx.actor.user_id,
                created_at=now,
                updated_at=now,
                closed_short=False,
                idempotency_key=key,
                request_hash=request_hash,
                left_out=left_out or [],
                lines=[_new_line(v) for v in planned],
            )
            counter.next_po_number += 1
            ctx.session.add(order)
    except IntegrityError as exc:
        if catalogue.constraint_name(exc) != KEY_CONSTRAINT:
            raise
        found = _replay(ctx, key, request_hash)  # another store committed the key first
        if found is None:
            raise
        return found, False
    extra = None
    if copied_from is not None:
        extra = {"copied_from": copied_from, "left_out": order.left_out}
    _record(ctx, "purchase_order.created", order, None, extra)
    return order, True


def create_order(
    ctx: Ctx,
    supplier_id: UUID,
    lines: Sequence[OrderLineIn],
    idempotency_key: UUID,
    *,
    notes: str | None = None,
    expected_date: date | None = None,
) -> tuple[PurchaseOrder, bool]:
    """A new draft, and whether this request made it: a retry with the same key returns the order
    made the first time, and False."""
    _store(ctx)
    request_hash = hash_request(
        {
            "supplier_id": str(supplier_id),
            "lines": [ln.model_dump(mode="json", exclude_unset=True) for ln in lines],
            "notes": notes,
            "expected_date": expected_date.isoformat() if expected_date else None,
        }
    )
    early = _replay(ctx, idempotency_key, request_hash)
    if early is not None:
        return early, False
    cleaned = _clean_notes(notes)
    _require_active(_lock_supplier(ctx.session, supplier_id))
    planned = _plan_lines(ctx, supplier_id, lines)
    return _insert(
        ctx,
        supplier_id,
        planned,
        notes=cleaned,
        expected_date=expected_date,
        key=idempotency_key,
        request_hash=request_hash,
    )


def copy_order(ctx: Ctx, order_id: UUID, idempotency_key: UUID) -> tuple[PurchaseOrder, bool]:
    """As `create_order`: a new draft with the same products, packs, pack sizes and notes, priced
    as the supplier sells them now. Discontinued products are left out, and listed in
    `left_out`."""
    source = get_order(ctx, order_id)
    request_hash = hash_request({"copy": str(order_id)})
    early = _replay(ctx, idempotency_key, request_hash)
    if early is not None:
        return early, False
    _require_active(_lock_supplier(ctx.session, source.supplier_id))
    offers = _supplied(ctx.session, source.supplier_id, [ln.product_id for ln in source.lines])
    planned: list[dict[str, Any]] = []
    left_out = []
    for line in source.lines:
        product = line.product
        if product.status == "discontinued":
            left_out.append(
                {"product_id": str(product.id), "sku": product.sku, "name": dict(product.name)}
            )
            continue
        offer = offers.get(line.product_id)
        if offer is not None and offer.pack_size != line.pack_size:
            offer = None
        cost = offer.pack_cost_minor if offer else None
        planned.append(
            {
                "position": len(planned) + 1,
                "product": line.product,
                "supplier_sku": offer.supplier_sku if offer else line.supplier_sku,
                "pack_size": line.pack_size,
                "packs": line.packs,
                "pack_cost_minor": line.pack_cost_minor if cost is None else cost,
            }
        )
    return _insert(
        ctx,
        source.supplier_id,
        planned,
        notes=source.notes,
        expected_date=None,
        key=idempotency_key,
        request_hash=request_hash,
        copied_from=source.number,
        left_out=left_out,
    )


# ---- changing ---------------------------------------------------------------------------------


def _require_draft(order: PurchaseOrder) -> None:
    if order.status != "draft":
        raise Conflict("The order is no longer a draft", code="order_not_draft")


def update_order(
    ctx: Ctx,
    order_id: UUID,
    supplier_id: UUID,
    lines: Sequence[OrderLineIn],
    *,
    expected_updated_at: datetime,
    notes: str | None = None,
    expected_date: date | None = None,
) -> PurchaseOrder:
    """Replace a draft as a whole, if nobody changed it since the caller read it."""
    order = lock_order(ctx, order_id)
    _require_draft(order)
    _require_unchanged(order, expected_updated_at)
    cleaned = _clean_notes(notes)
    if supplier_id != order.supplier_id:
        _require_active(_lock_supplier(ctx.session, supplier_id))
    planned = _plan_lines(ctx, supplier_id, lines, order)
    _check_total(planned)
    _lock_products(ctx.session, planned)  # before anything is flushed
    before = _snapshot(order)
    present = {ln.product_id: ln for ln in order.lines}
    written = []
    for values in planned:
        line = present.get(values["product"].id)
        if line is None:
            line = _new_line(values)
        else:
            for field, value in values.items():
                setattr(line, field, value)
        written.append(line)
    order.lines = written
    order.supplier_id = supplier_id
    notes_changed = order.notes != cleaned
    order.notes = cleaned
    order.expected_date = expected_date
    order.updated_at = ctx.clock.now()
    ctx.session.flush()
    _record(ctx, "purchase_order.updated", order, before, {"notes_changed": notes_changed})
    return order


def _move(
    ctx: Ctx, order: PurchaseOrder, action: str, before: dict, **values: Any
) -> PurchaseOrder:
    for field, value in values.items():
        setattr(order, field, value)
    ctx.session.flush()
    _record(ctx, action, order, before)
    return order


def _require_unchanged(order: PurchaseOrder, expected_updated_at: datetime) -> None:
    if order.updated_at != expected_updated_at:
        raise Conflict("The order was changed by someone else", code="order_changed")


def send_order(ctx: Ctx, order_id: UUID, expected_updated_at: datetime) -> PurchaseOrder:
    """Mark a draft, as the caller read it, as sent. The expected date defaults to today and
    the supplier's lead time."""
    order = lock_order(ctx, order_id)
    _require_draft(order)
    _require_unchanged(order, expected_updated_at)
    supplier = _lock_supplier(ctx.session, order.supplier_id)
    _require_active(supplier)
    if not order.lines:
        raise ValidationFailed("The order has no lines", code="order_empty")
    store = _store(ctx)
    now = ctx.clock.now()
    today = business_day(now, store.timezone, store.business_day_cutoff)
    return _move(
        ctx,
        order,
        "purchase_order.sent",
        _snapshot(order),
        status="sent",
        expected_date=order.expected_date or today + timedelta(days=supplier.lead_time_days),
        sent_at=now,
        updated_at=now,
    )


def cancel_order(ctx: Ctx, order_id: UUID, expected_updated_at: datetime) -> PurchaseOrder:
    """Cancel an order, as the caller read it: a draft that was sent meanwhile is another case."""
    order = lock_order(ctx, order_id)
    if order.status == "cancelled":
        raise Conflict("The order is already cancelled", code="order_not_open")
    if order.status not in ("draft", "sent") or any(ln.quantity_received for ln in order.lines):
        raise Conflict("Goods were received on this order", code="order_has_receipts")
    _require_unchanged(order, expected_updated_at)
    now = ctx.clock.now()
    return _move(
        ctx,
        order,
        "purchase_order.cancelled",
        _snapshot(order),
        status="cancelled",
        cancelled_at=now,
        updated_at=now,
    )


def close_short(ctx: Ctx, order_id: UUID, expected_updated_at: datetime) -> PurchaseOrder:
    """Stop waiting for the rest of a partly received order, as the caller read it."""
    order = lock_order(ctx, order_id)
    if order.status != "partly_received":
        raise Conflict("The order is not partly received", code="order_not_partly_received")
    _require_unchanged(order, expected_updated_at)
    now = ctx.clock.now()
    return _move(
        ctx,
        order,
        "purchase_order.closed_short",
        _snapshot(order),
        status="received",
        closed_short=True,
        closed_at=now,
        updated_at=now,
    )


def refresh_status(order: PurchaseOrder, now: datetime) -> None:
    """Sent, partly received or received, as the lines of a locked order say. A draft, a
    cancelled order and one closed short stay as they are. What was received changed, so the
    order is another version also when its status is the same."""
    if order.status in ("draft", "cancelled") or order.closed_short:
        return
    if all(ln.quantity_received >= ln.quantity_ordered for ln in order.lines):
        status = "received"
    elif any(ln.quantity_received for ln in order.lines):
        status = "partly_received"
    else:
        status = "sent"
    if status != order.status:
        order.status = status
        order.closed_at = now if status == "received" else None
    order.updated_at = now


# ---- the message to the supplier --------------------------------------------------------------

_LABELS = {
    "en": {"order": "Purchase order", "expected": "Expected", "kg": "kg"},
    "ar": {"order": "أمر شراء", "expected": "التاريخ المتوقع", "kg": "كغم"},
}


def order_text(order: PurchaseOrder, locale: str) -> str:
    """A plain message to copy to the supplier: no costs and no internal notes."""
    session = object_session(order)
    assert session is not None
    store = get_store(session, order.store_id)
    labels = _LABELS.get(locale.split("-")[0].lower(), _LABELS["en"])
    out = [store.name, f"{labels['order']} {order.number}"]
    if order.expected_date is not None:
        out.append(f"{labels['expected']}: {order.expected_date.isoformat()}")
    out.append("")
    for line in order.lines:
        names = line.product.name
        name = (
            names.get(locale) or names.get(store.default_locale) or next(iter(names.values()), "")
        )
        size = str(line.pack_size)
        if line.product.unit_type == "weight":
            kilos, grams = divmod(line.pack_size, 1000)
            size = f"{kilos}.{grams:03d} {labels['kg']}"
        parts = [line.supplier_sku, name, f"{line.packs} × {size}"]
        out.append(" – ".join(p for p in parts if p))
    return "\n".join(out) + "\n"
