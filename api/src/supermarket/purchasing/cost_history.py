"""The average cost after a correction: the product's history once more, with the right values.

Every posted delivery line keeps the stock and the average it found. From the corrected line on,
the goods received are replayed with what is true of each line now, in their place; everything
else that moved only changes the quantity. Only a stock count that gave a product without an
average the supplier's cost does so again, if the product still has none by then. Corrections of
deliveries are left out: their effect is in the lines. Where a count had put a wrong delivery
right before its correction, the count's correction is replayed as it would have been: with what
has given way of it since (counted.py), in its own place. So the result is exactly what it would be
had each line been typed right.

The order is that of the movements' ids, which are given under the lock of the balance row.
`occurred_at` is read before that lock is waited for, so it can disagree with what really came
first when a till and a delivery meet.

The ids can still be out of order: two server processes that move a product within the same
millisecond (the rest of an id is random), or a server clock that is set back. If only sales
and the like change places among themselves nothing is lost, but across a delivery the average
would come out wrong although the end adds up. So each later line must also be seen to find the
stock it did find, but for the difference this correction makes. If not, the average is left
alone, and the before-values of the later lines, which came from the wrong values, are cleared:
correcting one of those then leaves the average alone too, instead of starting from them.
"""

import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Uuid, bindparam, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from supermarket.purchasing.counted import CountedSince
from supermarket.purchasing.receipt_models import GoodsReceipt, GoodsReceiptLine
from supermarket.stock.costing import Receipt, Replay, replay, unit_cost_micro

logger = logging.getLogger(__name__)

# A movement may have been timed before it waited for the stock; this only skips old partitions.
_MARGIN = timedelta(days=1)

_LINES = text(
    """
    SELECT l.id, l.ledger_position, l.balance_before, l.average_before_micro,
           coalesce(c.quantity, l.quantity) AS quantity,
           coalesce(c.pack_size, l.pack_size) AS pack_size,
           CASE WHEN c.id IS NULL THEN l.pack_cost_minor ELSE c.pack_cost_minor END AS pack_cost
    FROM goods_receipt_lines l
    JOIN goods_receipts r ON r.id = l.receipt_id
    LEFT JOIN LATERAL (
        SELECT id, quantity, pack_size, pack_cost_minor
        FROM goods_receipt_corrections
        WHERE line_id = l.id ORDER BY sequence DESC LIMIT 1
    ) c ON true
    WHERE l.product_id = :product_id AND r.store_id = :store_id AND r.status = 'posted'
      AND l.ledger_position >= :start
    ORDER BY l.ledger_position
    """
)

# By how much everything else moved the stock after each line and before the next one.
_MOVED = text(
    """
    SELECT width_bucket(coalesce(o.history_place, m.id), :places) AS place,
           CAST(sum(m.quantity_delta) AS bigint) AS moved
    FROM stock_movements m
    LEFT JOIN stock_count_offsets o ON o.movement_id = m.id
    WHERE m.store_id = :store_id AND m.product_id = :product_id
      AND m.occurred_at >= :since AND coalesce(o.history_place, m.id) > :start
      AND m.movement_type <> 'received'
      AND (m.movement_type <> 'receipt_correction'
           OR m.reference_type IS DISTINCT FROM 'goods_receipt')
    GROUP BY 1
    """
).bindparams(bindparam("places", type_=ARRAY(Uuid)))

# The first cost that a stock count gave the product after each line and before the next one.
_FOUND = text(
    """
    SELECT DISTINCT ON (place) width_bucket(r.movement_id, :places) AS place, r.unit_cost_micro
    FROM stock_count_results r
    JOIN stock_counts c ON c.id = r.count_id
    WHERE c.store_id = :store_id AND r.product_id = :product_id
      AND r.set_average AND r.movement_id > :start
    ORDER BY place, r.movement_id
    """
).bindparams(bindparam("places", type_=ARRAY(Uuid)))


def replay_from(
    session: Session,
    receipt: GoodsReceipt,
    line_id: UUID,
    quantity: int,
    cost: int | None,
    *,
    change: int,
    balance: int,
    counted: CountedSince | None = None,
) -> Replay | None:
    """Replay the product of a posted line from that line on, as if it had brought `quantity` at
    `cost`, and renew what the later lines found. `change` is how much more that is than what
    was true of the line so far. The caller holds the lock of the product's balance, which will
    be `balance`. `counted` is what a count's correction has just given way, if the goods were
    counted since: from its place on, the change makes no difference. None if the history does
    not lead there, or not by way of what the later lines found: what the average would be is
    then not known, nor is what they found."""
    # read again: another correction may have renewed it while this one waited for the lock
    start = session.execute(
        select(
            GoodsReceiptLine.product_id,
            GoodsReceiptLine.ledger_position,
            GoodsReceiptLine.balance_before,
            GoodsReceiptLine.average_before_micro,
        ).where(GoodsReceiptLine.id == line_id)
    ).one()

    def unknown(why: str) -> None:
        logger.warning(
            "average cost of product %s in store %s left alone, its history is unclear: %s",
            start.product_id,
            receipt.store_id,
            why,
        )
        later = update(GoodsReceiptLine).where(
            GoodsReceiptLine.product_id == start.product_id,
            GoodsReceiptLine.receipt_id.in_(
                select(GoodsReceipt.id).where(GoodsReceipt.store_id == receipt.store_id)
            ),
            GoodsReceiptLine.balance_before.is_not(None),
        )
        if start.ledger_position is not None:  # without one, it came before all that have one
            later = later.where(GoodsReceiptLine.ledger_position > start.ledger_position)
        session.execute(later.values(balance_before=None, average_before_micro=None))

    if start.ledger_position is None or start.balance_before is None:
        return unknown("the line does not say what it found")
    assert receipt.posted_at is not None
    where = {
        "store_id": receipt.store_id,
        "product_id": start.product_id,
        "start": start.ledger_position,
    }
    lines = session.execute(_LINES, where).all()
    places = [ln.ledger_position for ln in lines]
    since = receipt.posted_at - _MARGIN
    moved = {
        row.place: row.moved
        for row in session.execute(_MOVED, where | {"places": places, "since": since})
    }
    found_costs = {
        row.place: row.unit_cost_micro
        for row in session.execute(_FOUND, where | {"places": places})
    }
    receipts = []
    for place, line in enumerate(lines, start=1):
        if line.id == line_id:
            brought = quantity, cost
        elif line.pack_cost is None:
            brought = line.quantity, None
        else:
            brought = line.quantity, unit_cost_micro(line.pack_cost, line.pack_size)
        receipts.append(Receipt(*brought, moved.get(place, 0), found_costs.get(place)))
    result = replay(start.balance_before, start.average_before_micro, receipts)
    if result.balance != balance:
        return unknown(f"it leads to {result.balance} units, not {balance}")
    for line, (replayed, _) in zip(lines[1:], result.before[1:], strict=True):
        if line.balance_before is None:
            return unknown("a later line does not say what it found")
        found = line.balance_before + change
        if counted is not None and counted.place < line.ledger_position:
            found += counted.quantity
        if replayed != found:
            return unknown(f"a later line found {found} units, not {replayed}")
    renewed = [
        {"id": line.id, "balance_before": found[0], "average_before_micro": found[1]}
        for line, found in zip(lines, result.before, strict=True)
        if found != (line.balance_before, line.average_before_micro)
    ]
    if renewed:
        session.execute(update(GoodsReceiptLine), renewed)
    return result
