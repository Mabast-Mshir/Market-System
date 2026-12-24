"""Goods-in: a delivery is counted line by line into a draft, then posted into stock.

The phone chooses the ids of the receipt and its lines, so a request sent again changes nothing.
Any receiver may continue any draft. Nothing moves before posting, which happens once.

Lock order: the receipt's row, its order's row, the supply lock (shared) and those of the
products whose supplier cost changes, `store_counters`, then stock in product order. Everything
that can be refused or prepared comes before stock, because the tills wait for it.

Costs. A line takes its pack cost when it is saved: from the order's line, else from what the
supplier's product costs now. Someone with costs.view may type another one; from then on the
line keeps it (`cost_source` "typed") whoever saves the line again. Only a typed cost becomes
the supplier's: an order's cost may be older than the supplier's present one. Someone without
costs.view is never told a cost, nor whether one is known.

Damaged goods never enter stock.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, selectinload

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.rules import business_day
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.purchasing import orders
from supermarket.purchasing.order_models import PurchaseOrder, PurchaseOrderLine
from supermarket.purchasing.receipt_models import GoodsReceipt, GoodsReceiptLine
from supermarket.stock.batches import NewBatch, tracks_expiry
from supermarket.stock.costing import unit_cost_micro
from supermarket.stock.rules import MAX_DELTA, MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store
from supermarket.stores.service import get_store, lock_counter
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import Supplier, SupplierProduct

PAGE_SIZE = 50
TEXT_MAX = 60  # the supplier's document, a lot code
LINES_MAX = 1_000  # posting holds the products' locks for all of them


class GoodsReceiptLineIn(BaseModel):
    """A whole line, except its cost: what is left out of `pack_size` and `pack_cost_minor` is
    looked up, or stays as it was typed. `pack_cost_minor: null` means unknown."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    quantity: StrictInt  # base units that go into stock
    damaged_quantity: StrictInt = 0
    pack_size: StrictInt | None = None  # base units: what the cost is for
    pack_cost_minor: StrictInt | None = None
    lot_code: str | None = None
    expiry_date: date | None = None


@dataclass(frozen=True)
class ReceiptSummary:
    receipt: GoodsReceipt
    supplier: Supplier
    order_number: str | None
    created_by_name: str | None
    updated_by_name: str | None
    line_count: int


class Cost(NamedTuple):
    pack_size: int
    pack_cost_minor: int | None
    source: str | None


def _store(ctx: Ctx) -> Store:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return get_store(ctx.session, ctx.store_id)


def _clean_text(value: str | None) -> str | None:
    cleaned = (value or "").strip() or None
    if cleaned is not None:
        if len(cleaned) > TEXT_MAX:
            raise ValidationFailed(f"At most {TEXT_MAX} characters", code="receipt_text_too_long")
        refuse_card_text(cleaned)
    return cleaned


# ---- reading ----------------------------------------------------------------------------------


def _receipt_query(ctx: Ctx, receipt_id: UUID):
    return select(GoodsReceipt).where(
        GoodsReceipt.id == receipt_id, GoodsReceipt.store_id == _store(ctx).id
    )


def get_receipt(ctx: Ctx, receipt_id: UUID) -> GoodsReceipt:
    receipt = ctx.session.scalar(_receipt_query(ctx, receipt_id))
    if receipt is None:
        raise NotFound("Delivery not found")
    return receipt


def lock_receipt(ctx: Ctx, receipt_id: UUID) -> GoodsReceipt:
    """The receipt as it is now, its row locked to the end of the transaction."""
    receipt = ctx.session.scalar(
        _receipt_query(ctx, receipt_id).with_for_update().execution_options(populate_existing=True)
    )
    if receipt is None:
        raise NotFound("Delivery not found")
    return receipt


def lines_of(session: Session, receipt_id: UUID) -> list[GoodsReceiptLine]:
    """In the order they were first saved, with their products."""
    return list(
        session.scalars(
            select(GoodsReceiptLine)
            .where(GoodsReceiptLine.receipt_id == receipt_id)
            .order_by(GoodsReceiptLine.position)
            .options(selectinload(GoodsReceiptLine.product))
            .execution_options(populate_existing=True)
        )
    )


def _summaries():
    created, updated = aliased(User), aliased(User)
    count = (
        select(func.count())
        .where(GoodsReceiptLine.receipt_id == GoodsReceipt.id)
        .correlate(GoodsReceipt)
        .scalar_subquery()
    )
    return (
        select(
            GoodsReceipt,
            Supplier,
            PurchaseOrder.number,
            created.display_name,
            updated.display_name,
            count,
        )
        .join(Supplier, Supplier.id == GoodsReceipt.supplier_id)
        .outerjoin(PurchaseOrder, PurchaseOrder.id == GoodsReceipt.order_id)
        .outerjoin(created, created.id == GoodsReceipt.created_by)
        .outerjoin(updated, updated.id == GoodsReceipt.updated_by)
    )


def summary_of(ctx: Ctx, receipt: GoodsReceipt) -> ReceiptSummary:
    row = ctx.session.execute(_summaries().where(GoodsReceipt.id == receipt.id)).one()
    return ReceiptSummary(*row)


def list_receipts(
    ctx: Ctx,
    *,
    status: str | None,
    supplier_id: UUID | None,
    order_id: UUID | None,
    cursor: str | None,
    limit: int = PAGE_SIZE,
) -> tuple[list[ReceiptSummary], str | None]:
    """Drafts first, so that a colleague finds the one to continue; then newest first."""
    is_draft = GoodsReceipt.status == "draft"
    stmt = _summaries().where(GoodsReceipt.store_id == _store(ctx).id)
    if status is not None:
        stmt = stmt.where(GoodsReceipt.status == status)
    if supplier_id is not None:
        stmt = stmt.where(GoodsReceipt.supplier_id == supplier_id)
    if order_id is not None:
        stmt = stmt.where(GoodsReceipt.order_id == order_id)
    if cursor:
        # "d" or "c" (a draft, or closed), then the time and id of the last row
        if cursor[0] not in "dc":
            raise ValidationFailed("Invalid cursor", code="invalid_cursor")
        at, last_id = decode_time_cursor(cursor[1:])
        stmt = stmt.where(
            tuple_(is_draft, GoodsReceipt.created_at, GoodsReceipt.id)
            < tuple_(cursor[0] == "d", at, last_id)
        )
    rows = ctx.session.execute(
        stmt.order_by(
            is_draft.desc(), GoodsReceipt.created_at.desc(), GoodsReceipt.id.desc()
        ).limit(limit + 1)
    ).all()
    items = [ReceiptSummary(*row) for row in rows[:limit]]
    if len(rows) <= limit:
        return items, None
    last = items[-1].receipt
    kind = "d" if last.status == "draft" else "c"
    return items, kind + encode_time_cursor(last.created_at, last.id)


# ---- the draft --------------------------------------------------------------------------------


def _require_draft(receipt: GoodsReceipt) -> None:
    if receipt.status == "posted":
        raise Conflict("The delivery is already posted", code="receipt_posted")
    if receipt.status == "cancelled":
        raise Conflict("The delivery was cancelled", code="receipt_cancelled")


def _require_open(order: PurchaseOrder) -> None:
    if order.status not in orders.OPEN:
        raise Conflict("The order is not waiting for goods", code="order_closed")


def _touch(ctx: Ctx, receipt: GoodsReceipt) -> None:
    receipt.updated_by = ctx.actor.user_id
    receipt.updated_at = ctx.clock.now()


def _started_already(
    ctx: Ctx, receipt_id: UUID, supplier_id: UUID, order_id: UUID | None
) -> GoodsReceipt | None:
    found = ctx.session.scalar(
        select(GoodsReceipt)
        .where(GoodsReceipt.id == receipt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if found is None:
        return None
    if (found.store_id, found.supplier_id, found.order_id) != (ctx.store_id, supplier_id, order_id):
        raise Conflict("This id was used for another delivery", code="idempotency_conflict")
    return found


def start_receipt(
    ctx: Ctx,
    receipt_id: UUID,
    supplier_id: UUID,
    order_id: UUID | None,
    *,
    supplier_document: str | None = None,
    set_document: bool = True,
) -> GoodsReceipt:
    """A new draft under the id the client chose; sent again, the one it made. The supplier's
    document is all that can change afterwards (`set_document` False leaves it alone)."""
    store = _store(ctx)
    document = _clean_text(supplier_document)
    receipt = _started_already(ctx, receipt_id, supplier_id, order_id)
    if receipt is None:
        supplier = suppliers.get_supplier(ctx.session, supplier_id)
        if order_id is not None:
            order = orders.get_order(ctx, order_id)
            if order.supplier_id != supplier_id:
                raise Conflict("The order is with another supplier", code="order_supplier_mismatch")
            _require_open(order)
        else:
            if Permission.GOODS_IN_NO_ORDER not in ctx.permissions:
                raise PermissionDenied(
                    "Receiving without an order needs goods_in.no_order",
                    details={"missing": [str(Permission.GOODS_IN_NO_ORDER)]},
                )
            if not supplier.active:
                raise Conflict("The supplier is inactive", code="supplier_inactive")
        now = ctx.clock.now()
        receipt = GoodsReceipt(
            id=receipt_id,
            store_id=store.id,
            supplier_id=supplier_id,
            order_id=order_id,
            supplier_document=document,
            status="draft",
            created_by=ctx.actor.user_id,
            created_at=now,
            updated_by=ctx.actor.user_id,
            updated_at=now,
        )
        try:
            with ctx.session.begin_nested():
                ctx.session.add(receipt)
        except IntegrityError as exc:
            if catalogue.constraint_name(exc) != "goods_receipts_pkey":
                raise
            # the same request, sent twice, committed first
            receipt = _started_already(ctx, receipt_id, supplier_id, order_id)
            if receipt is None:
                raise
        else:
            _record(
                ctx, "goods_in.start", receipt, {"supplier_id": supplier_id, "order_id": order_id}
            )
            return receipt
    if set_document and receipt.supplier_document != document:
        _require_draft(receipt)
        receipt.supplier_document = document
        _touch(ctx, receipt)
        ctx.session.flush()
    return receipt


def _record(ctx: Ctx, action: str, receipt: GoodsReceipt, after: dict[str, Any]) -> None:
    """No costs, and no free text, in the audit of a delivery."""
    audit.record(ctx, action=action, entity_type="goods_receipt", entity_id=receipt.id, after=after)


def cancel_receipt(ctx: Ctx, receipt_id: UUID) -> GoodsReceipt:
    receipt = lock_receipt(ctx, receipt_id)
    if receipt.status == "cancelled":
        return receipt
    _require_draft(receipt)
    receipt.status = "cancelled"
    receipt.cancelled_at = ctx.clock.now()
    _touch(ctx, receipt)
    ctx.session.flush()
    _record(ctx, "goods_in.cancel", receipt, {"order_id": receipt.order_id})
    return receipt


# ---- lines ------------------------------------------------------------------------------------


def _sees_costs(ctx: Ctx) -> bool:
    return Permission.COSTS_VIEW in ctx.permissions


def _need_costs(message: str) -> PermissionDenied:
    return PermissionDenied(message, details={"missing": [str(Permission.COSTS_VIEW)]})


def _found_cost(
    ctx: Ctx, receipt: GoodsReceipt, product_id: UUID, order_line: PurchaseOrderLine | None
) -> Cost | None:
    """What the order, else the supplier, says now; the pack size alone if neither knows a
    cost. None: neither lists the product."""
    offer = ctx.session.get(
        SupplierProduct, (receipt.supplier_id, product_id), populate_existing=True
    )
    found = [
        Cost(row.pack_size, row.pack_cost_minor, source)
        for row, source in ((order_line, "order"), (offer, "supplier"))
        if row is not None
    ]
    known = next((c for c in found if c.pack_cost_minor is not None), None)
    return known or (found[0]._replace(source=None) if found else None)


def _cost_for(
    ctx: Ctx, data: GoodsReceiptLineIn, line: GoodsReceiptLine | None, found: Cost | None
) -> Cost:
    """The cost of a line being saved. `line` is the line as it is, if it was already for this
    product."""
    current = Cost(line.pack_size, line.pack_cost_minor, line.cost_source) if line else None
    typed = current if current and current.source == "typed" else None
    base = typed or found or current
    size, sent_cost = data.pack_size, "pack_cost_minor" in data.model_fields_set

    if not _sees_costs(ctx):
        if typed or size is None:
            return base or Cost(1, None, None)
        for known in (current, found):
            if known and known.pack_size == size:
                return known
        if found or (current and current.source):
            # refused whether or not a cost is known, so the answer does not tell
            raise _need_costs("Changing the pack size of a cost needs costs.view")
        return Cost(size, None, None)

    if not sent_cost:
        if size is None:
            return base or Cost(1, None, None)
        for known in (current, found):
            if known and known.pack_size == size:
                return known
        # a cost belongs to a pack size: another size has no known cost
        return Cost(size, None, "typed" if base else None)

    cost = data.pack_cost_minor
    if size is None:
        if cost is not None and not typed and found is None and not (current and current.source):
            raise ValidationFailed(
                "A pack size is needed for a product the supplier does not list",
                code="pack_size_required",
                details={"product_id": str(data.product_id)},
            )
        size = base.pack_size if base else 1
    shown = current or found or Cost(size, None, None)
    if (size, cost) == (shown.pack_size, shown.pack_cost_minor):
        return shown  # sent back as it was shown: not typed
    return Cost(size, cost, "typed")


def _is_resend(ctx: Ctx, data: GoodsReceiptLineIn, line: GoodsReceiptLine, lot: str | None) -> bool:
    """Whether the line already is what was sent."""
    if (data.product_id, data.quantity, data.damaged_quantity, lot, data.expiry_date) != (
        line.product_id,
        line.quantity,
        line.damaged_quantity,
        line.lot_code,
        line.expiry_date,
    ):
        return False
    if "pack_cost_minor" in data.model_fields_set and data.pack_cost_minor != line.pack_cost_minor:
        return False
    if data.pack_size is None or data.pack_size == line.pack_size:
        return True
    return line.cost_source == "typed" and not _sees_costs(ctx)


def put_line(
    ctx: Ctx, receipt_id: UUID, line_id: UUID, data: GoodsReceiptLineIn
) -> tuple[GoodsReceipt, GoodsReceiptLine]:
    """Add the line, or replace the one with this id. Sent again, it changes nothing."""
    if "pack_cost_minor" in data.model_fields_set and not _sees_costs(ctx):
        raise _need_costs("Setting a cost needs costs.view")
    good, damaged = data.quantity, data.damaged_quantity
    if not (0 <= good <= MAX_DELTA and 0 <= damaged <= MAX_DELTA and good + damaged > 0):
        raise ValidationFailed("Invalid quantity", code="quantity_invalid")
    if data.pack_size is not None:
        suppliers.check_pack_size(data.pack_size)
    if data.pack_cost_minor is not None:
        suppliers.check_pack_cost(data.pack_cost_minor)
    lot = _clean_text(data.lot_code)
    if lot is not None and data.expiry_date is None:
        raise ValidationFailed("A lot code needs an expiry date", code="lot_needs_expiry")

    session = ctx.session
    receipt = lock_receipt(ctx, receipt_id)
    _require_draft(receipt)
    line = session.get(GoodsReceiptLine, line_id, populate_existing=True)
    if line is not None and line.receipt_id != receipt.id:
        raise _line_elsewhere()
    if line is not None and _is_resend(ctx, data, line, lot):
        return receipt, line
    catalogue.get_product(session, data.product_id)
    order_line = None
    if receipt.order_id is not None:
        order_line = session.scalar(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.order_id == receipt.order_id,
                PurchaseOrderLine.product_id == data.product_id,
            )
        )
    same = line if line is not None and line.product_id == data.product_id else None
    before = Cost(same.pack_size, same.pack_cost_minor, same.cost_source) if same else None
    cost = _cost_for(ctx, data, same, _found_cost(ctx, receipt, data.product_id, order_line))
    values: dict[str, Any] = {
        "product_id": data.product_id,
        "order_line_id": order_line.id if order_line else None,
        "quantity": good,
        "damaged_quantity": damaged,
        "pack_size": cost.pack_size,
        "pack_cost_minor": cost.pack_cost_minor,
        "cost_source": cost.source,
        "lot_code": lot,
        "expiry_date": data.expiry_date,
    }
    if line is None:
        line = _insert_line(session, receipt, line_id, values)
    else:
        for field, value in values.items():
            setattr(line, field, value)
    _touch(ctx, receipt)
    session.flush()
    if cost.source == "typed" and cost != before:
        _record(
            ctx,
            "goods_in.cost_typed",
            receipt,
            {"line_id": line.id, "product_id": data.product_id},
        )
    return receipt, line


def _line_elsewhere() -> Conflict:
    return Conflict("This id was used for a line of another delivery", code="idempotency_conflict")


def _insert_line(
    session: Session, receipt: GoodsReceipt, line_id: UUID, values: dict[str, Any]
) -> GoodsReceiptLine:
    count, last = session.execute(
        select(func.count(), func.max(GoodsReceiptLine.position)).where(
            GoodsReceiptLine.receipt_id == receipt.id
        )
    ).one()
    if count >= LINES_MAX:
        raise ValidationFailed(
            f"At most {LINES_MAX} lines: post this delivery and start another",
            code="receipt_too_many_lines",
        )
    line = GoodsReceiptLine(id=line_id, receipt_id=receipt.id, position=(last or 0) + 1, **values)
    try:
        with session.begin_nested():
            session.add(line)
    except IntegrityError as exc:
        # the receipt is locked, so the twin of the id belongs to another one
        if catalogue.constraint_name(exc) != "goods_receipt_lines_pkey":
            raise
        raise _line_elsewhere() from exc
    return line


def delete_line(ctx: Ctx, receipt_id: UUID, line_id: UUID) -> None:
    """A line that is not on the receipt is already gone."""
    receipt = lock_receipt(ctx, receipt_id)
    _require_draft(receipt)
    line = ctx.session.get(GoodsReceiptLine, line_id, populate_existing=True)
    if line is None or line.receipt_id != receipt.id:
        return
    ctx.session.delete(line)
    _touch(ctx, receipt)
    ctx.session.flush()


# ---- differences ------------------------------------------------------------------------------


def _compare(
    ordered: Sequence[PurchaseOrderLine], lines: Sequence[GoodsReceiptLine]
) -> list[dict[str, Any]]:
    """Per product: the order's, in its order, then the ones that are not on it. `short` is
    what the order still misses in good goods, damaged ones included; `over` is what came
    beyond it."""
    good: dict[UUID, int] = {}
    damaged: dict[UUID, int] = {}
    for line in lines:
        good[line.product_id] = good.get(line.product_id, 0) + line.quantity
        damaged[line.product_id] = damaged.get(line.product_id, 0) + line.damaged_quantity
    before = {ln.product_id: (ln.quantity_ordered, ln.quantity_received) for ln in ordered}
    result = []
    for product_id in dict.fromkeys([*before, *good]):
        wanted, received = before.get(product_id, (0, 0))
        now = good.get(product_id, 0)
        missing = max(wanted - received, 0)
        result.append(
            {
                "product_id": str(product_id),
                "not_ordered": bool(before) and product_id not in before,
                "ordered": wanted,
                "received_before": received,
                "received_now": now,
                "damaged": damaged.get(product_id, 0),
                "short": max(missing - now, 0),
                # without an order there is nothing to be over
                "over": max(now - missing, 0) if before else 0,
            }
        )
    return result


def difference(ctx: Ctx, receipt_id: UUID) -> list[dict[str, Any]]:
    """A posted receipt keeps the differences it was posted with."""
    receipt = get_receipt(ctx, receipt_id)
    if receipt.differences is not None:
        return receipt.differences
    order = orders.get_order(ctx, receipt.order_id) if receipt.order_id else None
    return _compare(order.lines if order else [], lines_of(ctx.session, receipt.id))


# ---- posting ----------------------------------------------------------------------------------


def _refuse_expiry_dates(ctx: Ctx, store: Store, lines: Sequence[GoodsReceiptLine]) -> None:
    """Only what goes into stock needs a date, and one that has not passed."""
    entering = [ln for ln in lines if ln.quantity > 0]
    tracked = tracks_expiry(ctx.session, {ln.product_id for ln in entering})
    missing = [ln for ln in entering if ln.expiry_date is None and tracked[ln.product_id]]
    if missing:
        raise ValidationFailed(
            "An expiry date is missing",
            code="expiry_required",
            details={"line_ids": [str(ln.id) for ln in missing]},
        )
    today = business_day(ctx.clock.now(), store.timezone, store.business_day_cutoff)
    expired = [ln for ln in entering if ln.expiry_date is not None and ln.expiry_date < today]
    if expired:
        raise ValidationFailed(
            "Goods past their expiry date are recorded as damaged",
            code="already_expired",
            details={"line_ids": [str(ln.id) for ln in expired]},
        )


def post_receipt(ctx: Ctx, receipt_id: UUID) -> GoodsReceipt:
    """Put the delivery into stock, once: a receipt already posted is returned as it is."""
    session = ctx.session
    receipt = lock_receipt(ctx, receipt_id)
    if receipt.status == "posted":
        return receipt
    _require_draft(receipt)
    order = orders.lock_order(ctx, receipt.order_id) if receipt.order_id else None
    suppliers.lock_supply_shared(session)
    store = _store(ctx)
    lines = lines_of(session, receipt.id)
    if not lines:
        raise ValidationFailed("The delivery has no lines", code="receipt_empty")
    if order is not None:
        _require_open(order)
    _refuse_expiry_dates(ctx, store, lines)
    differences = _compare(order.lines if order else [], lines)
    suppliers.record_delivery_costs(
        ctx,
        receipt.supplier_id,
        {
            ln.product_id: (ln.pack_size, ln.pack_cost_minor)
            for ln in lines
            if ln.cost_source == "typed" and ln.pack_cost_minor is not None
        },
    )
    now = ctx.clock.now()
    counter = lock_counter(session, store.id)
    number = f"GR-{counter.next_gr_number:06d}"
    counter.next_gr_number += 1

    # From here on the tills wait for the products of the delivery.
    written: list[tuple[GoodsReceiptLine, UUID, NewBatch | None]] = []
    for line in sorted(lines, key=lambda ln: (ln.product_id, ln.position)):
        if line.quantity == 0:
            continue
        cost = line.pack_cost_minor
        batch = NewBatch(line.lot_code, line.expiry_date) if line.expiry_date else None
        movement = record_movement(
            ctx,
            product_id=line.product_id,
            movement_type=MovementType.RECEIVED,
            quantity_delta=line.quantity,
            reason=None,
            reference=("goods_receipt", receipt.id),
            unit_cost_micro=None if cost is None else unit_cost_micro(cost, line.pack_size),
            new_batch=batch,
        )
        written.append((line, movement.id, batch))
    for line, movement_id, batch in written:
        line.movement_id = movement_id
        line.batch_id = batch.id if batch else None
    if order is not None:
        ordered = {ln.id: ln for ln in order.lines}
        for line in lines:
            if line.order_line_id is not None:
                ordered[line.order_line_id].quantity_received += line.quantity
        orders.refresh_status(order, now)
    receipt.number = number
    receipt.status = "posted"
    receipt.posted_by = ctx.actor.user_id
    receipt.posted_at = now
    receipt.differences = differences
    _touch(ctx, receipt)
    session.flush()
    _record(
        ctx,
        "goods_in.post",
        receipt,
        {
            "number": number,
            "supplier_id": receipt.supplier_id,
            "order_id": receipt.order_id,
            "order_status": order.status if order else None,
            "lines": [
                {
                    "product_id": ln.product_id,
                    "quantity": ln.quantity,
                    "damaged_quantity": ln.damaged_quantity,
                    "expiry_date": ln.expiry_date,
                }
                for ln in lines
            ],
            "differences": differences,
        },
    )
    return receipt
