"""Batches: what is left of each delivery that has an expiry date.

`open_batch` and `draw_down` are called by `stock.service.record_movement` only, which holds the
lock on the balance row. That lock is what serialises every read and change of a product's
batches in a store, so the batch rows themselves are not locked.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from sqlalchemy import BigInteger, Uuid, column, insert, select, update, values
from sqlalchemy.orm import Session

from supermarket.catalogue.models import Category, Product
from supermarket.core.ids import uuid7
from supermarket.stock.batch_rules import OpenBatch, draw
from supermarket.stock.models import StockBatch, StockBatchEntry, StockMovement


@dataclass(frozen=True)
class NewBatch:
    """The batch a delivery opens. Its id is known beforehand, for the delivery's own line."""

    lot_code: str | None
    expiry_date: date
    id: UUID = field(default_factory=uuid7)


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


def _add_entries(
    session: Session, movement: StockMovement, changes: list[tuple[UUID, int]]
) -> None:
    session.execute(
        insert(StockBatchEntry.__table__).values(
            [
                {
                    "id": uuid7(),
                    "batch_id": batch_id,
                    "movement_id": movement.id,
                    "occurred_at": movement.occurred_at,
                    "quantity_delta": delta,
                }
                for batch_id, delta in changes
            ]
        )
    )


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
    _add_entries(session, movement, changes)


def draw_down(session: Session, movement: StockMovement, first: UUID | None) -> None:
    """Take a movement's outgoing quantity from the product's open batches."""
    open_batches = [
        OpenBatch(*row)
        for row in session.execute(
            select(
                StockBatch.id,
                StockBatch.expiry_date,
                StockBatch.received_at,
                StockBatch.quantity_remaining,
            ).where(
                StockBatch.store_id == movement.store_id,
                StockBatch.product_id == movement.product_id,
                StockBatch.quantity_remaining > 0,
            )
        )
    ]
    drawn = draw(open_batches, -movement.quantity_delta, first=first)
    if not drawn:
        return
    t = StockBatch.__table__.c
    taken = values(column("batch_id", Uuid), column("quantity", BigInteger), name="taken").data(
        drawn
    )
    session.execute(
        update(StockBatch.__table__)
        .where(t.id == taken.c.batch_id)
        .values(quantity_remaining=t.quantity_remaining - taken.c.quantity)
    )
    _add_entries(session, movement, [(batch_id, -quantity) for batch_id, quantity in drawn])
