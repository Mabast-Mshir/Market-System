"""Gift cards and store credit notes: registering batches, issuing credit notes, looking up,
blocking and adjusting cards, posting to the ledger, expiry and the ledger check.

Every change of a balance goes through `post`, under the account's row lock, and writes one
insert-only entry carrying the balance after it, so the balance is always the sum of the
entries. Sales and returns lock every account they touch in sorted id order, after the till
counter, the markdown stickers and the points account (Global Constraints, lock order step 7).

A card's code is shown in full only to whoever registered it, and a credit note's only on
the return receipt that issued it (and that receipt's approved reprints); everything else
(audit rows, other receipts, API answers) shows `mask_code(code)`.
"""

import calendar
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection, func, insert, select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.checkout import rules
from supermarket.checkout.free_text import refuse_card_text
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, TooManyRequests, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.core.money import MAX_AMOUNT_MINOR

# the one mask, shared with member cards: callers use `stored_value.service.mask_code`
from supermarket.pricing.codes import code_in_use, mask_code, shop_codes_in_use
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.stored_value.models import (
    GiftCardBatch,
    StoredValueAccount,
    StoredValueEntry,
    find_account,
)

Kind = Literal["issued", "loaded", "redeemed", "refunded", "expired", "adjusted"]
CODE_RE = re.compile(r"[0-9A-Za-z-]{8,24}", re.ASCII)
BATCH_MAX = 5000
NAME_MAX = 100
REASON_MAX = 200
CODE_KEY = "stored_value_accounts_code_key"
ADJUST_KEY = "stored_value_entries_idempotency_key_key"
# Failed lookups a user may make in the window before lookups are refused (enumeration).
LOOKUP_FAILURES_MAX = 10
LOOKUP_WINDOW = timedelta(minutes=10)
LOOKUP_FAILED = "stored_value.lookup_failed"
# A store credit note's code: "SC" and 10 characters of Crockford's base32 (no I, L, O, U),
# 50 random bits, so codes cannot be guessed; never all digits, so never a card number.
CREDIT_PREFIX = "SC"
CREDIT_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CREDIT_LENGTH = 10
CREDIT_ATTEMPTS = 3


@dataclass(frozen=True)
class StoredValueMismatch:
    account_id: UUID
    balance_minor: int
    ledger_sum_minor: int


def add_months(at: datetime, months: int) -> datetime:
    """`at` plus whole calendar months; the 31st becomes the month's last day."""
    total = at.month - 1 + months
    year, month = at.year + total // 12, total % 12 + 1
    day = min(at.day, calendar.monthrange(year, month)[1])
    return at.replace(year=year, month=month, day=day)


def _clean_reason(raw: str | None) -> str:
    reason = (raw or "").strip()
    if not reason or len(reason) > REASON_MAX:
        raise ValidationFailed(
            f"A reason of 1 to {REASON_MAX} characters is required", code="reason_invalid"
        )
    refuse_card_text(reason)
    return reason


# ---- registering a batch ----------------------------------------------------------------


def _clean_codes(codes: list[str]) -> list[str]:
    if not 1 <= len(codes) <= BATCH_MAX:
        raise ValidationFailed(
            f"A batch holds 1 to {BATCH_MAX} codes",
            code="batch_size_invalid",
            details={"max": BATCH_MAX},
        )
    cleaned: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(codes):
        code = raw.strip() if isinstance(raw, str) else ""
        # a code that reads as a payment card number is never stored (§2, as member cards)
        if not CODE_RE.fullmatch(code) or rules.contains_card_number(code):
            raise ValidationFailed(
                "A code is 8 to 24 letters, digits or dashes",
                code="code_invalid",
                details={"index": index},
            )
        code = code.upper()
        if code in seen:
            raise ValidationFailed(
                "The code is twice in the batch",
                code="code_duplicate",
                details={"index": index},
            )
        seen[code] = index
        cleaned.append(code)
    return cleaned


def _refuse_taken(session: Session, codes: list[str]) -> None:
    taken = shop_codes_in_use(session, codes, products=True)
    for index, code in enumerate(codes):
        if code in taken:
            raise Conflict(
                "The code is already in use",
                code="code_in_use",
                details={"index": index, "kind": taken[code]},
            )


def register_batch(ctx: Ctx, name: str, codes: list[str]) -> GiftCardBatch:
    """Register pre-printed cards (gift_cards.manage). They start `inactive`, balance 0: a
    card holds money only once a till sells it. The audit row holds the count, never codes."""
    assert ctx.store_id is not None and ctx.actor.user_id is not None
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > NAME_MAX:
        raise ValidationFailed(
            f"A name of 1 to {NAME_MAX} characters is required", code="name_invalid"
        )
    refuse_card_text(clean_name)
    cleaned = _clean_codes(codes)
    session = ctx.session
    _refuse_taken(session, cleaned)
    now = ctx.clock.now()
    batch = GiftCardBatch(
        name=clean_name, card_count=len(cleaned), created_by=ctx.actor.user_id, created_at=now
    )
    try:
        with session.begin_nested():
            session.add(batch)
            session.flush()
            session.execute(
                insert(StoredValueAccount),
                [
                    {
                        "id": uuid7(),
                        "kind": "gift_card",
                        "code": code,
                        "batch_id": batch.id,
                        "status": "inactive",
                        "balance_minor": 0,
                        "issued_store_id": ctx.store_id,
                        "created_at": now,
                    }
                    for code in cleaned
                ],
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != CODE_KEY:
            raise
        _refuse_taken(session, cleaned)  # another batch registered one meanwhile: say which
        raise
    audit.record(
        ctx,
        action="gift_cards.register",
        entity_type="gift_card_batch",
        entity_id=batch.id,
        after={"batch_id": batch.id, "name": clean_name, "count": len(cleaned)},
    )
    return batch


# ---- issuing store credit ---------------------------------------------------------------


def _credit_code() -> str:
    return CREDIT_PREFIX + "".join(secrets.choice(CREDIT_ALPHABET) for _ in range(CREDIT_LENGTH))


def open_store_credit(
    ctx: Ctx, *, customer_id: UUID | None, expiry_months: int, now: datetime
) -> StoredValueAccount:
    """A new store credit note, active with balance 0, ready for `issue_store_credit`. Its
    code is drawn again if it is any other shop code already (a barcode, a sticker, a member
    card, a card), or if another note took it meanwhile (the unique index; at most
    CREDIT_ATTEMPTS draws, each in its own savepoint). A new row has no lock contention."""
    assert ctx.store_id is not None
    for _ in range(CREDIT_ATTEMPTS):
        code = _credit_code()
        if code_in_use(ctx.session, code) is not None:
            continue
        account = StoredValueAccount(
            kind="store_credit",
            code=code,
            status="active",
            balance_minor=0,
            customer_id=customer_id,
            issued_store_id=ctx.store_id,
            activated_at=now,
            expires_at=add_months(now, expiry_months) if expiry_months else None,
            created_at=now,
        )
        try:
            with ctx.session.begin_nested():
                ctx.session.add(account)
                ctx.session.flush()
        except IntegrityError as exc:
            if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != CODE_KEY:
                raise
            continue
        return account
    raise RuntimeError("could not draw a free store credit code")


def issue_store_credit(
    ctx: Ctx, account: StoredValueAccount, amount_minor: int, *, return_id: UUID, now: datetime
) -> StoredValueEntry:
    """Put a refund on a new note (an `issued` entry carrying the return), audited
    `store_credit.issue` with the code masked."""
    entry = post(ctx.session, account, "issued", amount_minor, now, return_id=return_id)
    audit.record(
        ctx,
        action="store_credit.issue",
        entity_type="stored_value_account",
        entity_id=account.id,
        after={
            "code": mask_code(account.code),
            "amount_minor": amount_minor,
            "return_id": return_id,
            "expires_at": account.expires_at,
        },
    )
    return entry


# ---- reading ----------------------------------------------------------------------------


def get_account(session: Session, account_id: UUID) -> StoredValueAccount:
    account = session.get(StoredValueAccount, account_id)
    if account is None:
        raise NotFound("Card not found", code="stored_value_unknown")
    return account


def lookup_failures(ctx: Ctx) -> int:
    """Failed lookups by this user in the last 10 minutes (from the audit log)."""
    since = ctx.clock.now() - LOOKUP_WINDOW
    return int(
        ctx.session.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.action == LOOKUP_FAILED,
                AuditLog.actor_user_id == ctx.actor.user_id,
                AuditLog.occurred_at > since,
            )
        )
        or 0
    )


def _record_miss(ctx: Ctx) -> None:
    """Record an unknown code in its own short transaction, so it counts even though the
    request then fails (and rolls back). The code itself is never recorded."""
    engine = ctx.session.get_bind().engine
    with Session(engine) as session:
        audit.record(
            Ctx(
                session=session,
                clock=ctx.clock,
                actor=ctx.actor,
                store_id=ctx.store_id,
                till_id=ctx.till_id,
            ),
            action=LOOKUP_FAILED,
            entity_type="user",
            entity_id=ctx.actor.user_id or "",
        )
        session.commit()


def find_or_miss(ctx: Ctx, code: str | None) -> StoredValueAccount | None:
    """The account a typed or scanned code names, for every entry point that takes a card
    code (lookup, card load, gift card tender, refund to a card), with one shared limit
    (R29): after LOOKUP_FAILURES_MAX unknown codes by this user in the window, every one of
    them is refused (429 lookup_throttled) before the code is even looked at, so codes
    cannot be guessed. An unknown code is recorded as a miss and None returned."""
    if lookup_failures(ctx) >= LOOKUP_FAILURES_MAX:
        raise TooManyRequests("Too many unknown codes; wait a few minutes", code="lookup_throttled")
    account = find_account(ctx.session, code) if isinstance(code, str) else None
    if account is None:
        _record_miss(ctx)
    return account


def lookup(ctx: Ctx, code: str) -> StoredValueAccount:
    account = find_or_miss(ctx, code)
    if account is None:
        raise NotFound("No card has this code", code="stored_value_unknown")
    return account


def accounts_of_customer(session: Session, customer_id: UUID) -> list[StoredValueAccount]:
    return list(
        session.scalars(
            select(StoredValueAccount)
            .where(StoredValueAccount.customer_id == customer_id)
            .order_by(StoredValueAccount.created_at, StoredValueAccount.id)
        )
    )


# ---- locking and posting ----------------------------------------------------------------


def lock_accounts(session: Session, ids: set[UUID]) -> dict[UUID, StoredValueAccount]:
    """The accounts, locked in sorted id order until the transaction ends."""
    if not ids:
        return {}
    return {
        a.id: a
        for a in session.scalars(
            select(StoredValueAccount)
            .where(StoredValueAccount.id.in_(sorted(ids)))
            .order_by(StoredValueAccount.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }


def _lock_one(session: Session, account_id: UUID) -> StoredValueAccount:
    account = lock_accounts(session, {account_id}).get(account_id)
    if account is None:
        raise NotFound("Card not found", code="stored_value_unknown")
    return account


def refuse_unusable(account: StoredValueAccount, now: datetime) -> None:
    """409 unless the card can be spent from: active, not blocked, not expired."""
    if account.status == "blocked":
        raise Conflict("The card is blocked", code="stored_value_blocked")
    if account.status != "active":
        raise Conflict("The card has not been activated", code="stored_value_inactive")
    if account.expires_at is not None and account.expires_at <= now:
        raise Conflict("The card has expired", code="stored_value_expired")


def post(
    session: Session,
    account: StoredValueAccount,
    kind: Kind,
    amount_minor: int,
    now: datetime,
    *,
    sale_id: UUID | None = None,
    return_id: UUID | None = None,
    reason: str | None = None,
    created_by: UUID | None = None,
    used: bool = True,
    idempotency_key: UUID | None = None,
) -> StoredValueEntry:
    """Move `amount_minor` (signed) on a locked account and write the entry. `used`: whether
    this counts as the card being used (last_used_at)."""
    balance = account.balance_minor + amount_minor
    if abs(amount_minor) > MAX_AMOUNT_MINOR or not 0 <= balance <= MAX_AMOUNT_MINOR:
        raise ValidationFailed("Invalid card amount", code="amount_invalid")
    entry = StoredValueEntry(
        account_id=account.id,
        kind=kind,
        amount_minor=amount_minor,
        balance_after=balance,
        sale_id=sale_id,
        return_id=return_id,
        reason=reason,
        created_by=created_by,
        created_at=now,
        idempotency_key=idempotency_key,
    )
    session.add(entry)
    account.balance_minor = balance
    if used:
        account.last_used_at = now
    session.flush()
    return entry


# ---- the back office: history, block, unblock, adjust -----------------------------------

ENTRY_PAGE_SIZE = 50


def entries_page(
    ctx: Ctx, account_id: UUID, cursor: str | None
) -> tuple[list[StoredValueEntry], str | None]:
    """A card's ledger entries, newest first, and the cursor of the next page."""
    if ctx.session.get(StoredValueAccount, account_id) is None:
        raise NotFound("Card not found", code="stored_value_unknown")
    stmt = select(StoredValueEntry).where(StoredValueEntry.account_id == account_id)
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(
            tuple_(StoredValueEntry.created_at, StoredValueEntry.id) < tuple_(at, last_id)
        )
    order = (StoredValueEntry.created_at.desc(), StoredValueEntry.id.desc())
    rows = list(ctx.session.scalars(stmt.order_by(*order).limit(ENTRY_PAGE_SIZE + 1)))
    items = rows[:ENTRY_PAGE_SIZE]
    more = len(rows) > ENTRY_PAGE_SIZE
    return items, encode_time_cursor(items[-1].created_at, items[-1].id) if more else None


def _set_blocked(ctx: Ctx, account_id: UUID, reason: str, *, blocked: bool) -> StoredValueAccount:
    clean = _clean_reason(reason)
    account = _lock_one(ctx.session, account_id)
    before = account.status
    if blocked and before == "blocked":
        raise Conflict("The card is already blocked", code="stored_value_blocked")
    if not blocked and before != "blocked":
        raise Conflict("The card is not blocked", code="stored_value_not_blocked")
    if blocked:
        account.status = "blocked"
    else:
        account.status = "active" if account.activated_at is not None else "inactive"
    ctx.session.flush()
    audit.record(
        ctx,
        action="gift_cards.block" if blocked else "gift_cards.unblock",
        entity_type="stored_value_account",
        entity_id=account.id,
        before={"status": before, "code": mask_code(account.code)},
        after={"status": account.status},
        reason=clean,
    )
    return account


def block_card(ctx: Ctx, account_id: UUID, reason: str) -> StoredValueAccount:
    return _set_blocked(ctx, account_id, reason, blocked=True)


def unblock_card(ctx: Ctx, account_id: UUID, reason: str) -> StoredValueAccount:
    return _set_blocked(ctx, account_id, reason, blocked=False)


def _by_key(session: Session, key: UUID) -> StoredValueEntry | None:
    return session.execute(
        select(StoredValueEntry)
        .where(StoredValueEntry.idempotency_key == key)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _replay(
    entry: StoredValueEntry, account_id: UUID, amount_minor: int, reason: str
) -> StoredValueEntry:
    if (
        entry.account_id == account_id
        and entry.amount_minor == amount_minor
        and entry.reason == (reason or "").strip()
    ):
        return entry
    raise Conflict(
        "This idempotency key was used for another adjustment", code="idempotency_conflict"
    )


def adjust_balance(
    ctx: Ctx, account_id: UUID, amount_minor: int, reason: str, idempotency_key: UUID
) -> tuple[StoredValueEntry, bool]:
    """A manual correction (gift_cards.manage), audited `gift_cards.adjust`. Money-moving
    (R27): a retry with the same key returns the stored entry (created False); the same key
    with another card, amount or reason is a 409 idempotency_conflict. Never below zero."""
    early = _by_key(ctx.session, idempotency_key)
    if early is not None:
        return _replay(early, account_id, amount_minor, reason), False
    if isinstance(amount_minor, bool) or amount_minor == 0 or abs(amount_minor) > MAX_AMOUNT_MINOR:
        raise ValidationFailed("Give a non-zero amount", code="amount_invalid")
    clean = _clean_reason(reason)
    now = ctx.clock.now()
    try:
        with ctx.session.begin_nested():
            account = _lock_one(ctx.session, account_id)
            raced = _by_key(ctx.session, idempotency_key)  # committed while we waited
            if raced is not None:
                return _replay(raced, account_id, amount_minor, reason), False
            if account.status == "inactive":
                raise Conflict("The card has not been activated", code="stored_value_inactive")
            before = account.balance_minor
            if before + amount_minor < 0:
                raise Conflict(
                    "The card does not hold that much",
                    code="stored_value_insufficient",
                    details={"balance_minor": before},
                )
            entry = post(
                ctx.session,
                account,
                "adjusted",
                amount_minor,
                now,
                reason=clean,
                created_by=ctx.actor.user_id,
                used=False,
                idempotency_key=idempotency_key,
            )
            audit.record(
                ctx,
                action="gift_cards.adjust",
                entity_type="stored_value_account",
                entity_id=account.id,
                before={"balance_minor": before, "code": mask_code(account.code)},
                after={"balance_minor": account.balance_minor, "amount_minor": amount_minor},
                reason=clean,
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != ADJUST_KEY:
            raise
        found = _by_key(ctx.session, idempotency_key)  # another request committed it first
        if found is None:
            raise
        return _replay(found, account_id, amount_minor, reason), False
    return entry, True


# ---- expiry and the ledger check --------------------------------------------------------

_EXPIRY_CANDIDATES = text(
    """
    SELECT id FROM stored_value_accounts
    WHERE status = 'active' AND balance_minor > 0 AND expires_at <= :now
    ORDER BY id
    """
)


def expire_due(session: Session, now: datetime) -> dict[str, int]:
    """Write off the balance of every active card past its `expires_at`. Accounts are locked
    one by one in id order and checked again under the lock, so a sale racing the job either
    spends first or finds the card expired. Idempotent: an expired card has nothing left."""
    accounts = amount = 0
    for (account_id,) in session.execute(_EXPIRY_CANDIDATES, {"now": now}).all():
        account = _lock_one(session, account_id)
        if (
            account.status != "active"
            or account.balance_minor <= 0
            or account.expires_at is None
            or account.expires_at > now
        ):
            continue
        amount += account.balance_minor
        post(session, account, "expired", -account.balance_minor, now, used=False)
        accounts += 1
    return {"expired_accounts": accounts, "expired_minor": amount}


_LEDGER_SQL = text(
    """
    SELECT coalesce(a.id, e.account_id) AS account_id,
           coalesce(a.balance_minor, 0) AS balance_minor,
           coalesce(e.total, 0) AS ledger_sum_minor
    FROM stored_value_accounts a
    FULL OUTER JOIN (
        SELECT account_id, sum(amount_minor) AS total
        FROM stored_value_entries GROUP BY account_id
    ) e ON e.account_id = a.id
    WHERE coalesce(a.balance_minor, 0) <> coalesce(e.total, 0)
    ORDER BY 1
    """
)


def verify_stored_value_ledger(conn: Connection) -> list[StoredValueMismatch]:
    """Every card whose balance is not the sum of its entries (like the stock check)."""
    return [
        StoredValueMismatch(r.account_id, int(r.balance_minor), int(r.ledger_sum_minor))
        for r in conn.execute(_LEDGER_SQL)
    ]
