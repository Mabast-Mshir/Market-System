"""What each product sold on each business day, summed up from the movement ledger.

A day is summarised as a whole in one transaction, once it is over for `GRACE` (a sale under way
at the cut-off has its movements by then). `daily_sales_days` says which days are done, so a day
without sales is not looked at again. Days run from cut-off to cut-off in the store's time zone.
The first is that of the store's first sale: before it there was no shop to sell anything.

It only reads the ledger. Of what tills use, it locks nothing but the products' keys, which
nobody changes.
"""

from dataclasses import dataclass, field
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
        if sold_at < _bounds(store, first)[0]:  # a cut-off in the hour that the clock skips
            first -= timedelta(days=1)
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


@dataclass
class Filled:
    days: int = 0
    product_days: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)  # store, day, error


def fill_missing_days(engine: Engine, now: datetime) -> Filled:
    """Every store's missing days, each in a transaction of its own: what is done stays done. A
    store stops at a day that fails, so that its days stay without gaps; the others go on."""
    filled = Filled()
    for store_id, code in store_codes(engine):
        with engine.connect() as conn, Session(bind=conn) as session:
            fill_store(session, store_id, code, now, filled)
    return filled


def fill_store(session: Session, store_id: UUID, code: str, now: datetime, filled: Filled) -> None:
    """One store's missing days; it commits each. Whoever fills the same days at once waits for
    one day at a time, and in one order, so they cannot block one another."""
    failure = {"store": code}
    try:
        for day in missing_days(session, get_store(session, store_id), now):
            failure["day"] = day.isoformat()
            rows = summarise_day(session, get_store(session, store_id), day, now)
            session.commit()
            filled.days += 1
            filled.product_days += rows
    except Exception as exc:
        session.rollback()
        filled.failures.append(failure | {"error": repr(exc)})


def store_codes(engine: Engine) -> list[tuple[UUID, str]]:
    with engine.connect() as conn, Session(bind=conn) as session:
        rows = session.execute(select(Store.id, Store.code).order_by(Store.id))
        return [(store_id, code) for store_id, code in rows]
