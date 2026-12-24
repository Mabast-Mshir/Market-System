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

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from supermarket.core.context import Ctx
from supermarket.purchasing.receipt_models import GoodsReceiptCorrection
from supermarket.stock.batches import drawn_by
from supermarket.stock.count_models import (
    StockCount,
    StockCountEntry,
    StockCountOffset,
    StockCountResult,
)
from supermarket.stock.count_rules import goods_seen
from supermarket.stock.models import StockBatch
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement


class Settled(NamedTuple):
    """A count that has posted a product."""

    count_id: UUID
    number: str
    place: UUID  # when it did, among the product's movements
    movement_id: UUID | None  # None: there was nothing to correct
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
        row.id: Settled(row.id, row.number, row.place, row.movement_id, goods_seen(entries[row.id]))
        for row in rows
    }
    return sorted(found.values(), key=lambda settled: settled.place)


def _refill(
    ctx: Ctx, product_id: UUID, counts: list[Settled], quantity: int, own: UUID | None
) -> dict[UUID, int]:
    """Up to `quantity` of what the counts drew from batches, and have not given back yet, for
    the batches that hold those goods now. The document's own batch comes first, as it held what
    never came; of the others, the last to expire, because what was really lost is taken to be
    the first to expire."""
    session = ctx.session
    movements = [c.movement_id for c in counts if c.movement_id is not None]
    movements += session.scalars(
        select(StockCountOffset.movement_id).where(
            StockCountOffset.store_id == ctx.store_id,
            StockCountOffset.product_id == product_id,
            StockCountOffset.count_id.in_([c.count_id for c in counts]),
        )
    )
    drawn = drawn_by(session, movements)
    kept_in = batches_now(session, {b for taken in drawn.values() for b in taken})
    left: dict[UUID, int] = {}
    for taken in drawn.values():
        for batch_id, taken_quantity in taken.items():
            now = kept_in[batch_id]
            if now is not None:
                left[now] = left.get(now, 0) + taken_quantity
    batches = session.scalars(select(StockBatch).where(StockBatch.id.in_(left))).all()
    back = {}
    for batch in sorted(batches, key=lambda b: (b.id == own, b.expiry_date, b.id), reverse=True):
        given = min(left[batch.id], quantity)
        if given > 0:
            back[batch.id] = given
            quantity -= given
    return back


def keep_as_counted(
    ctx: Ctx,
    product_id: UUID,
    change: int,
    *,
    document_place: UUID | None,
    document_id: UUID,
    batch_id: UUID | None = None,
    in_history: bool,
    reason: str,
    occurred_at: datetime,
) -> CountedSince | None:
    """Before a document changes the stock by `change`: move it by as much the other way, if the
    goods have been counted since. Returns None, and does nothing, if they have not.

    `document_place` is where the document is among the product's movements (None: before the
    ledger kept places), `document_id` the correction or the voided return, `batch_id` the
    document's own batch. `in_history`: the cost history has the document corrected in its place,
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
    back = _refill(ctx, product_id, counts, -change, batch_id) if change < 0 else {}
    movement = record_movement(
        ctx,
        product_id=product_id,
        movement_type=MovementType.COUNT_CORRECTION,
        quantity_delta=-change,
        reason=reason,
        reference=("stock_count", latest.count_id),
        batches_back=back,
        unbatched_first=change > 0,  # what a count adds has no known batch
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
