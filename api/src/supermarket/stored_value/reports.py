"""The money-owed report: what the store owes its customers on gift cards, store credit notes
and points (a liability, never sales), and what moved on the cards in a period.

Everything is aggregated in SQL (one query per section), whatever the number of cards.

* `outstanding` is as of now: the balances of the cards this store issued, by kind. A
  blocked card counts: blocking stops spending, but the money is still owed. A card past its
  expiry counts until the expiry job writes its balance off (that is the `expired` entry).
  `accounts` is the number of cards holding money.
* `period` sums the ledger entries written from the start of business day `from` to the end
  of business day `to` (both default to today's), by card kind and entry kind, as positive
  amounts except `adjusted_minor`, which is the signed net of the corrections. Over a period
  that covers every entry, issued + loaded + refunded + adjusted - redeemed - expired is
  the outstanding balance.
* `points` are the positive balances of members who are not deleted (points are not per
  store), valued at this store's redemption rate.
"""

from datetime import date, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from supermarket.checkout import rules
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.errors import NotFound, ValidationFailed
from supermarket.customers.models import Customer, LoyaltyAccount
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry
from supermarket.stores.models import Store

ACCOUNT_KINDS = ("gift_card", "store_credit")
# what an entry kind does to the balance: these take money off (reported positive)
TAKEN = ("redeemed", "expired")


class Outstanding(BaseModel):
    gift_card_minor: int
    store_credit_minor: int
    accounts: int


class PeriodKind(BaseModel):
    issued_minor: int = 0
    loaded_minor: int = 0
    redeemed_minor: int = 0
    refunded_minor: int = 0
    expired_minor: int = 0
    adjusted_minor: int = 0


class Period(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: date = Field(alias="from")
    to: date
    gift_card: PeriodKind
    store_credit: PeriodKind


class PointsOwed(BaseModel):
    outstanding_points: int
    outstanding_value_minor: int


class LiabilityReport(BaseModel):
    as_of: datetime
    outstanding: Outstanding
    period: Period
    points: PointsOwed


def liability_report(
    session: Session,
    store_id: UUID,
    now: datetime,
    from_day: date | None = None,
    to_day: date | None = None,
) -> LiabilityReport:
    store = session.get(Store, store_id)
    if store is None:
        raise NotFound("Store not found")
    today = rules.business_day(now, store.timezone, store.business_day_cutoff)
    first, last = from_day or today, to_day or today
    if first > last:
        raise ValidationFailed("The period ends before it starts", code="period_invalid")
    cfg = get_checkout_settings(session, store_id)
    mode = rules.Rounding(cfg.tax_rounding)
    own = StoredValueAccount.issued_store_id == store_id

    owed = {kind: (0, 0) for kind in ACCOUNT_KINDS}
    for kind, total, count in session.execute(
        select(
            StoredValueAccount.kind,
            func.sum(StoredValueAccount.balance_minor),
            func.count(StoredValueAccount.id),
        )
        .where(
            own,
            StoredValueAccount.balance_minor > 0,
            StoredValueAccount.status.in_(("active", "blocked")),
        )
        .group_by(StoredValueAccount.kind)
    ):
        owed[kind] = (int(total), int(count))

    start = rules.business_day_end(
        first - timedelta(days=1), store.timezone, store.business_day_cutoff
    )
    end = rules.business_day_end(last, store.timezone, store.business_day_cutoff)
    amount = StoredValueEntry.amount_minor
    moved: dict[str, dict[str, int]] = {kind: {} for kind in ACCOUNT_KINDS}
    for account_kind, entry_kind, total in session.execute(
        select(
            StoredValueAccount.kind,
            StoredValueEntry.kind,
            func.sum(case((StoredValueEntry.kind.in_(TAKEN), -amount), else_=amount)),
        )
        .join(StoredValueAccount, StoredValueAccount.id == StoredValueEntry.account_id)
        .where(own, StoredValueEntry.created_at >= start, StoredValueEntry.created_at < end)
        .group_by(StoredValueAccount.kind, StoredValueEntry.kind)
    ):
        moved[account_kind][f"{entry_kind}_minor"] = int(total)

    points = int(
        session.scalar(
            select(func.coalesce(func.sum(LoyaltyAccount.balance), 0))
            .join(Customer, Customer.id == LoyaltyAccount.customer_id)
            .where(LoyaltyAccount.balance > 0, Customer.deleted_at.is_(None))
        )
        or 0
    )
    return LiabilityReport(
        as_of=now,
        outstanding=Outstanding(
            gift_card_minor=owed["gift_card"][0],
            store_credit_minor=owed["store_credit"][0],
            accounts=sum(count for _, count in owed.values()),
        ),
        period=Period(
            from_=first,
            to=last,
            gift_card=PeriodKind(**moved["gift_card"]),
            store_credit=PeriodKind(**moved["store_credit"]),
        ),
        points=PointsOwed(
            outstanding_points=points,
            outstanding_value_minor=rules.divide_round(
                points * cfg.redeem_value_minor, cfg.redeem_points, mode
            ),
        ),
    )
