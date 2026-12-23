"""The loyalty points ledger: balances, entries, adjustments, expiry and the ledger check.

Every change of a balance goes through `post`, under the account's row lock, and writes one
insert-only entry carrying the balance after it, so the balance is always the sum of the
entries. Sales and returns lock the account after the till counter and the markdown
stickers (Global Constraints, lock order step 6); accounts are created lazily by the first
entry (`INSERT ... ON CONFLICT DO NOTHING`, then `SELECT ... FOR UPDATE`).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Connection, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.checkout.free_text import refuse_card_text
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.customers.models import Customer, LoyaltyAccount, LoyaltyEntry
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor

Kind = Literal["earned", "redeemed", "reversed", "refunded", "expired", "adjusted"]
POINTS_MAX = 2**31 - 1  # balances and entries are integer columns
REASON_MAX = 200
PAGE_SIZE = 50


@dataclass(frozen=True)
class PointsPage:
    balance: int
    items: list[LoyaltyEntry]
    next_cursor: str | None


@dataclass(frozen=True)
class PointsMismatch:
    customer_id: UUID
    balance: int
    ledger_sum: int


def get_account(session: Session, customer_id: UUID) -> LoyaltyAccount | None:
    return session.get(LoyaltyAccount, customer_id)


def lock_account(session: Session, customer_id: UUID, now: datetime) -> LoyaltyAccount:
    """The member's account, created (balance 0) if missing, locked until the transaction
    ends. A new account counts its creation as activity."""
    session.execute(
        pg_insert(LoyaltyAccount)
        .values(customer_id=customer_id, balance=0, last_activity_at=now, updated_at=now)
        .on_conflict_do_nothing(index_elements=["customer_id"])
    )
    return session.execute(
        select(LoyaltyAccount)
        .where(LoyaltyAccount.customer_id == customer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def post(
    session: Session,
    account: LoyaltyAccount,
    kind: Kind,
    points: int,
    now: datetime,
    *,
    sale_id: UUID | None = None,
    return_id: UUID | None = None,
    reason: str | None = None,
    created_by: UUID | None = None,
    activity: bool = True,
    idempotency_key: UUID | None = None,
) -> LoyaltyEntry:
    """Move `points` (signed) on a locked account and write the entry. `activity`: whether
    this counts as the member using the account (expiry runs from the last activity)."""
    balance = account.balance + points
    if abs(points) > POINTS_MAX or abs(balance) > POINTS_MAX:
        raise ValidationFailed("Too many points", code="points_invalid")
    entry = LoyaltyEntry(
        customer_id=account.customer_id,
        kind=kind,
        points=points,
        balance_after=balance,
        sale_id=sale_id,
        return_id=return_id,
        reason=reason,
        created_by=created_by,
        created_at=now,
        idempotency_key=idempotency_key,
    )
    session.add(entry)
    account.balance = balance
    account.updated_at = now
    if activity:
        account.last_activity_at = now
    session.flush()
    return entry


def sale_points(session: Session, sale_id: UUID) -> dict[str, int]:
    """Points per kind written for a sale and for its returns (as positive numbers)."""
    rows = session.execute(
        text(
            """
            SELECT e.kind, sum(abs(e.points)) FROM loyalty_entries e
            WHERE e.sale_id = :sale
               OR e.return_id IN (SELECT id FROM returns WHERE sale_id = :sale)
            GROUP BY e.kind
            """
        ),
        {"sale": sale_id},
    ).all()
    return {kind: int(total) for kind, total in rows}


# ---- the back office ------------------------------------------------------------------


def points_page(
    ctx: Ctx, customer_id: UUID, cursor: str | None, *, limit: int = PAGE_SIZE
) -> PointsPage:
    """The balance and the entries, newest first."""
    if ctx.session.get(Customer, customer_id) is None:
        raise NotFound("Customer not found")
    account = get_account(ctx.session, customer_id)
    stmt = select(LoyaltyEntry).where(LoyaltyEntry.customer_id == customer_id)
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(LoyaltyEntry.created_at, LoyaltyEntry.id) < tuple_(at, last_id))
    rows = list(
        ctx.session.scalars(
            stmt.order_by(LoyaltyEntry.created_at.desc(), LoyaltyEntry.id.desc()).limit(limit + 1)
        )
    )
    items = rows[:limit]
    more = len(rows) > limit
    return PointsPage(
        account.balance if account else 0,
        items,
        encode_time_cursor(items[-1].created_at, items[-1].id) if more else None,
    )


def ledger_of(session: Session, customer_id: UUID) -> list[dict[str, Any]]:
    """Every entry, oldest first, for the customer's data export."""
    return [
        {
            "id": e.id,
            "kind": e.kind,
            "points": e.points,
            "balance_after": e.balance_after,
            "sale_id": e.sale_id,
            "return_id": e.return_id,
            "reason": e.reason,
            "created_at": e.created_at,
        }
        for e in session.scalars(
            select(LoyaltyEntry)
            .where(LoyaltyEntry.customer_id == customer_id)
            .order_by(LoyaltyEntry.created_at, LoyaltyEntry.id)
        )
    ]


ADJUST_KEY = "loyalty_entries_idempotency_key_key"


def _by_key(session: Session, key: UUID) -> LoyaltyEntry | None:
    return session.execute(
        select(LoyaltyEntry)
        .where(LoyaltyEntry.idempotency_key == key)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _replay(entry: LoyaltyEntry, customer_id: UUID, points: int, reason: str) -> LoyaltyEntry:
    if (
        entry.customer_id == customer_id
        and entry.points == points
        and entry.reason == (reason or "").strip()
    ):
        return entry
    raise Conflict(
        "This idempotency key was used for another adjustment", code="idempotency_conflict"
    )


def adjust_points(
    ctx: Ctx, customer_id: UUID, points: int, reason: str, idempotency_key: UUID
) -> tuple[LoyaltyEntry, bool]:
    """A manual correction (customers.manage), audited `loyalty.adjust`. Points are money:
    a retry with the same key returns the stored entry (created False). It never takes the
    balance below zero; a positive one may lift a negative balance."""
    early = _by_key(ctx.session, idempotency_key)
    if early is not None:
        return _replay(early, customer_id, points, reason), False
    if isinstance(points, bool) or points == 0 or abs(points) > POINTS_MAX:
        raise ValidationFailed("Give a non-zero number of points", code="points_invalid")
    clean = (reason or "").strip()
    if not clean or len(clean) > REASON_MAX:
        raise ValidationFailed(
            f"A reason of 1 to {REASON_MAX} characters is required", code="reason_invalid"
        )
    refuse_card_text(clean)
    # FOR NO KEY UPDATE, like delete_customer (R27): no deadlock with a sale's FK key share
    # (an adjustment never changes the customer row).
    customer = ctx.session.execute(
        select(Customer)
        .where(Customer.id == customer_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if customer is None:
        raise NotFound("Customer not found")
    raced = _by_key(ctx.session, idempotency_key)  # a retry that committed while we waited
    if raced is not None:
        return _replay(raced, customer_id, points, reason), False
    if customer.deleted_at is not None:
        raise Conflict("The customer was deleted", code="customer_deleted")
    now = ctx.clock.now()
    try:
        with ctx.session.begin_nested():
            account = lock_account(ctx.session, customer_id, now)
            before = account.balance
            if points < 0 and before + points < 0:
                raise Conflict(
                    "The member does not have that many points",
                    code="points_insufficient",
                    details={"balance": before},
                )
            entry = post(
                ctx.session,
                account,
                "adjusted",
                points,
                now,
                reason=clean,
                created_by=ctx.actor.user_id,
                activity=False,
                idempotency_key=idempotency_key,
            )
            audit.record(
                ctx,
                action="loyalty.adjust",
                entity_type="customer",
                entity_id=customer_id,
                before={"balance": before},
                after={"balance": account.balance, "points": points},
                reason=clean,
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != ADJUST_KEY:
            raise
        found = _by_key(ctx.session, idempotency_key)  # another request committed it first
        if found is None:
            raise
        return _replay(found, customer_id, points, reason), False
    return entry, True


def expire_balance(session: Session, customer_id: UUID, now: datetime) -> LoyaltyEntry | None:
    """Expire whatever positive balance the member has (deletion). The caller holds the
    customer row lock. The account is always locked (and so created if missing): the
    member's first sale may be in flight with an account and points not visible yet."""
    account = lock_account(session, customer_id, now)
    if account.balance <= 0:
        return None
    return post(session, account, "expired", -account.balance, now, activity=False)


# ---- the expiry job and the ledger check ----------------------------------------------

_EXPIRY_CANDIDATES = text(
    """
    SELECT la.customer_id,
           CAST(:now AS timestamptz) - make_interval(months => cs.points_expiry_months) AS cutoff
    FROM loyalty_accounts la
    JOIN customers c ON c.id = la.customer_id
    JOIN checkout_settings cs ON cs.store_id = c.created_store_id
    WHERE la.balance > 0
      AND cs.points_expiry_months > 0
      AND la.last_activity_at
          < CAST(:now AS timestamptz) - make_interval(months => cs.points_expiry_months)
    ORDER BY la.customer_id
    """
)


def expire_inactive(session: Session, now: datetime) -> dict[str, int]:
    """Expire the balance of every account with points whose last activity is older than
    its store's `points_expiry_months` (the store the customer enrolled in; 0 = never).
    Accounts are locked one by one in id order and checked again under the lock, so a sale
    racing the job either lands first (and keeps the points alive) or after (and earns on
    an expired balance). Idempotent: an expired account has nothing left to expire."""
    accounts = points = 0
    for customer_id, cutoff in session.execute(_EXPIRY_CANDIDATES, {"now": now}).all():
        account = lock_account(session, customer_id, now)
        if account.balance <= 0 or account.last_activity_at >= cutoff:
            continue
        points += account.balance
        post(session, account, "expired", -account.balance, now, activity=False)
        accounts += 1
    return {"expired_accounts": accounts, "expired_points": points}


_LEDGER_SQL = text(
    """
    SELECT coalesce(a.customer_id, e.customer_id) AS customer_id,
           coalesce(a.balance, 0) AS balance,
           coalesce(e.total, 0) AS ledger_sum
    FROM loyalty_accounts a
    FULL OUTER JOIN (
        SELECT customer_id, sum(points) AS total FROM loyalty_entries GROUP BY customer_id
    ) e ON e.customer_id = a.customer_id
    WHERE coalesce(a.balance, 0) <> coalesce(e.total, 0)
    ORDER BY 1
    """
)


def verify_points_ledger(conn: Connection) -> list[PointsMismatch]:
    """Every account whose balance is not the sum of its entries (like the stock check)."""
    return [
        PointsMismatch(r.customer_id, int(r.balance), int(r.ledger_sum))
        for r in conn.execute(_LEDGER_SQL)
    ]
