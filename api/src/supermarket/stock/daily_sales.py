"""What each product sold on each business day, summed up from the movement ledger.

A day is summarised as a whole in one transaction, once it is over for `GRACE` (a sale under way
at the cut-off has its movements by then). `daily_sales_days` says which days are done, so a day
without sales is not looked at again. Days run from cut-off to cut-off in the store's time zone.
The first is that of the store's first sale: before it there was no shop to sell anything.

It only reads the ledger. Of what tills use, it locks nothing but the products' keys, which
nobody changes.
"""

from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import Engine, cast, delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session

from supermarket.checkout.rules import business_day, business_day_end
from supermarket.stock.models import DailySalesDay, ProductDailySales, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store
from supermarket.stores.service import get_store

GRACE = timedelta(hours=1)
MAX_DAYS_BACK = 90


def last_closed_day(store: Store, now: datetime) -> date:
    """The latest business day that can be summarised."""
    zone, cutoff = store.timezone, store.business_day_cutoff
    day = business_day(now, zone, cutoff) - timedelta(days=1)
    if business_day_end(day, zone, cutoff) + GRACE > now:
        day -= timedelta(days=1)
    return day


def _bounds(store: Store, day: date) -> tuple[datetime, datetime]:
    zone, cutoff = store.timezone, store.business_day_cutoff
    return (
        business_day_end(day - timedelta(days=1), zone, cutoff),
        business_day_end(day, zone, cutoff),
    )


def missing_days(session: Session, store: Store, now: datetime) -> list[date]:
    """The closed days still to be summarised, oldest first."""
    last = last_closed_day(store, now)
    earliest = last - timedelta(days=MAX_DAYS_BACK - 1)
    done = DailySalesDay.business_day
    first = session.scalar(select(func.min(done)).where(DailySalesDay.store_id == store.id))
    if first is None:
        sold_at = session.scalar(
            select(func.min(StockMovement.occurred_at)).where(
                StockMovement.store_id == store.id,
                StockMovement.movement_type == MovementType.SOLD.value,
                StockMovement.occurred_at >= _bounds(store, earliest)[0],
            )
        )
        if sold_at is None:
            return []
        first = business_day(sold_at, store.timezone, store.business_day_cutoff)
    start = max(first, earliest)
    present = set(
        session.scalars(select(done).where(DailySalesDay.store_id == store.id, done >= start))
    )
    days = [start + timedelta(days=n) for n in range((last - start).days + 1)]
    return [day for day in days if day not in present]


def summarise_day(session: Session, store: Store, day: date, now: datetime) -> int:
    """Replace the day's rows; returns how many products it has. The day's own row is written
    first: whoever summarises the same day at the same time waits, then does it again."""
    session.execute(
        upsert(DailySalesDay)
        .values(store_id=store.id, business_day=day, summarised_at=now)
        .on_conflict_do_update(
            index_elements=[DailySalesDay.store_id, DailySalesDay.business_day],
            set_={"summarised_at": now},
        )
    )
    row, moved = ProductDailySales, StockMovement
    session.execute(delete(row).where(row.store_id == store.id, row.business_day == day))
    start, end = _bounds(store, day)
    sold, returned = MovementType.SOLD.value, MovementType.CUSTOMER_RETURN.value

    def total(movement_type: str):
        found = func.sum(func.abs(moved.quantity_delta)).filter(
            moved.movement_type == movement_type
        )
        return func.coalesce(found, 0)

    sums = (
        select(
            cast(store.id, row.store_id.type).label("store_id"),
            cast(day, row.business_day.type).label("business_day"),
            moved.product_id,
            total(sold),
            total(returned),
        )
        .where(
            moved.store_id == store.id,
            moved.occurred_at >= start,
            moved.occurred_at < end,
            moved.movement_type.in_([sold, returned]),
        )
        .group_by(moved.product_id)
        .order_by(moved.product_id)  # the products' keys are locked in this order
    )
    return session.execute(
        insert(row).from_select(
            ["store_id", "business_day", "product_id", "quantity_sold", "quantity_returned"], sums
        ),
        execution_options={"preserve_rowcount": True},
    ).rowcount


def fill_missing_days(engine: Engine, now: datetime) -> dict[str, int]:
    """Every store's missing days, each in a transaction of its own: what is done stays done if
    a later day fails."""
    with engine.connect() as conn, Session(bind=conn) as session:
        store_ids: list[UUID] = list(session.scalars(select(Store.id).order_by(Store.id)))
    counts = {"days": 0, "product_days": 0}
    for store_id in store_ids:
        with engine.connect() as conn, Session(bind=conn) as session:
            days = missing_days(session, get_store(session, store_id), now)
        for day in days:
            with engine.connect() as conn, Session(bind=conn) as session:
                rows = summarise_day(session, get_store(session, store_id), day, now)
                session.commit()
            counts["days"] += 1
            counts["product_days"] += rows
    return counts
