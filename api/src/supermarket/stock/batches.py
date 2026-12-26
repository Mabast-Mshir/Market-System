"""Batches: what is left of each delivery that has an expiry date.

Batches are changed by `stock.service` only (`record_movement`, `correct_receipt`), which holds
the lock on the balance row. That lock is what serialises every read and change of a product's
batches in a store, so the batch rows themselves are not locked.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import BigInteger, Uuid, column, func, insert, select, update, values
from sqlalchemy.orm import Session

from supermarket.catalogue.models import Category, Product
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.stock.batch_rules import OpenBatch, draw
from supermarket.stock.models import StockBatch, StockBatchEntry, StockMovement


@dataclass(frozen=True)
class NewBatch:
    """The batch a delivery opens. Its id is known beforehand, for the delivery's own line."""

    lot_code: str | None
    expiry_date: date
    id: UUID = field(default_factory=uuid7)


class Cause(NamedTuple):
    """What changes a batch: a movement, or a correction that moves no stock."""

    occurred_at: datetime
    movement_id: UUID | None = None
    correction_id: UUID | None = None


@dataclass(frozen=True)
class Delivered:
    """What one line of a delivery brought into stock, as recorded or as it really was."""

    quantity: int
    unit_cost_micro: int | None
    lot_code: str | None
    expiry_date: date | None


def tracks_expiry(session: Session, product_ids: Collection[UUID]) -> dict[UUID, bool]:
    """Whether each product tracks expiry: its own setting, else that of its category or the
    nearest ancestor with one, else no. Unknown products are left out."""
    if not product_ids:
        return {}
    products = session.execute(
        select(Product.id, Product.track_expiry, Product.category_id).where(
            Product.id.in_(product_ids)
        )
    ).all()
    tree = {
        c.id: (c.track_expiry, c.parent_id)
        for c in session.execute(select(Category.id, Category.track_expiry, Category.parent_id))
    }
    tracked: dict[UUID, bool] = {}
    for product_id, setting, category_id in products:
        seen: set[UUID] = set()
        # `in seen` guards a corrupt cycle
        while setting is None and category_id is not None and category_id not in seen:
            seen.add(category_id)
            setting, category_id = tree[category_id]
        tracked[product_id] = bool(setting)
    return tracked


def batch_invalid(batch_id: UUID) -> ValidationFailed:
    return ValidationFailed(
        "The batch is not one of this product in this store",
        code="stock_batch_invalid",
        details={"batch_id": str(batch_id)},
    )


def batch_short(batch: StockBatch, **details: int) -> Conflict:
    return Conflict(
        "The batch does not hold that much",
        code="batch_short",
        details={"batch_id": str(batch.id), "remaining": batch.quantity_remaining} | details,
    )


def chosen_batch(session: Session, store_id: UUID, product_id: UUID, batch_id: UUID) -> StockBatch:
    """The batch a person chose, refused unless it is one of this product and store. What it
    holds is certain only while the caller has the product's stock locked."""
    batch = session.get(StockBatch, batch_id, populate_existing=True)
    if batch is None or (batch.store_id, batch.product_id) != (store_id, product_id):
        raise batch_invalid(batch_id)
    return batch


def _add_entries(session: Session, cause: Cause, changes: Sequence[tuple[UUID, int]]) -> None:
    session.execute(
        insert(StockBatchEntry.__table__).values(
            [
                {
                    "id": uuid7(),
                    "batch_id": batch_id,
                    "movement_id": cause.movement_id,
                    "correction_id": cause.correction_id,
                    "occurred_at": cause.occurred_at,
                    "quantity_delta": delta,
                }
                for batch_id, delta in changes
            ]
        )
    )


def _change(session: Session, cause: Cause, changes: Sequence[tuple[UUID, int]]) -> None:
    """Add each quantity (negative: take it out) to its batch, with its entry."""
    changes = [(batch_id, delta) for batch_id, delta in changes if delta]
    if not changes:
        return
    t = StockBatch.__table__.c
    moved = values(column("batch_id", Uuid), column("quantity", BigInteger), name="moved").data(
        changes
    )
    session.execute(
        update(StockBatch.__table__)
        .where(t.id == moved.c.batch_id)
        .values(quantity_remaining=t.quantity_remaining + moved.c.quantity)
    )
    _add_entries(session, cause, changes)


def _open_batches(session: Session, store_id: UUID, product_id: UUID) -> list[OpenBatch]:
    return [
        OpenBatch(*row)
        for row in session.execute(
            select(
                StockBatch.id,
                StockBatch.expiry_date,
                StockBatch.received_at,
                StockBatch.quantity_remaining,
            ).where(
                StockBatch.store_id == store_id,
                StockBatch.product_id == product_id,
                StockBatch.quantity_remaining > 0,
            )
        )
    ]


def held_in_batches(session: Session, store_id: UUID, product_id: UUID) -> int:
    """How much the product's open batches hold in all."""
    return sum(b.remaining for b in _open_batches(session, store_id, product_id))


def open_batch(session: Session, movement: StockMovement, new: NewBatch, balance: int) -> None:
    """Open the batch a delivery brings. `balance` is the stock before the delivery: units that
    were already sold (a negative balance) are taken out of the batch at once, in an entry of
    their own, so that the batches never hold more than the stock."""
    received = movement.quantity_delta
    shortfall = min(received, max(-balance, 0))
    session.execute(
        insert(StockBatch.__table__).values(
            id=new.id,
            store_id=movement.store_id,
            product_id=movement.product_id,
            lot_code=new.lot_code,
            expiry_date=new.expiry_date,
            received_at=movement.occurred_at,
            quantity_received=received,
            quantity_remaining=received - shortfall,
        )
    )
    changes = [(new.id, received)]
    if shortfall:
        changes.append((new.id, -shortfall))
    _add_entries(session, Cause(movement.occurred_at, movement.id), changes)


def draw_down(
    session: Session, movement: StockMovement, first: UUID | None, spare: int | None = None
) -> None:
    """Take a movement's outgoing quantity from the product's open batches. With `spare`, the
    stock that is left, only as much as that no longer covers what they hold."""
    batches = _open_batches(session, movement.store_id, movement.product_id)
    quantity = -movement.quantity_delta
    if spare is not None:
        quantity = max(sum(b.remaining for b in batches) - max(spare, 0), 0)
    drawn = draw(batches, quantity, first=first)
    cause = Cause(movement.occurred_at, movement.id)
    _change(session, cause, [(batch_id, -quantity) for batch_id, quantity in drawn])


def drawn_by(session: Session, movement_ids: Collection[UUID]) -> dict[UUID, dict[UUID, int]]:
    """Per movement, what it took from each batch. One that drew from none is left out."""
    drawn: dict[UUID, dict[UUID, int]] = {}
    for movement_id, batch_id, quantity in session.execute(
        select(
            StockBatchEntry.movement_id,
            StockBatchEntry.batch_id,
            -func.sum(StockBatchEntry.quantity_delta),
        )
        .where(StockBatchEntry.movement_id.in_(movement_ids))
        .group_by(StockBatchEntry.movement_id, StockBatchEntry.batch_id)
    ):
        drawn.setdefault(movement_id, {})[batch_id] = int(quantity)
    return drawn


def put_back(
    session: Session, movement: StockMovement, back: Mapping[UUID, int], balance: int
) -> None:
    """Return to each batch what an undone movement drew from it. `balance` is the stock now.
    Units sold short in the meantime do not come back: they are taken to be the earliest to
    expire, as a sale would have."""
    held = sum(b.remaining for b in _open_batches(session, movement.store_id, movement.product_id))
    excess = sum(back.values()) - (max(balance, 0) - held)
    if excess > 0:
        returned = [
            OpenBatch(b.id, b.expiry_date, b.received_at, back[b.id])
            for b in session.scalars(select(StockBatch).where(StockBatch.id.in_(back)))
        ]
        sold = dict(draw(returned, excess, first=None))
        back = {batch_id: quantity - sold.get(batch_id, 0) for batch_id, quantity in back.items()}
    _change(session, Cause(movement.occurred_at, movement.id), list(back.items()))


def correct_batch(
    session: Session,
    store_id: UUID,
    product_id: UUID,
    old: Delivered,
    new: Delivered,
    batch_id: UUID | None,
    *,
    delivered_at: datetime,
    balance: int,
    cause: Cause,
) -> UUID | None:
    """Make the batches say what a delivery really brought, and return its batch from now on.
    `batch_id` is the one it has, `balance` the stock after the correction.

    Units that never came leave the delivery's own batch; other batches give, by earliest
    expiry, only what the stock no longer covers. Units that did come are added to it, less
    those already sold short. Another date or lot code closes the batch and opens one with what
    is left. A delivery without a batch that is given a date gets one, holding as much of it as
    the stock with no known batch allows."""
    others = {b.id: b for b in _open_batches(session, store_id, product_id)}
    own = others.pop(batch_id).remaining if batch_id in others else 0
    room = max(balance, 0) - sum(b.remaining for b in others.values())
    left = 0
    if batch_id is not None:
        left = max(min(own + new.quantity - old.quantity, room), 0)
    drawn = draw(list(others.values()), max(-room, 0), first=None)
    changes = [(other, -quantity) for other, quantity in drawn]

    keeps = (old.lot_code, old.expiry_date) == (new.lot_code, new.expiry_date)
    if batch_id is not None and keeps:
        _change(session, cause, [*changes, (batch_id, left - own)])
        return batch_id
    if batch_id is None:
        left = max(min(new.quantity, room), 0)
    else:
        changes.append((batch_id, -own))
    _change(session, cause, changes)
    if new.expiry_date is None or new.quantity == 0:
        return None
    opened = uuid7()
    session.execute(
        insert(StockBatch.__table__).values(
            id=opened,
            store_id=store_id,
            product_id=product_id,
            lot_code=new.lot_code,
            expiry_date=new.expiry_date,
            received_at=delivered_at,
            quantity_received=max(new.quantity, left),
            quantity_remaining=left,
        )
    )
    if left:
        _add_entries(session, cause, [(opened, left)])
    return opened
