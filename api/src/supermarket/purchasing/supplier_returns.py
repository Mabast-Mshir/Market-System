"""Returns to suppliers: goods leave the stock at the average cost, in one transaction.

A named batch must hold what is returned from it; without one, the goods come from the batches
that expire first. Stock records can be wrong, so more than the recorded stock may be returned
once the caller confirms it: the balance then goes negative.

Voiding, once and with a reason, brings the goods back at the cost they left at and into the
batches they left. It never changes the average. If they have been counted since, the stock has
them already and stays as it is (counted.py).

Lock order, as for deliveries (receipts.py): the return's row, the store's records (shared),
`store_counters`, then stock in product order.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.catalogue import service as catalogue
from supermarket.checkout.free_text import refuse_card_text
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.purchasing import orders, receipts
from supermarket.purchasing.counted import batches_now, keep_as_counted, room_in
from supermarket.purchasing.supplier_return_models import SupplierReturn, SupplierReturnLine
from supermarket.stock.batches import batch_invalid, batch_short, drawn_by
from supermarket.stock.models import StockBatch
from supermarket.stock.rules import MAX_DELTA, MovementType
from supermarket.stock.service import (
    StockNow,
    lock_records,
    lock_stock,
    record_movement,
    required_reason,
)
from supermarket.stores.service import lock_counter
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import Supplier

PAGE_SIZE = 50
NOTES_MAX = 1000
LINES_MAX = 1_000  # posting holds the products' locks for all of them
KEY_CONSTRAINT = "supplier_returns_idempotency_key_key"


class SupplierReturnLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    quantity: StrictInt  # base units
    batch_id: UUID | None = None
    reason: str


class SupplierReturnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_id: UUID
    lines: list[SupplierReturnLineIn]
    credit_note_number: str | None = None
    expected_credit_minor: StrictInt | None = None  # needs costs.view
    notes: str | None = None
    allow_negative: StrictBool = False  # confirmed: more than the recorded stock
    idempotency_key: UUID


@dataclass(frozen=True)
class ReturnSummary:
    supplier_return: SupplierReturn
    supplier: Supplier
    posted_by_name: str | None
    voided_by_name: str | None
    line_count: int


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return ctx.store_id


# ---- reading ----------------------------------------------------------------------------------


def _query(ctx: Ctx, return_id: UUID):
    return select(SupplierReturn).where(
        SupplierReturn.id == return_id, SupplierReturn.store_id == _store_id(ctx)
    )


def get_supplier_return(ctx: Ctx, return_id: UUID) -> SupplierReturn:
    found = ctx.session.scalar(_query(ctx, return_id))
    if found is None:
        raise NotFound("Supplier return not found")
    return found


def lines_of(session: Session, return_id: UUID) -> list[SupplierReturnLine]:
    return list(
        session.scalars(
            select(SupplierReturnLine)
            .where(SupplierReturnLine.return_id == return_id)
            .order_by(SupplierReturnLine.position)
        )
    )


def _summaries():
    posted, voided = aliased(User), aliased(User)
    count = (
        select(func.count())
        .where(SupplierReturnLine.return_id == SupplierReturn.id)
        .correlate(SupplierReturn)
        .scalar_subquery()
    )
    return (
        select(SupplierReturn, Supplier, posted.display_name, voided.display_name, count)
        .join(Supplier, Supplier.id == SupplierReturn.supplier_id)
        .outerjoin(posted, posted.id == SupplierReturn.posted_by)
        .outerjoin(voided, voided.id == SupplierReturn.voided_by)
    )


def summary_of(ctx: Ctx, found: SupplierReturn) -> ReturnSummary:
    return ReturnSummary(
        *ctx.session.execute(_summaries().where(SupplierReturn.id == found.id)).one()
    )


def list_supplier_returns(
    ctx: Ctx, *, supplier_id: UUID | None, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[ReturnSummary], str | None]:
    """Newest first."""
    stmt = _summaries().where(SupplierReturn.store_id == _store_id(ctx))
    if supplier_id is not None:
        stmt = stmt.where(SupplierReturn.supplier_id == supplier_id)
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(SupplierReturn.posted_at, SupplierReturn.id) < tuple_(at, last_id))
    rows = ctx.session.execute(
        stmt.order_by(SupplierReturn.posted_at.desc(), SupplierReturn.id.desc()).limit(limit + 1)
    ).all()
    items = [ReturnSummary(*row) for row in rows[:limit]]
    if len(rows) <= limit:
        return items, None
    last = items[-1].supplier_return
    return items, encode_time_cursor(last.posted_at, last.id)


def open_batches(ctx: Ctx, product_id: UUID) -> list[StockBatch]:
    """The batches of a product that still hold goods, the first to expire first."""
    catalogue.get_product(ctx.session, product_id)
    return list(
        ctx.session.scalars(
            select(StockBatch)
            .where(
                StockBatch.store_id == _store_id(ctx),
                StockBatch.product_id == product_id,
                StockBatch.quantity_remaining > 0,
            )
            .order_by(StockBatch.expiry_date, StockBatch.received_at, StockBatch.id)
        )
    )


# ---- posting ----------------------------------------------------------------------------------


def _replay(ctx: Ctx, key: UUID, request_hash: str) -> SupplierReturn | None:
    found = ctx.session.scalar(select(SupplierReturn).where(SupplierReturn.idempotency_key == key))
    if found is None:
        return None
    if found.store_id != ctx.store_id or found.request_hash != request_hash:
        raise Conflict("This key was used for another return", code="idempotency_conflict")
    return found


def _clean_notes(notes: str | None) -> str | None:
    cleaned = (notes or "").strip() or None
    if cleaned is not None:
        if len(cleaned) > NOTES_MAX:
            raise ValidationFailed(f"At most {NOTES_MAX} characters", code="order_notes_too_long")
        refuse_card_text(cleaned)
    return cleaned


def _checked_reasons(lines: Sequence[SupplierReturnLineIn]) -> list[str]:
    if not lines:
        raise ValidationFailed("The return has no lines", code="supplier_return_empty")
    if len(lines) > LINES_MAX:
        raise ValidationFailed(f"At most {LINES_MAX} lines", code="supplier_return_too_many_lines")
    reasons = []
    totals: dict[UUID, int] = {}
    for line in lines:
        # voiding brings a product's total back in one movement
        totals[line.product_id] = totals.get(line.product_id, 0) + line.quantity
        if line.quantity < 1 or totals[line.product_id] > MAX_DELTA:
            raise ValidationFailed("Invalid quantity", code="quantity_invalid")
        reasons.append(required_reason(line.reason))
        refuse_card_text(reasons[-1])
    return reasons


def _check_batches(ctx: Ctx, lines: Sequence[SupplierReturnLineIn]) -> None:
    """The products' stock is locked, so what a batch holds stays."""
    wanted: dict[UUID, int] = {}
    for line in lines:
        if line.batch_id is not None:
            wanted[line.batch_id] = wanted.get(line.batch_id, 0) + line.quantity
    if not wanted:
        return
    batches = {
        b.id: b
        for b in ctx.session.scalars(
            select(StockBatch)
            .where(StockBatch.id.in_(wanted), StockBatch.store_id == ctx.store_id)
            .execution_options(populate_existing=True)
        )
    }
    for line in lines:
        if line.batch_id is None:
            continue
        batch = batches.get(line.batch_id)
        if batch is None or batch.product_id != line.product_id:
            raise batch_invalid(line.batch_id)
        if batch.quantity_remaining < wanted[batch.id]:
            raise batch_short(batch)


def _check_stock(lines: Sequence[SupplierReturnLineIn], stock: dict[UUID, StockNow]) -> None:
    wanted: dict[UUID, int] = {}
    for line in lines:
        wanted[line.product_id] = wanted.get(line.product_id, 0) + line.quantity
    over = [
        {"product_id": str(product_id), "balance": stock[product_id].quantity, "quantity": quantity}
        for product_id, quantity in wanted.items()
        if quantity > stock[product_id].quantity
    ]
    if over:
        raise Conflict(
            "More than the recorded stock: confirm to return it all the same",
            code="supplier_return_over_stock",
            details={"products": over},
        )


def create_supplier_return(ctx: Ctx, data: SupplierReturnIn) -> tuple[SupplierReturn, bool]:
    """Post a return: it, and whether it was made now. A retry with the same key returns the one
    made the first time."""
    session, store_id = ctx.session, _store_id(ctx)
    request_hash = orders.hash_request(
        data.model_dump(mode="json", exclude_unset=True, exclude={"idempotency_key"})
    )
    early = _replay(ctx, data.idempotency_key, request_hash)
    if early is not None:
        return early, False
    credit = data.expected_credit_minor
    if credit is not None:
        if not receipts.sees_costs(ctx):
            raise receipts.need_costs("Setting an expected credit needs costs.view")
        if not 0 <= credit <= MAX_AMOUNT_MINOR:
            raise ValidationFailed("Invalid amount", code="amount_invalid")
    reasons = _checked_reasons(data.lines)
    credit_note, notes = receipts.clean_text(data.credit_note_number), _clean_notes(data.notes)
    supplier = suppliers.get_supplier(session, data.supplier_id)

    lock_records(ctx)
    counter = lock_counter(session, store_id)
    raced = _replay(ctx, data.idempotency_key, request_hash)  # committed while we waited
    if raced is not None:
        return raced, False
    now = ctx.clock.now()
    made = SupplierReturn(
        id=uuid7(),
        store_id=store_id,
        number=f"SR-{counter.next_sr_number:06d}",
        supplier_id=supplier.id,
        status="posted",
        credit_note_number=credit_note,
        expected_credit_minor=credit,
        notes=notes,
        posted_by=ctx.actor.user_id,
        posted_at=now,
        idempotency_key=data.idempotency_key,
        request_hash=request_hash,
    )
    try:
        with session.begin_nested():  # before stock: a refused key moves nothing
            session.add(made)
    except IntegrityError as exc:
        # the counter is locked, so the twin of the key belongs to another store
        if catalogue.constraint_name(exc) != KEY_CONSTRAINT:
            raise
        raise Conflict("This key was used for another return", code="idempotency_conflict") from exc
    counter.next_sr_number += 1

    # From here on the tills wait for the products of the return.
    stock = lock_stock(ctx, [line.product_id for line in data.lines])
    _check_batches(ctx, data.lines)
    if not data.allow_negative:
        _check_stock(data.lines, stock)
    # Named batches first: a line without one must not empty the batch another line names.
    in_order = sorted(
        enumerate(data.lines),
        key=lambda item: (item[1].product_id, item[1].batch_id is None, item[0]),
    )
    written = []
    for index, line in in_order:
        movement = record_movement(
            ctx,
            product_id=line.product_id,
            movement_type=MovementType.SUPPLIER_RETURN,
            quantity_delta=-line.quantity,
            reason=reasons[index],
            reference=("supplier_return", made.id),
            batch_id=line.batch_id,
            occurred_at=now,
        )
        written.append(
            SupplierReturnLine(
                return_id=made.id,
                position=index + 1,
                product_id=line.product_id,
                quantity=line.quantity,
                batch_id=line.batch_id,
                reason=reasons[index],
                unit_cost_micro=movement.unit_cost_micro,
                movement_id=movement.id,
            )
        )
    session.add_all(written)
    session.flush()
    _record(
        ctx,
        "supplier_return.post",
        made,
        {
            "number": made.number,
            "supplier_id": supplier.id,
            "allow_negative": data.allow_negative,
            "lines": [
                {"product_id": ln.product_id, "quantity": ln.quantity, "batch_id": ln.batch_id}
                for ln in data.lines
            ],
        },
    )
    return made, True


def _record(
    ctx: Ctx, action: str, made: SupplierReturn, after: dict[str, Any], reason: str | None = None
) -> None:
    """No costs, and no notes, in the audit of a return."""
    audit.record(
        ctx,
        action=action,
        entity_type="supplier_return",
        entity_id=made.id,
        after=after,
        reason=reason,
    )


# ---- voiding ----------------------------------------------------------------------------------


def void_supplier_return(ctx: Ctx, return_id: UUID, reason: str) -> tuple[SupplierReturn, bool]:
    """The goods never left. The return, and whether it was voided now: the same request sent
    again answers the voided return."""
    session = ctx.session
    cleaned = required_reason(reason)
    refuse_card_text(cleaned)
    made = session.scalar(
        _query(ctx, return_id).with_for_update().execution_options(populate_existing=True)
    )
    if made is None:
        raise NotFound("Supplier return not found")
    if made.status == "voided":
        if (made.voided_by, made.void_reason) == (ctx.actor.user_id, cleaned):
            return made, False
        raise Conflict("The return was already voided", code="supplier_return_voided")
    lines = lines_of(session, made.id)
    lock_records(ctx)
    stock = lock_stock(ctx, [ln.product_id for ln in lines])
    # Read under the locks: a correction may just have moved a batch to its right date.
    drawn = drawn_by(session, [ln.movement_id for ln in lines])
    kept_in = batches_now(session, {b for taken in drawn.values() for b in taken})
    now = ctx.clock.now()
    # One movement a product: what was sold short meanwhile is then set against all of its lines
    # at once. They all left at the same cost, because a return does not change the average.
    by_product: dict[UUID, list[SupplierReturnLine]] = {}
    for line in lines:
        by_product.setdefault(line.product_id, []).append(line)
    counted = []
    for product_id, its_lines in sorted(by_product.items()):
        back: dict[UUID, int] = {}
        for line in its_lines:
            for batch_id, quantity in drawn.get(line.movement_id, {}).items():
                batch_now = kept_in[batch_id]
                if batch_now is not None:
                    back[batch_now] = back.get(batch_now, 0) + quantity
        quantity = sum(ln.quantity for ln in its_lines)
        since = keep_as_counted(
            ctx,
            product_id,
            quantity,
            stock[product_id].average,
            document_place=min(ln.movement_id for ln in its_lines),
            document_id=made.id,
            in_history=False,  # the return and its void are both in it
            reason=cleaned,
            occurred_at=now,
        )
        if since is not None:
            counted.append({"product_id": product_id, "number": since.number})
        # The delivery may have been corrected to less than was sold and sent back since.
        for batch in session.scalars(
            select(StockBatch)
            .where(StockBatch.id.in_(back))
            .execution_options(populate_existing=True)
        ):
            back[batch.id] = min(back[batch.id], room_in(session, batch, voiding=made.id))
        record_movement(
            ctx,
            product_id=product_id,
            movement_type=MovementType.RECEIPT_CORRECTION,
            quantity_delta=quantity,
            reason=cleaned,
            reference=("supplier_return", made.id),
            unit_cost_micro=its_lines[0].unit_cost_micro,
            batches_back=back,
            occurred_at=now,
        )
    made.status = "voided"
    made.voided_by = ctx.actor.user_id
    made.voided_at = now
    made.void_reason = cleaned
    session.flush()
    _record(
        ctx,
        "supplier_return.void",
        made,
        {"number": made.number, "counted_since": counted},
        cleaned,
    )
    return made, True
