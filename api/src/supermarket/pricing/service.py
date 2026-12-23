from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, insert, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.catalogue.models import Product
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.core.money import InvalidAmount, parse_amount
from supermarket.pricing.models import Price
from supermarket.stores.service import get_store

PAST_TOLERANCE = timedelta(seconds=1)
WRITE_CHUNK = 2000


@dataclass(frozen=True)
class PriceWithAuthor:
    price: Price
    created_by_username: str | None


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def price_snapshot(
    *,
    product_id: UUID,
    amount_minor: int,
    effective_from: datetime,
    effective_to: datetime | None,
    cancelled_at: datetime | None,
) -> dict:
    """The audit payload of a price; shared with the bulk import path."""
    return {
        "product_id": product_id,
        "amount_minor": amount_minor,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "cancelled_at": cancelled_at,
    }


def _snapshot(price: Price) -> dict:
    return price_snapshot(
        product_id=price.product_id,
        amount_minor=price.amount_minor,
        effective_from=price.effective_from,
        effective_to=price.effective_to,
        cancelled_at=price.cancelled_at,
    )


def starts_in_past(start: datetime, now: datetime) -> bool:
    return start < now - PAST_TOLERANCE


def ends_too_early(start: datetime, end: datetime | None) -> bool:
    return end is not None and end <= start


def _scheduled_after(snapshot: dict, batch_id: UUID | None) -> dict:
    """The `after` of a price.scheduled audit."""
    return snapshot | ({} if batch_id is None else {"batch_id": batch_id})


def schedule_price(
    ctx: Ctx,
    product_id: UUID,
    *,
    amount: str,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> Price:
    store = get_store(ctx.session, _store_id(ctx))
    if ctx.session.get(Product, product_id) is None:
        raise NotFound("Product not found")
    try:
        amount_minor = parse_amount(amount, store.currency_exponent)
    except InvalidAmount as exc:
        raise ValidationFailed(
            "Amount must be a non-negative number with the currency's decimals",
            code="invalid_amount",
        ) from exc
    now = ctx.clock.now()
    start = now if effective_from is None else effective_from
    if starts_in_past(start, now):
        raise ValidationFailed("Effective date is in the past", code="effective_in_past")
    if ends_too_early(start, effective_to):
        raise ValidationFailed("End must be after the start", code="invalid_period")
    price = Price(
        product_id=product_id,
        store_id=store.id,
        amount_minor=amount_minor,
        effective_from=start,
        effective_to=effective_to,
        created_by=ctx.actor.user_id,
        created_at=now,
    )
    ctx.session.add(price)
    ctx.session.flush()
    audit.record(
        ctx,
        action="price.scheduled",
        entity_type="price",
        entity_id=price.id,
        after=_scheduled_after(_snapshot(price), None),
    )
    return price


@dataclass(frozen=True)
class NewPrice:
    product_id: UUID
    amount_minor: int
    effective_from: datetime
    effective_to: datetime | None


def schedule_prices(ctx: Ctx, rows: Sequence[NewPrice], *, batch_id: UUID, now: datetime) -> None:
    """Bulk `schedule_price` for one batch: the same rows and audits, in chunked inserts.

    The caller has already validated every row against `now`, with the parser and rules
    `schedule_price` uses, and owns the transaction. Rows are written in product order: each
    insert share-locks its product (the foreign key), and the catalogue import locks products
    in id order, so the two never deadlock.
    """
    store_id = _store_id(ctx)
    rows = sorted(rows, key=lambda row: row.product_id)
    for i in range(0, len(rows), WRITE_CHUNK):
        prices: list[dict] = []
        trail: list[dict] = []
        for row in rows[i : i + WRITE_CHUNK]:
            price_id = uuid7()
            prices.append(
                {
                    "id": price_id,
                    "product_id": row.product_id,
                    "store_id": store_id,
                    "amount_minor": row.amount_minor,
                    "effective_from": row.effective_from,
                    "effective_to": row.effective_to,
                    "created_by": ctx.actor.user_id,
                    "created_at": now,
                    "batch_id": batch_id,
                }
            )
            snapshot = price_snapshot(
                product_id=row.product_id,
                amount_minor=row.amount_minor,
                effective_from=row.effective_from,
                effective_to=row.effective_to,
                cancelled_at=None,
            )
            trail.append(
                audit.entry_values(
                    ctx,
                    action="price.scheduled",
                    entity_type="price",
                    entity_id=price_id,
                    after=_scheduled_after(snapshot, batch_id),
                )
            )
        ctx.session.execute(insert(Price.__table__), prices)
        audit.record_many(ctx, trail)


def cancel_price(ctx: Ctx, price_id: UUID) -> Price:
    price = ctx.session.scalar(
        select(Price)
        .where(Price.id == price_id, Price.store_id == _store_id(ctx))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if price is None:
        raise NotFound("Price not found")
    now = ctx.clock.now()
    if price.cancelled_at is not None:
        raise ValidationFailed("Price is already cancelled", code="already_cancelled")
    if price.effective_from <= now:
        raise ValidationFailed(
            "Price is already in effect and cannot be cancelled", code="price_already_effective"
        )
    before = _snapshot(price)
    price.cancelled_at = now
    price.cancelled_by = ctx.actor.user_id
    ctx.session.flush()
    audit.record(
        ctx,
        action="price.cancelled",
        entity_type="price",
        entity_id=price.id,
        before=before,
        after=_snapshot(price),
    )
    return price


def in_force(store_id: UUID, at: datetime) -> tuple[ColumnElement[bool], ...]:
    """What makes a price row one that applies in the store at `at` (the latest of them wins)."""
    return (
        Price.store_id == store_id,
        Price.cancelled_at.is_(None),
        Price.effective_from <= at,
        (Price.effective_to.is_(None)) | (Price.effective_to > at),
    )


def current_prices(
    session: Session, store_id: UUID, product_ids: Sequence[UUID], at: datetime
) -> dict[UUID, Price]:
    """The price in force at `at` for each product, in one query (products without one omitted)."""
    if not product_ids:
        return {}
    stmt = (
        select(Price)
        .where(Price.product_id.in_(list(product_ids)), *in_force(store_id, at))
        .ext(distinct_on(Price.product_id))
        .order_by(
            Price.product_id,
            Price.effective_from.desc(),
            Price.created_at.desc(),
            Price.id.desc(),
        )
    )
    return {p.product_id: p for p in session.scalars(stmt)}


def price_history(session: Session, store_id: UUID, product_id: UUID) -> list[PriceWithAuthor]:
    rows = session.execute(
        select(Price, User.username)
        .outerjoin(User, User.id == Price.created_by)
        .where(Price.store_id == store_id, Price.product_id == product_id)
        .order_by(Price.created_at.desc(), Price.id.desc())
    )
    return [PriceWithAuthor(p, name) for p, name in rows]
