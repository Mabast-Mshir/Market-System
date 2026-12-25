"""Customers (§7.11): enrolment, exact till lookups, the back office, export and deletion.

Personal data stays out of audit rows and logs: audits carry field names, ids and the masked
card code only (`pricing.codes.mask_code`), never a name, phone or e-mail.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.checkout import rules
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.sale_models import Sale
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.customers import loyalty
from supermarket.customers.models import Customer
from supermarket.mail import outbox
from supermarket.pricing.codes import code_forms, code_in_use, mask_code
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.stored_value import service as stored_value

NAME_MAX = 80
PHONE_MAX = 20
PHONE_DIGITS = (7, 15)
EMAIL_MAX = 254
REASON_MAX = 200
LOOKUP_MAX = 5
PAGE_SIZE = 50
CARD_KEY = "customers_card_code_key"

_PHONE = re.compile(r"[0-9 +()\-]+")
_COUNTRY_PREFIX = re.compile(r"[ (]*(\+|00)")
_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
_CARD = re.compile(r"[0-9A-Z]{6,20}")
CONTACT_FIELDS = ("phone", "email", "card_code")


class CustomerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    phone: str | None = None
    email: str | None = None
    card_code: str | None = None
    email_receipts: StrictBool = False
    marketing_consent: StrictBool = False


class CustomerPatch(BaseModel):
    """Only the fields sent are changed; `null` clears a field."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    phone: str | None = None
    email: str | None = None
    card_code: str | None = None
    email_receipts: StrictBool = False
    marketing_consent: StrictBool = False


class CustomerShortOut(BaseModel):
    """What the till sees of a customer: a name and the last 4 phone digits."""

    id: UUID
    name: str | None
    phone_last4: str | None


@dataclass(frozen=True)
class CustomerPage:
    items: list[Customer]
    next_cursor: str | None


@dataclass(frozen=True)
class HistoryItem:
    sale_id: UUID
    receipt_code: str
    occurred_at: datetime
    total_minor: int


@dataclass(frozen=True)
class HistoryPage:
    items: list[HistoryItem]
    next_cursor: str | None


def short_out(customer: Customer) -> CustomerShortOut:
    digits = customer.phone_digits
    return CustomerShortOut(
        id=customer.id, name=customer.name, phone_last4=digits[-4:] if digits else None
    )


# ---- cleaning input ---------------------------------------------------------------------


def _blank(raw: str | None) -> str | None:
    cleaned = (raw or "").strip()
    return cleaned or None


def clean_name(raw: str | None, *, required: bool = False) -> str | None:
    name = _blank(raw)
    if name is None and not required:
        return None
    if name is None or len(name) > NAME_MAX:
        raise ValidationFailed(f"A name is 1 to {NAME_MAX} characters", code="name_invalid")
    refuse_card_text(name)
    return name


def clean_phone(raw: str | None) -> tuple[str | None, str | None]:
    """(the phone as entered, trimmed; its digits), or (None, None) for no phone.

    Typed with a country prefix (+ or 00) it is a phone whatever its digits are: one number in
    ten passes the card check by chance (R62). Without one, 13 digits or more may be a payment
    card, which is never stored as a phone (R23)."""
    phone = _blank(raw)
    if phone is None:
        return None, None
    digits = "".join(ch for ch in phone if "0" <= ch <= "9")
    low, high = PHONE_DIGITS
    if (
        len(phone) > PHONE_MAX
        or not _PHONE.fullmatch(phone)
        or not low <= len(digits) <= high
        or (not _COUNTRY_PREFIX.match(phone) and rules.contains_card_number(digits))
    ):
        raise ValidationFailed(f"A phone number is {low} to {high} digits", code="phone_invalid")
    return phone, digits


def clean_email(raw: str | None) -> str | None:
    email = _blank(raw)
    if email is None:
        return None
    email = email.lower()
    if len(email) > EMAIL_MAX or not _EMAIL.fullmatch(email):
        raise ValidationFailed("Invalid e-mail address", code="email_invalid")
    return email


def clean_card_code(raw: str | None) -> str | None:
    code = _blank(raw)
    if code is None:
        return None
    code = code.upper()
    if not _CARD.fullmatch(code) or rules.contains_card_number(code):  # R22: no card numbers
        raise ValidationFailed(
            "A member card code is 6 to 20 letters or digits", code="card_code_invalid"
        )
    return code


def _reason(raw: str) -> str:
    reason = _blank(raw)
    if reason is None or len(reason) > REASON_MAX:
        raise ValidationFailed(
            f"A reason of 1 to {REASON_MAX} characters is required", code="reason_invalid"
        )
    refuse_card_text(reason)
    return reason


def _need_contact(phone: str | None, email: str | None, card_code: str | None) -> None:
    if phone is None and email is None and card_code is None:
        raise ValidationFailed(
            "A phone number, e-mail or member card is required", code="contact_required"
        )


def _card_free(session: Session, code: str) -> None:
    kind = code_in_use(session, code)
    if kind is not None:
        raise Conflict("The code is already in use", code="code_in_use", details={"kind": kind})


def _flush_card(ctx: Ctx) -> None:
    """Flush in a savepoint: a concurrent registration of the same card is a 409, not a 500."""
    try:
        with ctx.session.begin_nested():
            ctx.session.flush()
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != CARD_KEY:
            raise
        raise Conflict(
            "The code is already in use", code="code_in_use", details={"kind": "member_card"}
        ) from exc


def _masked(code: str | None) -> str | None:
    return mask_code(code) if code else None


# ---- reading ----------------------------------------------------------------------------


def get_customer(session: Session, customer_id: UUID, *, lock: bool = False) -> Customer:
    stmt = select(Customer).where(Customer.id == customer_id)
    if lock:
        # FOR NO KEY UPDATE (R27): a sale inserting a row that references the customer takes
        # FOR KEY SHARE on it (the foreign key) while holding the member's points account, and
        # is not blocked by this lock. Changing card_code (a UNIQUE column, so a key column to
        # Postgres) upgrades the lock to FOR UPDATE, which does block it: delete_customer
        # therefore takes the points account lock before that UPDATE, and update_customer,
        # which can change card_code, takes no account lock at all, so neither forms a cycle.
        stmt = stmt.with_for_update(key_share=True).execution_options(populate_existing=True)
    customer = session.execute(stmt).scalar_one_or_none()
    if customer is None:
        raise NotFound("Customer not found")
    return customer


def _live(session: Session, customer_id: UUID, *, lock: bool = False) -> Customer:
    customer = get_customer(session, customer_id, lock=lock)
    if customer.deleted_at is not None:
        raise Conflict("The customer was deleted", code="customer_deleted")
    return customer


def _card_forms(code: str) -> list[str]:
    return sorted({f.upper() for f in code_forms(code)})


def find_member_card(session: Session, code: str) -> Customer | None:
    """The live customer whose member card this scanned code is, if any."""
    forms = _card_forms(code)
    if not forms:
        return None
    return session.scalar(
        select(Customer).where(Customer.card_code.in_(forms), Customer.deleted_at.is_(None))
    )


def lookup(ctx: Ctx, *, phone: str | None, card_code: str | None) -> list[Customer]:
    """Till lookup: exact phone digits or card code only, at most 5, never a deleted one."""
    conditions = []
    _, digits = clean_phone(phone)
    if digits is not None:
        conditions.append(Customer.phone_digits == digits)
    if _blank(card_code) is not None:
        conditions.append(Customer.card_code.in_(_card_forms(card_code or "")))
    if not conditions:
        raise ValidationFailed("Give a phone number or a card code", code="contact_required")
    return list(
        ctx.session.scalars(
            select(Customer)
            .where(Customer.deleted_at.is_(None), or_(*conditions))
            .order_by(Customer.created_at, Customer.id)
            .limit(LOOKUP_MAX)
        )
    )


def search_customers(
    ctx: Ctx, q: str | None, cursor: str | None, *, limit: int = PAGE_SIZE
) -> CustomerPage:
    """Back office: a name prefix, the phone's digits, the e-mail or the card code. Newest
    first; an empty query lists every customer. Deleted customers are never found."""
    stmt = select(Customer).where(Customer.deleted_at.is_(None))
    text = _blank(q)
    if text is not None:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions = [
            func.lower(Customer.name).like(func.lower(escaped + "%"), escape="\\"),
            Customer.card_code.in_(_card_forms(text)),
        ]
        digits = "".join(ch for ch in text if "0" <= ch <= "9")
        if _PHONE.fullmatch(text) and PHONE_DIGITS[0] <= len(digits) <= PHONE_DIGITS[1]:
            conditions.append(Customer.phone_digits == digits)
        if "@" in text:
            conditions.append(Customer.email == text.lower())
        stmt = stmt.where(or_(*conditions))
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(Customer.created_at, Customer.id) < tuple_(at, last_id))
    rows = list(
        ctx.session.scalars(
            stmt.order_by(Customer.created_at.desc(), Customer.id.desc()).limit(limit + 1)
        )
    )
    items = rows[:limit]
    more = len(rows) > limit
    return CustomerPage(
        items, encode_time_cursor(items[-1].created_at, items[-1].id) if more else None
    )


def customer_history(
    ctx: Ctx, customer_id: UUID, cursor: str | None, *, limit: int = PAGE_SIZE
) -> HistoryPage:
    """The customer's sales, newest first, in every store (customers are not per-store)."""
    get_customer(ctx.session, customer_id)
    stmt = select(Sale.id, Sale.receipt_code, Sale.occurred_at, Sale.total_minor).where(
        Sale.customer_id == customer_id
    )
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(Sale.occurred_at, Sale.id) < tuple_(at, last_id))
    rows = ctx.session.execute(
        stmt.order_by(Sale.occurred_at.desc(), Sale.id.desc()).limit(limit + 1)
    ).all()
    items = [HistoryItem(*row) for row in rows[:limit]]
    more = len(rows) > limit
    return HistoryPage(
        items, encode_time_cursor(items[-1].occurred_at, items[-1].sale_id) if more else None
    )


# ---- writing ----------------------------------------------------------------------------


def create_customer(ctx: Ctx, body: CustomerIn, *, name_required: bool = False) -> Customer:
    assert ctx.store_id is not None
    name = clean_name(body.name, required=name_required)
    phone, digits = clean_phone(body.phone)
    email = clean_email(body.email)
    card = clean_card_code(body.card_code)
    now = ctx.clock.now()
    customer = Customer(
        name=name,
        phone=phone,
        phone_digits=digits,
        email=email,
        card_code=card,
        marketing_consent=body.marketing_consent,
        email_receipts=body.email_receipts,
        created_at=now,
        updated_at=now,
        created_store_id=ctx.store_id,
    )
    _need_contact(phone, email, card)
    if card is not None:
        _card_free(ctx.session, card)
    ctx.session.add(customer)
    _flush_card(ctx)
    audit.record(
        ctx,
        action="customer.create",
        entity_type="customer",
        entity_id=customer.id,
        after={
            "fields": sorted(
                f for f in ("name", "phone", "email", "card_code") if getattr(customer, f)
            ),
            "card_code": _masked(card),
        },
    )
    return customer


def update_customer(ctx: Ctx, customer_id: UUID, patch: CustomerPatch) -> Customer:
    customer = _live(ctx.session, customer_id, lock=True)
    sent = patch.model_fields_set
    wanted: dict[str, Any] = {}
    if "name" in sent:
        wanted["name"] = clean_name(patch.name)
    if "phone" in sent:
        wanted["phone"], wanted["phone_digits"] = clean_phone(patch.phone)
    if "email" in sent:
        wanted["email"] = clean_email(patch.email)
    if "card_code" in sent:
        wanted["card_code"] = clean_card_code(patch.card_code)
    for flag in ("email_receipts", "marketing_consent"):
        if flag in sent:
            wanted[flag] = getattr(patch, flag)
    changed = sorted(
        f for f, v in wanted.items() if f != "phone_digits" and getattr(customer, f) != v
    )
    if not changed:
        return customer
    # Every check before any change: a refused update leaves the row untouched.
    final = {f: wanted.get(f, getattr(customer, f)) for f in CONTACT_FIELDS}
    _need_contact(final["phone"], final["email"], final["card_code"])
    if "card_code" in changed and final["card_code"] is not None:
        _card_free(ctx.session, final["card_code"])
    card_before = customer.card_code
    for field, value in wanted.items():
        setattr(customer, field, value)
    customer.updated_at = ctx.clock.now()
    _flush_card(ctx)
    after: dict[str, Any] = {"fields": changed}
    if "card_code" in changed:
        after["card_code"] = _masked(customer.card_code)
    audit.record(
        ctx,
        action="customer.update",
        entity_type="customer",
        entity_id=customer.id,
        before={"card_code": _masked(card_before)} if "card_code" in changed else None,
        after=after,
    )
    return customer


def export_customer(ctx: Ctx, customer_id: UUID) -> dict[str, Any]:
    """Everything held about the customer (a subject access request): the profile, their
    sales, the points ledger, the stored-value accounts held in their name (masked) and the
    e-mails to them that are still kept."""
    customer = get_customer(ctx.session, customer_id)
    sales = [
        {
            "sale_id": sale_id,
            "store_id": store_id,
            "receipt_code": receipt_code,
            "occurred_at": occurred_at,
            "total_minor": total,
        }
        for sale_id, store_id, receipt_code, occurred_at, total in ctx.session.execute(
            select(Sale.id, Sale.store_id, Sale.receipt_code, Sale.occurred_at, Sale.total_minor)
            .where(Sale.customer_id == customer.id)
            .order_by(Sale.occurred_at, Sale.id)
        )
    ]
    points = loyalty.ledger_of(ctx.session, customer.id)
    cards = [
        {
            "id": a.id,
            "kind": a.kind,
            "code_masked": mask_code(a.code),
            "status": a.status,
            "balance_minor": a.balance_minor,
            "activated_at": a.activated_at,
            "expires_at": a.expires_at,
        }
        for a in stored_value.accounts_of_customer(ctx.session, customer.id)
    ]
    emails = outbox.emails_of_customer(ctx.session, customer.id)
    audit.record(
        ctx,
        action="customer.export",
        entity_type="customer",
        entity_id=customer.id,
        after={
            "sales": len(sales),
            "points_entries": len(points),
            "stored_value_accounts": len(cards),
            "emails": len(emails),
        },
    )
    return {
        "profile": {
            "id": customer.id,
            "name": customer.name,
            "phone": customer.phone,
            "email": customer.email,
            "card_code": customer.card_code,
            "marketing_consent": customer.marketing_consent,
            "email_receipts": customer.email_receipts,
            "created_at": customer.created_at,
            "updated_at": customer.updated_at,
            "deleted_at": customer.deleted_at,
            "created_store_id": customer.created_store_id,
        },
        "sales": sales,
        "sales_summary": {"count": len(sales), "total_minor": sum(s["total_minor"] for s in sales)},
        "points_ledger": points,
        "stored_value_accounts": cards,
        "emails": emails,
    }


def delete_customer(ctx: Ctx, customer_id: UUID, reason: str) -> Customer:
    """Anonymise: every personal field NULL, both consents off. Sales keep `customer_id`.
    A positive points balance expires (one `expired` entry), under the customer lock."""
    clean = _reason(reason)
    customer = _live(ctx.session, customer_id, lock=True)
    card_before = customer.card_code
    now = ctx.clock.now()
    # Before the points account: this may wait for the worker, which holds a message's row
    # while it sends, and sales must not queue behind that on the account.
    outbox.purge_customer(ctx.session, customer.id)
    # The points account first (lock order: customer, then account), before clearing
    # card_code: that UPDATE upgrades our row lock and would block a sale's FK key share.
    expired = loyalty.expire_balance(ctx.session, customer.id, now)
    customer.name = None
    customer.phone = None
    customer.phone_digits = None
    customer.email = None
    customer.card_code = None
    customer.marketing_consent = False
    customer.email_receipts = False
    customer.deleted_at = now
    customer.updated_at = now
    ctx.session.flush()
    audit.record(
        ctx,
        action="customer.delete",
        entity_type="customer",
        entity_id=customer.id,
        before={"card_code": _masked(card_before)},
        after={"deleted_at": now, "points_expired": -expired.points if expired else 0},
        reason=clean,
    )
    return customer
