"""The e-mail outbox: a message is queued in the transaction that causes it and sent later
by the worker, so a slow or broken mail server never touches the till.

Delivery is at least once: a worker stopped between sending and committing sends again.
Addresses are never logged, and are removed from stored errors.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from smtplib import (
    SMTPAuthenticationError,
    SMTPConnectError,
    SMTPException,
    SMTPNotSupportedError,
    SMTPServerDisconnected,
)
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from supermarket.checkout.sale_models import Sale
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.settings import Settings
from supermarket.customers.models import Customer
from supermarket.fiscal import active_module
from supermarket.mail import render
from supermarket.mail.models import EmailOutbox

log = logging.getLogger(__name__)

BACKOFF_MINUTES = (1, 5, 30, 120)
MAX_ATTEMPTS = len(BACKOFF_MINUTES) + 1
ERROR_MAX = 500
RETENTION = timedelta(days=30)
PENDING_RETENTION = timedelta(days=7)

_ADDRESS = re.compile(r"[^\s<>'\"(),;:]+@[^\s<>'\"(),;:]+")
_BLANK = {"to_address": "", "subject": "", "body_text": "", "body_html": "", "last_error": None}


# ---- queueing ---------------------------------------------------------------------------


def recipient(session: Session, customer_id: UUID) -> Customer | None:
    """The live customer, share-locked until commit, so a deletion either waits and then
    purges what is queued here, or is already under way and nothing is queued. Never waits
    (the deleter may be waiting for the points account the sale holds): a row someone is
    changing counts as absent."""
    return session.execute(
        select(Customer)
        .where(Customer.id == customer_id, Customer.deleted_at.is_(None))
        .with_for_update(read=True, skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _is_live(session: Session, customer_id: UUID) -> bool:
    live = select(Customer.id).where(Customer.id == customer_id, Customer.deleted_at.is_(None))
    return session.scalar(live) is not None


def enqueue_receipt(ctx: Ctx, sale: Sale) -> None:
    """Queue the sale's receipt if the store e-mails receipts and the customer wants them.
    Call inside the sale's transaction, after everything the receipt shows is written."""
    session = ctx.session
    if sale.customer_id is None:
        return
    if not get_checkout_settings(session, sale.store_id).receipt_email_enabled:
        return
    customer = recipient(session, sale.customer_id)
    if customer is None:
        if _is_live(session, sale.customer_id):  # not deleted, so someone holds the row
            log.warning("receipt e-mail skipped, customer row locked: sale %s", sale.id)
        return
    if not customer.email or not customer.email_receipts:
        return
    doc = active_module().sale_receipt(session, sale.id, copy=False)
    subject, body_text, body_html = render.receipt_email(doc)
    now = ctx.clock.now()
    session.add(
        EmailOutbox(
            store_id=sale.store_id,
            customer_id=customer.id,
            to_address=customer.email,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            sale_id=sale.id,
            status="pending",
            attempts=0,
            next_attempt_at=now,
            created_at=now,
        )
    )
    session.flush()


# ---- sending ----------------------------------------------------------------------------


def _message(settings: Settings, row: EmailOutbox, now: datetime) -> EmailMessage:
    message = EmailMessage()
    message["From"] = settings.smtp_from
    # An addr_spec, so a stored value can never turn into a list of recipients.
    message["To"] = Address(addr_spec=row.to_address)
    message["Subject"] = row.subject
    message["Date"] = format_datetime(now)
    message.set_content(row.body_text)
    message.add_alternative(row.body_html, subtype="html")
    return message


@dataclass(frozen=True)
class Delivery:
    outcome: str  # sent, retrying, failed, or refused (left as it was)
    server_error: str | None = None  # the server, not this message, failed (scrubbed)


def _is_connection_failure(exc: Exception) -> bool:
    # Every SMTPException is an OSError: a refused message is not a dead connection.
    if isinstance(exc, SMTPConnectError | SMTPServerDisconnected):
        return True
    return isinstance(exc, OSError) and not isinstance(exc, SMTPException)


def _is_refused_service(exc: Exception) -> bool:
    """The server refuses us, whatever the message: a wrong login, no STARTTLS or no usable
    way to log in. Retrying uses up messages for nothing; the settings must be put right."""
    return isinstance(exc, SMTPAuthenticationError | SMTPNotSupportedError)


def retries_waiting(session: Session) -> int:
    """Messages that failed before and will be tried again."""
    stmt = select(func.count()).where(EmailOutbox.status == "pending", EmailOutbox.attempts > 0)
    return session.scalar(stmt) or 0


def deliver_next(
    session: Session,
    settings: Settings,
    now: datetime,
    send: Callable[[Settings, EmailMessage], None],
    scrub: Callable[[str], str],
) -> Delivery | None:
    """Send the next due message, holding only its row lock. Returns what happened, or None
    when nothing is due. The caller commits."""
    row = session.execute(
        select(EmailOutbox)
        .where(EmailOutbox.status == "pending", EmailOutbox.next_attempt_at <= now)
        .order_by(EmailOutbox.next_attempt_at, EmailOutbox.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        send(settings, _message(settings, row, now))
    except Exception as exc:
        # Scrub and drop addresses before cutting: a cut could split a secret in two.
        error = scrub(repr(exc)).replace(row.to_address, "***")
        error = _ADDRESS.sub("***", error)[:ERROR_MAX]
        if _is_refused_service(exc):
            return Delivery("refused", error)
        row.attempts += 1
        row.last_error = error
        server_error = error if _is_connection_failure(exc) else None
        if row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
            row.next_attempt_at = now
            return Delivery("failed", server_error)
        row.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[row.attempts - 1])
        return Delivery("retrying", server_error)
    row.attempts += 1
    row.status = "sent"
    row.sent_at = now
    row.last_error = None
    return Delivery("sent")


# ---- removing personal data -------------------------------------------------------------


def purge_customer(session: Session, customer_id: UUID) -> None:
    """A deleted customer: unsent messages are deleted, sent ones blanked."""
    mine = EmailOutbox.customer_id == customer_id
    session.execute(delete(EmailOutbox).where(mine, EmailOutbox.status != "sent"))
    # A separate statement: it also sees a message the worker marked sent meanwhile.
    session.execute(update(EmailOutbox).where(mine).values(**_BLANK))


def emails_of_customer(session: Session, customer_id: UUID) -> list[dict[str, Any]]:
    """Every message held for the customer, oldest first, for their data export."""
    return [
        {
            "id": m.id,
            "to_address": m.to_address,
            "subject": m.subject,
            "status": m.status,
            "sale_id": m.sale_id,
            "created_at": m.created_at,
            "sent_at": m.sent_at,
            "body_text": m.body_text,
        }
        for m in session.scalars(
            select(EmailOutbox)
            .where(EmailOutbox.customer_id == customer_id)
            .order_by(EmailOutbox.created_at, EmailOutbox.id)
        )
    ]


def apply_retention(session: Session, now: datetime) -> dict[str, int]:
    """Delete sent messages after 30 days; blank failed ones 30 days after giving up. Delete
    messages still waiting after 7 days (mail not set up, or down): a stale receipt must not
    go out when mail works again."""
    cutoff = now - RETENTION
    deleted = session.execute(
        delete(EmailOutbox).where(EmailOutbox.status == "sent", EmailOutbox.sent_at < cutoff)
    ).rowcount
    blanked = session.execute(
        update(EmailOutbox)
        .where(
            EmailOutbox.status == "failed",
            EmailOutbox.next_attempt_at < cutoff,
            EmailOutbox.to_address != "",
        )
        .values(**_BLANK)
    ).rowcount
    stale = session.execute(
        delete(EmailOutbox).where(
            EmailOutbox.status == "pending", EmailOutbox.created_at < now - PENDING_RETENTION
        )
    ).rowcount
    return {"deleted_sent": deleted, "blanked_failed": blanked, "deleted_pending": stale}
