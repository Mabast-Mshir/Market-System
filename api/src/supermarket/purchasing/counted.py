"""Corrections of a document whose goods have been counted since.

A posted stock count made the stock what is really there, whatever the documents said. When a
delivery that it counted is corrected later, or a supplier return voided, by some quantity, the
stock already says so. So first the count's correction gives way by that quantity, in a movement
of its own, and then the document is corrected as usual: the stock stays, and what the count had
put down to a loss is put where it belongs.

Only a count that saw the goods matters: the document was posted before the product's stockroom
entry, or, if one area was counted, before its last one (count_rules). Everything here happens
under the lock of the product's balance.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import and_, exists, func, literal, or_, select, true
from sqlalchemy.orm import Session

from supermarket.core.context import Ctx
from supermarket.purchasing.receipt_models import GoodsReceiptCorrection, GoodsReceiptLine
from supermarket.purchasing.supplier_return_models import SupplierReturn
from supermarket.stock.batches import drawn_by
from supermarket.stock.count_models import (
    StockCount,
    StockCountEntry,
    StockCountOffset,
    StockCountResult,
)
from supermarket.stock.count_rules import goods_seen
from supermarket.stock.models import StockBatch, StockBatchEntry, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement


class Settled(NamedTuple):
    """A count that has posted a product."""

    count_id: UUID
    number: str
    place: UUID  # when it did, among the product's movements
    movement_id: UUID | None  # None: there was nothing to correct
    correction: int
    unit_cost_micro: int | None  # of that movement
    goods_seen: UUID  # documents posted before this place were counted


@dataclass(frozen=True)
class CountedSince:
    number: str  # of the latest count
    quantity: int  # by how much its correction gave way
    place: UUID | None  # where the cost history has that (cost_history.py)


def batches_now(session: Session, batch_ids: Collection[UUID]) -> dict[UUID, UUID | None]:
    """Where the goods of each batch are kept now: in the batch itself, unless a correction of
    its date closed it for another one, or for none."""
    now: dict[UUID, UUID | None] = {batch_id: batch_id for batch_id in batch_ids}
    looking = set(batch_ids)
    while looking:
        replaced = dict(
            session.execute(
                select(
                    GoodsReceiptCorrection.previous_batch_id, GoodsReceiptCorrection.batch_id
                ).where(
                    GoodsReceiptCorrection.previous_batch_id.in_(looking),
                    GoodsReceiptCorrection.previous_batch_id.is_distinct_from(
                        GoodsReceiptCorrection.batch_id
                    ),
                )
            ).all()
        )
        now = {
            first: replaced.get(last, last) if last is not None else None
            for first, last in now.items()
        }
        looking = {batch_id for batch_id in replaced.values() if batch_id is not None}
    return now


def _settled(session: Session, store_id: UUID, product_id: UUID) -> list[Settled]:
    """The counts that posted the product, the first one first. One that failed on it does not
    count; one that is still being posted does, if it is done with the product."""
    entry, result = StockCountEntry, StockCountResult
    rows = session.execute(
        select(
            StockCount.id,
            StockCount.number,
            func.coalesce(result.ledger_position, StockCount.ledger_position).label("place"),
            result.movement_id,
            func.coalesce(result.correction, 0).label("correction"),
            result.unit_cost_micro,
            entry.area,
            entry.ledger_position,
        )
        .join(entry, entry.count_id == StockCount.id)
        .outerjoin(
            result, and_(result.count_id == StockCount.id, result.product_id == entry.product_id)
        )
        .where(
            StockCount.store_id == store_id,
            entry.product_id == product_id,
            entry.replaced_at.is_(None),
            or_(
                result.correction.is_not(None),
                and_(result.count_id.is_(None), StockCount.status == "posted"),
            ),
        )
        .order_by(entry.ledger_position)
    ).all()
    entries: dict[UUID, list[tuple[str, UUID]]] = {}
    for row in rows:
        entries.setdefault(row.id, []).append((row.area, row.ledger_position))
    found = {
        row.id: Settled(
            row.id,
            row.number,
            row.place,
            row.movement_id,
            row.correction,
            row.unit_cost_micro,
            goods_seen(entries[row.id]),
        )
        for row in rows
    }
    return sorted(found.values(), key=lambda settled: settled.place)


def _batches_before(session: Session, batch_id: UUID) -> set[UUID]:
    """The batch, and those that held the same goods until a correction of their date or lot."""
    link = GoodsReceiptCorrection
    chain = select(literal(batch_id, link.batch_id.type).label("id")).cte(recursive=True)
    chain = chain.union(  # not UNION ALL: a corrupt cycle ends
        select(link.previous_batch_id)
        .join(chain, link.batch_id == chain.c.id)
        # null: the goods had no known batch
        .where(link.previous_batch_id.is_not(None))
    )
    return set(session.scalars(select(chain.c.id)))


def _sent_out(session: Session, batch_id: UUID, before: UUID | None, voiding: UUID | None) -> int:
    """How much sales, waste and returns to the supplier have taken of the goods in a batch, or
    had by a place in the ledger, also while another batch held them, under the date that was
    typed first. A return that is voided by now, or is just being (`voiding`), took nothing,
    whenever it was voided: its goods never left."""
    entry, movement = StockBatchEntry, StockMovement
    voided = exists().where(
        movement.movement_type == "supplier_return",
        SupplierReturn.id == movement.reference_id,
        or_(SupplierReturn.status == "voided", SupplierReturn.id == voiding),
    )
    taken = session.scalar(
        select(func.sum(entry.quantity_delta))
        .join(
            movement,
            and_(movement.id == entry.movement_id, movement.occurred_at == entry.occurred_at),
        )
        .where(
            entry.batch_id.in_(_batches_before(session, batch_id)),
            movement.id < before if before is not None else true(),
            movement.movement_type.not_in(
                ("received", "receipt_correction", "count_correction", "opening_balance")
            ),
            ~voided,
        )
    )
    return max(-int(taken or 0), 0)


def _brought(session: Session, batch_id: UUID) -> int | None:
    """What really came with the delivery whose goods a batch holds, as far as is known now."""
    line, correction = GoodsReceiptLine, GoodsReceiptCorrection
    corrected = select(correction.line_id).where(correction.batch_id == batch_id)
    return session.scalar(
        select(func.coalesce(correction.quantity, line.quantity))
        .select_from(line)
        .outerjoin(correction, correction.line_id == line.id)
        .where(or_(line.batch_id == batch_id, line.id.in_(corrected)))
        .order_by(correction.sequence.desc())
        .limit(1)
    )


def room_in(
    session: Session,
    batch: StockBatch,
    *,
    before: UUID | None = None,
    voiding: UUID | None = None,
) -> int:
    """How much a batch can get back: it never holds more than came with it, less what has gone
    out of it (by a place in the ledger, if that is given)."""
    brought = _brought(session, batch.id)
    if brought is None:
        return 0
    left = brought - _sent_out(session, batch.id, before, voiding)
    return max(left - batch.quantity_remaining, 0)


def _refill(
    ctx: Ctx,
    product_id: UUID,
    count: Settled,
    quantity: int,
    own: UUID | None,
    brought: int,
) -> dict[UUID, int]:
    """What each batch gets back when `count`, the first that saw a document, is taken back by
    `quantity`, because that much of the document never came. The document's correction then takes
    `quantity` out of its own batch, so what is given back here decides what the batches hold.

    The aim is what they would hold had the document been typed right. Its own batch holds no more
    than really came, `brought`, less what had been sold of it by the time of the count: what it
    has beyond that are goods of other batches, which the count drew too much from. They get it
    back, the last to expire first, because what the count really found missing is taken to be the
    first to expire, and none of them more than came with it. A document without a batch had all
    of its surplus in the others. (What was
    sold after the count stays with the batches it was taken from.)"""
    session = ctx.session
    offsets = session.execute(
        select(StockCountOffset.movement_id, StockCountOffset.quantity).where(
            StockCountOffset.store_id == ctx.store_id,
            StockCountOffset.product_id == product_id,
            StockCountOffset.first_count_id == count.count_id,
        )
    ).all()
    movements = [o.movement_id for o in offsets]
    if count.movement_id is not None:
        movements.append(count.movement_id)
    drawn = drawn_by(session, movements)
    kept_in = batches_now(session, {b for taken in drawn.values() for b in taken})
    left: dict[UUID, int] = {}
    for taken in drawn.values():
        for batch_id, taken_quantity in taken.items():
            now = kept_in[batch_id]
            if now is not None:
                left[now] = left.get(now, 0) + taken_quantity
    missing = max(-(count.correction + sum(o.quantity for o in offsets) + quantity), 0)
    others = {b: n for b, n in left.items() if n > 0 and b != own}
    back = {}
    surplus = quantity
    own_batch = session.get(StockBatch, own, populate_existing=True) if own is not None else None
    if own_batch is not None:
        own_left = max(brought - _sent_out(session, own_batch.id, count.place, None), 0)
        surplus = min(max(own_batch.quantity_remaining - own_left, 0), quantity)
        back[own_batch.id] = quantity - surplus
    else:
        surplus = min(surplus, max(sum(others.values()) - missing, 0))
    batches = session.scalars(select(StockBatch).where(StockBatch.id.in_(others))).all()
    for batch in sorted(batches, key=lambda b: (b.expiry_date, b.id), reverse=True):
        room = room_in(session, batch, before=count.place)
        back[batch.id] = min(others[batch.id], surplus, room)
        surplus -= back[batch.id]
    return {batch_id: given for batch_id, given in back.items() if given > 0}


def keep_as_counted(
    ctx: Ctx,
    product_id: UUID,
    change: int,
    average: int | None,
    *,
    document_place: UUID | None,
    document_id: UUID,
    batch_id: UUID | None = None,
    brought: int = 0,
    in_history: bool,
    reason: str,
    occurred_at: datetime,
) -> CountedSince | None:
    """Before a document changes the stock by `change`: move it by as much the other way, if the
    goods have been counted since. Returns None, and does nothing, if they have not.

    `document_place` is where the document is among the product's movements (None: before the
    ledger kept places), `document_id` the correction or the voided return, `batch_id` the
    document's own batch and `brought` what really came of it. `average` is the product's, for a
    count that had nothing to correct: else its correction is taken back at its own unit cost.
    `in_history`: the cost history has the document corrected in its place,
    so the count's correction gives way in its place too, that of the first count that saw it."""
    assert ctx.store_id is not None
    counts = [
        settled
        for settled in _settled(ctx.session, ctx.store_id, product_id)
        if document_place is None or document_place < settled.goods_seen
    ]
    if not change or not counts:
        return None
    first, latest = counts[0], counts[-1]
    back = _refill(ctx, product_id, first, -change, batch_id, brought) if change < 0 else {}
    movement = record_movement(
        ctx,
        product_id=product_id,
        movement_type=MovementType.COUNT_CORRECTION,
        quantity_delta=-change,
        reason=reason,
        reference=("stock_count", latest.count_id),
        batches_back=back,
        gives_way=True,
        unit_cost_micro=first.unit_cost_micro if first.movement_id else average,
        occurred_at=occurred_at,
    )
    place = first.place if in_history else None
    ctx.session.add(
        StockCountOffset(
            movement_id=movement.id,
            store_id=ctx.store_id,
            product_id=product_id,
            count_id=latest.count_id,
            quantity=-change,
            document_id=document_id,
            first_count_id=first.count_id,
            history_place=place,
        )
    )
    ctx.session.flush()
    return CountedSince(latest.number, -change, place)


def counted_since(session: Session, document_ids: Collection[UUID]) -> dict[tuple[UUID, UUID], str]:
    """Per correction or voided return, and product: the number of the count that had counted the
    goods, so that the stock stayed as it was."""
    rows = session.execute(
        select(StockCountOffset.document_id, StockCountOffset.product_id, StockCount.number)
        .join(StockCount, StockCount.id == StockCountOffset.count_id)
        .where(StockCountOffset.document_id.in_(document_ids))
    )
    return {(document_id, product_id): number for document_id, product_id, number in rows}
