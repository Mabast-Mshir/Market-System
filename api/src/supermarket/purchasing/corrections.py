"""Corrections of posted deliveries: a line is set to what really came.

A posted line is never edited. Each correction is a row of its own, and the latest one says what
is true of the line: stock, average cost, batch and order follow it. The average becomes what it
would be had the line been typed right (cost_history.py). What a correction leaves out stays as
it is. Only the stock stays where a count has counted the goods since (counted.py). A quantity of
0 means the goods never came. A product that is missing from the delivery
cannot be added: it is received as another delivery, without an order.

Lock order: the receipt's row, its order's row, the supply lock (shared) and that of the product
whose supplier cost changes, the store's records (shared), then the product and its stock.
"""

from dataclasses import dataclass, replace
from datetime import date
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.catalogue import service as catalogue
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.rules import business_day
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.purchasing import orders, receipts
from supermarket.purchasing.cost_history import replay_from
from supermarket.purchasing.counted import keep_as_counted
from supermarket.purchasing.order_models import PurchaseOrderLine
from supermarket.purchasing.receipt_models import (
    GoodsReceipt,
    GoodsReceiptCorrection,
    GoodsReceiptLine,
)
from supermarket.purchasing.receipts import Cost
from supermarket.stock.batches import Delivered, tracks_expiry
from supermarket.stock.costing import unit_cost_micro
from supermarket.stock.rules import MAX_DELTA
from supermarket.stock.service import correct_receipt, lock_records, lock_stock, required_reason
from supermarket.stores.service import get_store
from supermarket.suppliers import service as suppliers

KEY_CONSTRAINT = "goods_receipt_corrections_idempotency_key_key"


class ReceiptCorrectionIn(BaseModel):
    """What is left out stays as it is; `null` clears it (an unknown cost, no lot code, no
    date). `base_sequence` is the number of the line's last correction as the caller saw it, 0
    for none: they are numbered 1, 2, ... in the order they are listed."""

    model_config = ConfigDict(extra="forbid")

    base_sequence: Annotated[StrictInt, Field(ge=0)]

    quantity: StrictInt | None = None  # base units that really went into stock
    pack_size: StrictInt | None = None
    pack_cost_minor: StrictInt | None = None
    lot_code: str | None = None
    expiry_date: date | None = None
    reason: str
    idempotency_key: UUID


@dataclass(frozen=True)
class LineValues:
    """What is true of a line now."""

    quantity: int
    pack_size: int
    pack_cost_minor: int | None
    lot_code: str | None
    expiry_date: date | None
    batch_id: UUID | None


class LineCorrected(Conflict):
    """The correction was based on older values. The routes add the line as it is now to the
    details, as the caller may see it."""

    def __init__(self, receipt: GoodsReceipt, line: GoodsReceiptLine) -> None:
        super().__init__("The line was corrected by someone else", code="line_corrected")
        self.receipt = receipt
        self.line = line


def _values(row: GoodsReceiptLine | GoodsReceiptCorrection) -> LineValues:
    return LineValues(
        row.quantity,
        row.pack_size,
        row.pack_cost_minor,
        row.lot_code,
        row.expiry_date,
        row.batch_id,
    )


def _delivered(line: LineValues) -> Delivered:
    cost = line.pack_cost_minor
    return Delivered(
        line.quantity,
        None if cost is None else unit_cost_micro(cost, line.pack_size),
        line.lot_code,
        line.expiry_date,
    )


# ---- reading ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CorrectionRow:
    correction: GoodsReceiptCorrection
    corrected_by_name: str | None


def corrections_of(session: Session, receipt: GoodsReceipt) -> dict[UUID, list[CorrectionRow]]:
    """Per corrected line, oldest first."""
    found: dict[UUID, list[CorrectionRow]] = {}
    if receipt.status != "posted":
        return found
    for correction, name in session.execute(
        select(GoodsReceiptCorrection, User.display_name)
        .outerjoin(User, User.id == GoodsReceiptCorrection.corrected_by)
        .where(GoodsReceiptCorrection.receipt_id == receipt.id)
        .order_by(GoodsReceiptCorrection.line_id, GoodsReceiptCorrection.sequence)
    ):
        found.setdefault(correction.line_id, []).append(CorrectionRow(correction, name))
    return found


def values_now(line: GoodsReceiptLine, corrections: list[CorrectionRow]) -> LineValues:
    return _values(corrections[-1].correction if corrections else line)


def differences_now(ctx: Ctx, receipt_id: UUID) -> list[dict[str, Any]]:
    """The delivery's differences with its corrections: what it was posted with, had the right
    quantities been counted."""
    found = receipts.difference(ctx, receipt_id)
    receipt = receipts.get_receipt(ctx, receipt_id)
    corrected = corrections_of(ctx.session, receipt)
    if not corrected:
        return found
    changes: dict[str, int] = {}
    for line in receipts.lines_of(ctx.session, receipt_id):
        change = values_now(line, corrected.get(line.id, [])).quantity - line.quantity
        changes[str(line.product_id)] = changes.get(str(line.product_id), 0) + change
    result = []
    for d in found:
        now = d["received_now"] + changes.get(d["product_id"], 0)
        missing = d["received_now"] + d["short"] - d["over"]  # what the order still waited for
        ordered = receipt.order_id is not None
        result.append(
            d
            | {
                "received_now": now,
                "short": max(missing - now, 0) if ordered else 0,
                "over": max(now - missing, 0) if ordered else 0,
            }
        )
    return result


# ---- correcting -------------------------------------------------------------------------------


def _replay(ctx: Ctx, key: UUID, request_hash: str) -> GoodsReceiptCorrection | None:
    found = ctx.session.scalar(
        select(GoodsReceiptCorrection).where(GoodsReceiptCorrection.idempotency_key == key)
    )
    if found is not None and found.request_hash != request_hash:
        raise _key_reused()
    return found


def _key_reused() -> Conflict:
    return Conflict("This key was used for another correction", code="idempotency_conflict")


def _wanted(ctx: Ctx, data: ReceiptCorrectionIn, now: LineValues) -> LineValues:
    """The line as it really was. Whether a cost is known is not told without costs.view."""
    sent = data.model_fields_set
    changes: dict[str, Any] = {}
    if data.quantity is not None:
        if not 0 <= data.quantity <= MAX_DELTA:
            raise ValidationFailed("Invalid quantity", code="quantity_invalid")
        changes["quantity"] = data.quantity
    if data.pack_size is not None:
        suppliers.check_pack_size(data.pack_size)
        if data.pack_size != now.pack_size and not receipts.sees_costs(ctx):
            raise receipts.need_costs("Changing the pack size of a cost needs costs.view")
        changes["pack_size"] = data.pack_size
    if "pack_cost_minor" in sent:
        if data.pack_cost_minor is not None:
            suppliers.check_pack_cost(data.pack_cost_minor)
        changes["pack_cost_minor"] = data.pack_cost_minor
    if "lot_code" in sent:
        changes["lot_code"] = receipts.clean_text(data.lot_code)
    if "expiry_date" in sent:
        changes["expiry_date"] = data.expiry_date
    wanted = replace(now, **changes)
    if wanted.lot_code is not None and wanted.expiry_date is None:
        raise ValidationFailed("A lot code needs an expiry date", code="lot_needs_expiry")
    if wanted == now:
        raise Conflict("The line already says this", code="nothing_to_correct")
    return wanted


def _check_expiry(
    ctx: Ctx, receipt: GoodsReceipt, line: GoodsReceiptLine, old: LineValues, new: LineValues
) -> None:
    """As at posting, for the day of the delivery: a date may have passed since. Goods that
    entered without a date before the product tracked expiry may stay without one."""
    if new.quantity == 0 or (new.expiry_date == old.expiry_date and old.quantity > 0):
        return
    details = {"line_ids": [str(line.id)]}
    if new.expiry_date is None:
        if tracks_expiry(ctx.session, {line.product_id})[line.product_id]:
            raise ValidationFailed(
                "An expiry date is missing", code="expiry_required", details=details
            )
        return
    store = get_store(ctx.session, receipt.store_id)
    assert receipt.posted_at is not None
    delivered = business_day(receipt.posted_at, store.timezone, store.business_day_cutoff)
    if new.expiry_date < delivered:
        raise ValidationFailed(
            "Goods past their expiry date are recorded as damaged",
            code="already_expired",
            details=details,
        )


def _require_known_pack(
    ctx: Ctx, receipt: GoodsReceipt, line: GoodsReceiptLine, now: LineValues
) -> None:
    order_line = (
        ctx.session.get(PurchaseOrderLine, line.order_line_id) if line.order_line_id else None
    )
    source = line.cost_source or (None if now.pack_cost_minor is None else "typed")
    receipts.require_known_pack(
        Cost(now.pack_size, now.pack_cost_minor, source),
        receipts.found_cost(ctx, receipt, line.product_id, order_line),
        line.product_id,
    )


def correct_line(
    ctx: Ctx, receipt_id: UUID, line_id: UUID, data: ReceiptCorrectionIn
) -> tuple[GoodsReceiptCorrection, bool]:
    """The correction, and whether it was made now: sent again with the same key, it returns the
    one made the first time."""
    session = ctx.session
    request_hash = orders.hash_request(
        {"receipt_id": str(receipt_id), "line_id": str(line_id)}
        # what it was based on is not part of what is asked for: the key finds it all the same
        | data.model_dump(
            mode="json", exclude_unset=True, exclude={"idempotency_key", "base_sequence"}
        )
    )
    if "pack_cost_minor" in data.model_fields_set and not receipts.sees_costs(ctx):
        raise receipts.need_costs("Setting a cost needs costs.view")
    reason = required_reason(data.reason)
    refuse_card_text(reason)

    receipt = receipts.lock_receipt(ctx, receipt_id)
    stored = _replay(ctx, data.idempotency_key, request_hash)
    if stored is not None:
        return stored, False
    if receipt.status == "cancelled":
        raise Conflict("The delivery was cancelled", code="receipt_cancelled")
    if receipt.status != "posted":
        raise Conflict("A draft is edited, not corrected", code="receipt_not_posted")
    assert receipt.posted_at is not None
    line = session.get(GoodsReceiptLine, line_id)
    if line is None or line.receipt_id != receipt.id:
        raise NotFound(
            "The line is not on this delivery. A missing product is received as another "
            "delivery, without an order",
            code="receipt_line_not_found",
        )
    latest = session.scalar(
        select(GoodsReceiptCorrection)
        .where(GoodsReceiptCorrection.line_id == line.id)
        .order_by(GoodsReceiptCorrection.sequence.desc())
        .limit(1)
    )
    if data.base_sequence != (latest.sequence if latest else 0):
        raise LineCorrected(receipt, line)
    old = _values(latest or line)
    new = _wanted(ctx, data, old)
    if data.pack_cost_minor is not None and data.pack_size is None:
        _require_known_pack(ctx, receipt, line, old)
    _check_expiry(ctx, receipt, line, old, new)

    order = orders.lock_order(ctx, receipt.order_id) if receipt.order_id else None
    suppliers.lock_supply_shared(session)
    cost_changed = (old.pack_size, old.pack_cost_minor) != (new.pack_size, new.pack_cost_minor)
    if cost_changed and new.pack_cost_minor is not None:
        suppliers.record_delivery_costs(
            ctx,
            receipt.supplier_id,
            {line.product_id: [(new.pack_size, new.pack_cost_minor)]},
            replacing=(old.pack_size, old.pack_cost_minor),
        )
    lock_records(ctx)
    now = ctx.clock.now()
    correction_id = uuid7()
    delivered = _delivered(new)
    stock = lock_stock(ctx, [line.product_id])[line.product_id]
    change = new.quantity - old.quantity
    counted = keep_as_counted(
        ctx,
        line.product_id,
        change,
        stock.average,
        document_place=line.ledger_position,
        document_id=correction_id,
        batch_id=old.batch_id,
        brought=new.quantity,
        in_history=True,
        reason=reason,
        occurred_at=now,
    )
    average, replayed = stock.average, None
    if cost_changed or change:
        history = replay_from(
            session,
            receipt,
            line.id,
            delivered.quantity,
            delivered.unit_cost_micro,
            change=change,
            balance=stock.quantity + (0 if counted else change),
            counted=counted,
        )
        replayed = history is not None
        if history is not None:
            average = history.average
    corrected = correct_receipt(
        ctx,
        product_id=line.product_id,
        old=_delivered(old),
        new=delivered,
        batch_id=old.batch_id,
        average=average,
        delivered_at=receipt.posted_at,
        correction_id=correction_id,
        reason=reason,
        reference=("goods_receipt", receipt.id),
        occurred_at=now,
    )
    correction = GoodsReceiptCorrection(
        id=correction_id,
        receipt_id=receipt.id,
        line_id=line.id,
        sequence=latest.sequence + 1 if latest else 1,
        quantity=new.quantity,
        pack_size=new.pack_size,
        pack_cost_minor=new.pack_cost_minor,
        lot_code=new.lot_code,
        expiry_date=new.expiry_date,
        previous_batch_id=old.batch_id,
        batch_id=corrected.batch_id,
        movement_id=corrected.movement_id,
        average_before_micro=corrected.average_before,
        average_after_micro=corrected.average_after,
        average_replayed=replayed,
        reason=reason,
        corrected_by=ctx.actor.user_id,
        corrected_at=now,
        idempotency_key=data.idempotency_key,
        request_hash=request_hash,
    )
    try:
        with session.begin_nested():
            session.add(correction)
    except IntegrityError as exc:
        # the receipt is locked, so the twin of the key belongs to another one
        if catalogue.constraint_name(exc) != KEY_CONSTRAINT:
            raise
        raise _key_reused() from exc
    if order is not None and new.quantity != old.quantity:
        for ordered in order.lines:
            if ordered.id == line.order_line_id:
                ordered.quantity_received += new.quantity - old.quantity
        orders.refresh_status(order, now)
    session.flush()
    # No costs, and no free text but the reason, in the audit of a delivery.
    audit.record(
        ctx,
        action="goods_in.correct",
        entity_type="goods_receipt",
        entity_id=receipt.id,
        before={"quantity": old.quantity, "expiry_date": old.expiry_date},
        after={
            "line_id": line.id,
            "product_id": line.product_id,
            "quantity": new.quantity,
            "expiry_date": new.expiry_date,
            "cost_changed": cost_changed,
            "average_replayed": replayed,
            "order_status": order.status if order else None,
            "counted_since": counted.number if counted else None,
        },
        reason=reason,
    )
    return correction, True
