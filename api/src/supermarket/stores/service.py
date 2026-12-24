from datetime import time
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.checkout.settings_models import CheckoutSettings
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound, ValidationFailed
from supermarket.stores.models import Store, StoreCounter


def validate_timezone(timezone: str) -> None:
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValidationFailed(
            f"Unknown timezone: {timezone}", code="invalid_timezone", details={"timezone": timezone}
        ) from exc


def create_store(
    ctx: Ctx,
    *,
    code: str,
    name: str,
    timezone: str,
    currency_code: str,
    currency_exponent: int,
    prices_include_tax: bool,
    default_locale: str = "en",
    business_day_cutoff: time = time(4),
) -> Store:
    validate_timezone(timezone)
    store = Store(
        code=code,
        name=name,
        timezone=timezone,
        business_day_cutoff=business_day_cutoff,
        currency_code=currency_code,
        currency_exponent=currency_exponent,
        prices_include_tax=prices_include_tax,
        default_locale=default_locale,
    )
    ctx.session.add(store)
    ctx.session.flush()
    # loyalty: 1 point per unit spent, 100 points worth 1 unit; gift cards: loads of at least
    # 1 unit, balances of at most 1000 units
    unit = 10**currency_exponent
    ctx.session.add(
        CheckoutSettings(
            store_id=store.id,
            earn_per_minor=unit,
            redeem_value_minor=unit,
            gift_card_min_load_minor=unit,
            gift_card_max_balance_minor=1000 * unit,
        )
    )
    ctx.session.flush()
    audit.record(
        ctx,
        action="store.created",
        entity_type="store",
        entity_id=store.id,
        after={
            "code": code,
            "name": name,
            "timezone": timezone,
            "currency_code": currency_code,
            "currency_exponent": currency_exponent,
            "prices_include_tax": prices_include_tax,
            "default_locale": default_locale,
            "business_day_cutoff": business_day_cutoff,
        },
    )
    return store


def get_store(session: Session, store_id: UUID) -> Store:
    store = session.get(Store, store_id)
    if store is None:
        raise NotFound("Store not found")
    return store


def lock_counter(session: Session, store_id: UUID) -> StoreCounter:
    """The store's document numbers (created if missing), locked to the end of the
    transaction."""
    session.execute(
        pg_insert(StoreCounter)
        .values(store_id=store_id)
        .on_conflict_do_nothing(index_elements=["store_id"])
    )
    return session.execute(
        select(StoreCounter)
        .where(StoreCounter.store_id == store_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
