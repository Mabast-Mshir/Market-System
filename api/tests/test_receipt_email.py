"""Emailed receipts: the outbox, the worker jobs and the SMTP sender."""

import json
import logging
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from uuid import UUID, uuid4

import pytest
from factories import make_store, purge_store
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_basket_customer import attach, enrol
from test_loyalty import TENDERS
from test_ops_jobs import RolledBackEngine
from test_sales import add, cash, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.core.settings import Settings
from supermarket.customers import service as customers
from supermarket.fiscal.document import ReceiptDoc
from supermarket.mail import outbox, render, sender
from supermarket.mail.models import EmailOutbox
from supermarket.ops import jobs
from supermarket.ops.jobs import JOB_SCHEDULE, JobFailed, run_job_detail

PASSWORD = "s3cret-smtp-pw"
EMAIL = "amal@example.com"


def mail_settings(settings, **over):
    values = {
        "smtp_host": "smtp.example.com",
        "smtp_from": "shop@example.com",
        "smtp_user": "shop",
        "smtp_password": SecretStr(PASSWORD),
    } | over
    return settings.model_copy(update=values)


class FakeSend:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.messages: list[EmailMessage] = []

    def __call__(self, settings, message: EmailMessage) -> None:
        if self.error is not None:
            raise self.error
        self.messages.append(message)


def shop(db, clock, client, *, enabled=True, **product_names):
    store, till, _ = setup(db, clock, client, receipt_email_enabled=enabled, tenders=TENDERS)
    return store, product(db, clock, store, "MILK", "2.50")


def member(client, *, phone="07700900123", email=EMAIL, receipts=True):
    body = {"phone": phone, "email_receipts": receipts}
    if email:
        body["email"] = email
    return enrol(client, **body)


def sell_to(client, p, customer, **kw):
    if customer is not None:
        attach(client, customer["id"])
    b = add(client, p, 2)
    r = complete(client, b, [cash(1000)], **kw)
    assert r.status_code == 201, r.text
    return b, r.json()


def rows(db):
    db.expire_all()
    return db.scalars(select(EmailOutbox).order_by(EmailOutbox.created_at, EmailOutbox.id)).all()


def queue(db, clock, store, *, customer_id=None, status="pending", **over):
    now = clock.now()
    row = EmailOutbox(
        store_id=store.id,
        customer_id=customer_id,
        to_address=over.pop("to_address", EMAIL),
        subject="Receipt",
        body_text="text",
        body_html="<p>html</p>",
        status=status,
        attempts=over.pop("attempts", 0),
        next_attempt_at=over.pop("next_attempt_at", now),
        created_at=over.pop("created_at", now),
        sent_at=now if status == "sent" else None,
    )
    for key, value in over.items():
        setattr(row, key, value)
    db.add(row)
    db.flush()
    return row


def run_send(db, settings, clock, send):
    return jobs.job_send_receipt_emails(
        RolledBackEngine(db.connection()), mail_settings(settings), clock, send=send
    )


# ---- enqueueing -------------------------------------------------------------------------


def test_enqueued_only_with_consent_and_setting(client, db, clock):
    store, p = shop(db, clock, client)
    sell_to(client, p, None)  # no customer
    sell_to(client, p, member(client, phone="07700900001", email=None))
    sell_to(client, p, member(client, phone="07700900002", receipts=False))
    assert rows(db) == []

    c = member(client, phone="07700900003")
    key = uuid4()
    basket, sale = sell_to(client, p, c, key=key)
    (row,) = rows(db)
    assert (row.store_id, row.customer_id, str(row.sale_id)) == (
        store.id,
        UUID(c["id"]),
        sale["id"],
    )
    assert (row.to_address, row.status, row.attempts) == (EMAIL, "pending", 0)
    assert row.next_attempt_at == row.created_at == clock.now()
    assert row.subject == f"Receipt {sale['receipt_code']} — Main Store"
    assert sale["receipt_code"] in row.body_text and "5.00 USD" in row.body_text
    assert "Product MILK" in row.body_html

    # a replay of the same completion returns the stored sale and queues nothing more
    r = complete(client, basket, [cash(1000)], key=key, expected=500)
    assert r.status_code == 200, r.text
    assert len(rows(db)) == 1


def test_not_enqueued_when_the_setting_is_off(client, db, clock):
    _, p = shop(db, clock, client, enabled=False)
    sell_to(client, p, member(client))
    assert rows(db) == []


def test_refused_or_rolled_back_sale_enqueues_nothing(client, db, clock, monkeypatch):
    _, p = shop(db, clock, client)
    attach(client, member(client)["id"])
    b = add(client, p, 2)
    err(complete(client, b, [cash(1000)], expected=1), 409, "total_changed")
    assert rows(db) == []

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("supermarket.checkout.sale_service.audit.record", boom)
    with pytest.raises(RuntimeError, match="boom"):
        complete(client, b, [cash(1000)])
    assert rows(db) == []


def test_deleted_customer_on_the_basket_gets_no_email(client, db, clock, client_as):
    _, p = shop(db, clock, client)
    c = member(client)
    attach(client, c["id"])
    add(client, p, 2)
    manager = client_as("manager")
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked"})
    assert r.status_code == 200, r.text
    b = client.get("/api/baskets/current").json()
    assert complete(client, b, [cash(1000)]).status_code == 201
    assert rows(db) == []


# ---- rendering --------------------------------------------------------------------------


def receipt_doc(**over) -> ReceiptDoc:
    data = {
        "kind": "sale",
        "header": {"legal_name": "Shop <b>&\r\nSons", "footer": "<img src=x>"},
        "receipt_code": "T1-000001",
        "till_code": "T1",
        "cashier": "Amal",
        "local_time": "2026-12-18T13:00:00+03:00",
        "lines": [
            {
                "name": {"en": "<script>alert(1)</script>"},
                "sku": "X",
                "quantity": 1250,
                "unit_type": "weight",
                "unit_price_minor": 400,
                "amount_minor": 450,
                "discount_minor": 50,
                "tax_rate_bp": 1500,
                "promotions": [{"name": "Deal", "discount_minor": 50}],
            }
        ],
        "amount_minor": 391,
        "tax_minor": 59,
        "total_minor": 450,
        "bands": [{"rate_bp": 1500, "amount_minor": 391, "tax_minor": 59}],
        "payments": [
            {
                "method": "gift_card",
                "label": "Gift card",
                "amount_minor": 450,
                "reference": "•••• 9012",
                "balance_after": 50,
            }
        ],
        "cash_tendered_minor": 0,
        "change_minor": 0,
        "cash_rounding_minor": 0,
        "currency_code": "USD",
        "currency_exponent": 2,
        "locale": "en",
        "is_copy": False,
        "is_manual": False,
        "barcode": "T1-000001",
        "savings_minor": 50,
        "loyalty": {"points_earned": 4, "points_redeemed": 0, "balance": 9},
        "card_loads": [{"code_masked": "•••• 1111", "amount_minor": 1000, "balance_after": 1000}],
    }
    return ReceiptDoc(**(data | over))


def test_html_is_escaped():
    subject, body, html = render.receipt_email(receipt_doc())
    assert "<script" not in html and "&lt;script&gt;" in html
    assert "<b>" not in html and "<img" not in html
    assert "src=" not in html.replace("&lt;img src=x&gt;", "")
    assert "\n" not in subject and "\r" not in subject
    assert "<script>alert(1)</script>" in body  # plain text is not markup
    for part in ("1.250 kg x 4.00", "Deal: -0.50", "•••• 9012", "•••• 1111", "4.50 USD"):
        assert part in body, part
    assert "Points earned: 4" in body and "Points balance: 9" in body


def test_zero_and_three_decimal_currencies():
    assert (
        "450 IQD" in render.receipt_email(receipt_doc(currency_code="IQD", currency_exponent=0))[1]
    )
    assert (
        "0.450 KWD"
        in render.receipt_email(receipt_doc(currency_code="KWD", currency_exponent=3))[1]
    )


# ---- the send job -----------------------------------------------------------------------


def test_job_sends_with_fake_smtp_and_marks_sent(db, clock, settings):
    store = make_store(db, clock)
    row = queue(db, clock, store)
    later = queue(db, clock, store, next_attempt_at=clock.now() + timedelta(minutes=1))
    send = FakeSend()
    detail = run_send(db, settings, clock, send)
    assert detail == {"attempted": 1, "sent": 1, "retrying": 0, "failed": 0}
    (message,) = send.messages
    assert message["To"] == EMAIL and message["From"] == "shop@example.com"
    assert message["Subject"] == "Receipt"
    assert message.get_body(("plain",)).get_content() == "text\n"
    assert message.get_body(("html",)).get_content() == "<p>html</p>\n"
    db.expire_all()
    assert (row.status, row.attempts, row.sent_at) == ("sent", 1, clock.now())
    assert later.status == "pending"
    assert run_send(db, settings, clock, send)["attempted"] == 0  # sent once only


def test_job_sends_at_most_50_a_run(db, clock, settings):
    store = make_store(db, clock)
    for _ in range(51):
        queue(db, clock, store)
    send = FakeSend()
    assert run_send(db, settings, clock, send)["sent"] == 50
    assert run_send(db, settings, clock, send)["sent"] == 1


def test_job_without_smtp_host_sends_nothing(db, clock, settings):
    row = queue(db, clock, make_store(db, clock))
    send = FakeSend()
    detail = jobs.job_send_receipt_emails(
        RolledBackEngine(db.connection()), settings, clock, send=send
    )
    assert detail == {"skipped": "smtp_not_configured"}
    db.expire_all()
    assert (send.messages, row.status, row.attempts) == ([], "pending", 0)


def test_job_without_a_from_address_fails_without_using_attempts(db, clock, settings):
    row = queue(db, clock, make_store(db, clock))
    with pytest.raises(RuntimeError, match="SM_SMTP_FROM"):
        jobs.job_send_receipt_emails(
            RolledBackEngine(db.connection()),
            mail_settings(settings, smtp_from=None, smtp_user="shop@example.com"),
            clock,
            send=FakeSend(),
        )
    db.expire_all()
    assert (row.attempts, row.status) == (0, "pending")


def test_job_with_a_login_but_no_starttls_fails_without_using_attempts(
    db, clock, settings, monkeypatch
):
    row = queue(db, clock, make_store(db, clock))
    FakeSMTP.calls = []
    monkeypatch.setattr(sender.smtplib, "SMTP", FakeSMTP)
    configured = mail_settings(settings, smtp_starttls=False)
    with pytest.raises(RuntimeError, match="^smtp_login_requires_tls$"):
        jobs.job_send_receipt_emails(RolledBackEngine(db.connection()), configured, clock)
    db.expire_all()
    assert (row.attempts, row.status, row.last_error) == (0, "pending", None)
    assert FakeSMTP.calls == []


@pytest.mark.parametrize(
    "error",
    [
        ConnectionRefusedError("refused"),
        TimeoutError("timed out"),
        smtplib.SMTPConnectError(421, "busy"),
        smtplib.SMTPServerDisconnected("gone"),
    ],
)
def test_a_connection_failure_stops_the_batch(db, clock, settings, error):
    store = make_store(db, clock)
    queued = [queue(db, clock, store) for _ in range(3)]
    # the run fails, so the ops banner shows it
    with pytest.raises(JobFailed, match="mail server") as raised:
        run_send(db, settings, clock, FakeSend(error))
    assert raised.value.detail == {"attempted": 1, "sent": 0, "retrying": 1, "failed": 0}
    assert type(error).__name__ in str(raised.value)
    db.expire_all()
    assert sorted(row.attempts for row in queued) == [0, 0, 1]


@pytest.mark.parametrize(
    "error",
    [
        smtplib.SMTPAuthenticationError(535, b"bad credentials"),
        smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server."),
    ],
)
def test_a_refused_login_stops_the_batch_and_uses_no_attempt(db, clock, settings, error):
    """The server refuses us, not the message: nothing is given up because of a wrong password."""
    store = make_store(db, clock)
    queued = [queue(db, clock, store) for _ in range(3)]
    for _ in range(outbox.MAX_ATTEMPTS + 1):
        with pytest.raises(JobFailed, match=type(error).__name__) as raised:
            run_send(db, settings, clock, FakeSend(error))
        assert raised.value.detail == {"attempted": 0, "sent": 0, "retrying": 0, "failed": 0}
        clock.advance(timedelta(minutes=1))
    db.expire_all()
    assert {(row.status, row.attempts, row.last_error) for row in queued} == {("pending", 0, None)}
    assert run_send(db, settings, clock, FakeSend())["sent"] == 3  # sent once it is put right


def test_a_message_the_server_cannot_carry_does_not_stop_the_batch(
    db, clock, settings, monkeypatch
):
    """smtplib raises the same SMTPNotSupportedError for one address that needs SMTPUTF8."""

    class NoUtf8(FakeSMTP):
        def send_message(self, message):
            if "odd" in message["To"]:
                raise smtplib.SMTPNotSupportedError("needs internationalized email support")
            super().send_message(message)

    NoUtf8.calls = []
    monkeypatch.setattr(sender.smtplib, "SMTP", NoUtf8)
    store = make_store(db, clock)
    odd = queue(db, clock, store, to_address="odd@example.com")
    fine = queue(db, clock, store)
    detail = run_send(db, settings, clock, sender.send)
    assert (detail["retrying"], detail["sent"]) == (1, 1)
    db.expire_all()
    assert (odd.status, odd.attempts, fine.status) == ("pending", 1, "sent")


def test_a_failed_run_stays_the_latest_until_the_retry(
    app_engine, owner_engine, db, clock, settings
):
    """The job runs every minute: with the retry minutes away, a run with nothing due must
    not clear the warning."""
    row = queue(db, clock, make_store(db, clock))

    def run(send):
        spec = JOB_SCHEDULE["send_receipt_emails"]
        return run_job_detail(
            app_engine,
            clock,
            "test_mail_down",
            lambda: run_send(db, settings, clock, send),
            idle=spec.idle,
            heartbeat=spec.heartbeat,
        )[0]

    def recorded():
        with app_engine.connect() as conn:
            stmt = "select ok from ops_job_runs where job = 'test_mail_down' order by started_at"
            return list(conn.scalars(text(stmt)))

    down = FakeSend(ConnectionRefusedError("refused"))
    try:
        assert run(down) is False
        clock.advance(timedelta(minutes=1))
        assert run(down) is False  # the first retry; the next one is 5 minutes later
        clock.advance(timedelta(minutes=1))
        run(down)
        assert recorded() == [False, False]
        clock.advance(timedelta(minutes=4))
        assert run(FakeSend()) is True
        assert recorded() == [False, False, True]
        db.expire_all()
        assert row.status == "sent"
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text("delete from ops_job_runs where job = 'test_mail_down'"))


def test_a_refused_message_does_not_stop_the_batch(db, clock, settings):
    store = make_store(db, clock)
    for _ in range(3):
        queue(db, clock, store)
    error = smtplib.SMTPRecipientsRefused({EMAIL: (550, b"no such user")})
    assert run_send(db, settings, clock, FakeSend(error))["retrying"] == 3


def test_backoff_then_failed(db, clock, settings):
    row = queue(db, clock, make_store(db, clock))
    send = FakeSend(smtplib.SMTPServerDisconnected("gone"))

    def failed_run():
        with pytest.raises(JobFailed) as raised:
            run_send(db, settings, clock, send)
        return raised.value.detail

    for attempt, minutes in enumerate((1, 5, 30, 120), start=1):
        assert failed_run()["retrying"] == 1
        db.expire_all()
        assert (row.status, row.attempts) == ("pending", attempt)
        assert row.next_attempt_at == clock.now() + timedelta(minutes=minutes)
        assert "gone" in row.last_error
        clock.advance(timedelta(minutes=minutes) - timedelta(seconds=1))
        assert run_send(db, settings, clock, send)["attempted"] == 0  # not due yet
        clock.advance(timedelta(seconds=1))
    assert failed_run()["failed"] == 1
    db.expire_all()
    assert (row.status, row.attempts, row.sent_at) == ("failed", 5, None)
    clock.advance(timedelta(days=1))
    assert run_send(db, settings, clock, send)["attempted"] == 0


def test_password_scrubbed_from_errors(db, clock, settings, caplog):
    row = queue(db, clock, make_store(db, clock))
    encoded = sender.auth_forms("shop", PASSWORD)
    said = f"bad {PASSWORD} {' '.join(encoded)} for {EMAIL} " + "x" * 2000
    with caplog.at_level(logging.DEBUG):
        run_send(db, settings, clock, FakeSend(smtplib.SMTPDataError(554, said)))
        clock.advance(timedelta(minutes=1))
        with pytest.raises(JobFailed) as raised:
            run_send(db, settings, clock, FakeSend(smtplib.SMTPAuthenticationError(535, said)))
    db.expire_all()
    assert len(row.last_error) == 500 and "554" in row.last_error
    assert "535" in str(raised.value)
    for secret in (PASSWORD, *encoded, EMAIL):
        assert secret not in row.last_error
        assert secret not in str(raised.value)
        assert secret not in caplog.text
    assert PASSWORD not in repr(mail_settings(settings))


def test_password_is_a_job_scrubber_secret(app_engine, clock, settings, owner_engine):
    configured = mail_settings(settings)
    assert PASSWORD in jobs.mail_secrets(configured)
    assert jobs.mail_secrets(settings) == ()

    def boom():
        raise RuntimeError(f"login {PASSWORD} refused")

    try:
        ok, detail = run_job_detail(
            app_engine, clock, "test_mail", boom, secrets=jobs.mail_secrets(configured)
        )
        assert not ok and PASSWORD not in json.dumps(detail)
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text("delete from ops_job_runs where job = 'test_mail'"))


def test_each_message_is_its_own_transaction_and_locked_rows_are_skipped(
    app_engine, owner_engine, clock, settings
):
    store_id = None
    try:
        with Session(app_engine, expire_on_commit=False) as session, session.begin():
            store = make_store(session, clock, code="MAILJ")
            store_id = store.id
            held = queue(session, clock, store, to_address="held@example.com")
            first = queue(session, clock, store, to_address="first@example.com")
            second = queue(session, clock, store, to_address="second@example.com")
        seen = []

        def send(cfg, message):
            seen.append(message["To"])
            if message["To"] == "second@example.com":
                with app_engine.connect() as other:  # the first message is already committed
                    assert (
                        other.scalar(select(EmailOutbox.status).where(EmailOutbox.id == first.id))
                        == "sent"
                    )

        with app_engine.connect() as holder, holder.begin():
            holder.execute(
                select(EmailOutbox.id).where(EmailOutbox.id == held.id).with_for_update()
            )
            detail = jobs.job_send_receipt_emails(app_engine, mail_settings(settings), clock, send)
        assert seen == ["first@example.com", "second@example.com"]
        assert detail["sent"] == 2
        with app_engine.connect() as conn:
            status = select(EmailOutbox.status).where(EmailOutbox.id == second.id)
            assert conn.scalar(status) == "sent"
    finally:
        purge_store(owner_engine, store_id)


def test_a_locked_customer_row_skips_the_receipt_and_says_so(
    client, db, clock, monkeypatch, caplog
):
    _, p = shop(db, clock, client)
    c = member(client)
    monkeypatch.setattr(outbox, "recipient", lambda session, customer_id: None)  # locked
    with caplog.at_level(logging.WARNING, logger="supermarket.mail.outbox"):
        _, sale = sell_to(client, p, c)
    assert rows(db) == []
    (record,) = [r for r in caplog.records if r.name == "supermarket.mail.outbox"]
    assert record.getMessage() == f"receipt e-mail skipped, customer row locked: sale {sale['id']}"
    assert EMAIL not in caplog.text


def test_a_customer_being_deleted_gets_nothing_queued(app_engine, owner_engine, clock):
    """The delete holds the customer row: the sale must neither wait (deadlock with the
    points account) nor queue a message the purge would not see."""
    from factories import system_ctx

    store_id = None
    try:
        with Session(app_engine, expire_on_commit=False) as session, session.begin():
            store = make_store(session, clock, code="MAILD")
            store_id = store.id
            c = customers.create_customer(
                system_ctx(session, clock, store.id),
                customers.CustomerIn(email=EMAIL, email_receipts=True),
            )
        with Session(app_engine) as deleter, deleter.begin():
            customers.get_customer(deleter, c.id, lock=True)
            with Session(app_engine) as sale, sale.begin():
                sale.execute(text("set local lock_timeout = '2s'"))
                assert outbox.recipient(sale, c.id) is None
        with Session(app_engine) as sale, sale.begin():
            assert outbox.recipient(sale, c.id).email == EMAIL
    finally:
        purge_store(owner_engine, store_id)


# ---- deletion and retention -------------------------------------------------------------


def test_delete_purges_pending_emails(client, db, clock, client_as):
    store, p = shop(db, clock, client)
    c = member(client)
    other = member(client, phone="07700900456", email="other@example.com")
    sell_to(client, p, c)
    sell_to(client, p, other)
    cid = UUID(c["id"])
    failed = queue(db, clock, store, customer_id=cid, status="failed")
    sent = queue(db, clock, store, customer_id=cid, status="sent", last_error="old")
    failed_id, sent_id = failed.id, sent.id
    manager = client_as("manager")
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked"})
    assert r.status_code == 200, r.text
    left = {row.id: row for row in rows(db)}
    assert failed_id not in left
    blanked = left.pop(sent_id)
    assert (
        blanked.to_address,
        blanked.subject,
        blanked.body_text,
        blanked.body_html,
        blanked.last_error,
        blanked.status,
    ) == ("", "", "", "", None, "sent")
    (kept,) = left.values()  # the other customer's pending message
    assert (str(kept.customer_id), kept.to_address) == (other["id"], "other@example.com")


def test_export_includes_the_emails_held(client, db, clock, client_as):
    store, p = shop(db, clock, client)
    c = member(client)
    _, sale = sell_to(client, p, c)
    clock.advance(timedelta(minutes=1))
    queue(db, clock, store, customer_id=UUID(c["id"]), status="sent")
    queue(db, clock, store)  # nobody's
    r = client_as("manager").post(f"/api/customers/{c['id']}/export")
    assert r.status_code == 200, r.text
    waiting, sent = r.json()["emails"]
    assert sale["receipt_code"] in waiting["body_text"]
    assert waiting["sale_id"] == sale["id"] and sale["receipt_code"] in waiting["subject"]
    assert (waiting["to_address"], waiting["status"], waiting["sent_at"]) == (
        EMAIL,
        "pending",
        None,
    )
    assert {k: v for k, v in sent.items() if k not in ("id", "created_at", "sent_at")} == {
        "to_address": EMAIL,
        "subject": "Receipt",
        "status": "sent",
        "body_text": "text",
        "sale_id": None,
    }
    assert sent["created_at"] == sent["sent_at"] is not None
    row = db.scalar(select(AuditLog).where(AuditLog.action == "customer.export"))
    assert row.after["emails"] == 2 and EMAIL not in json.dumps(row.after)


def test_retention_job(db, clock):
    store = make_store(db, clock)
    now = clock.now()
    old, recent = now - timedelta(days=30, seconds=1), now - timedelta(days=30)
    old_sent = queue(db, clock, store, status="sent", sent_at=old).id
    new_sent = queue(db, clock, store, status="sent", sent_at=recent).id
    old_failed = queue(db, clock, store, status="failed", next_attempt_at=old, last_error="e").id
    new_failed = queue(db, clock, store, status="failed", next_attempt_at=recent).id
    # never sent (mail not set up): a stale receipt must not go out once it is
    week = now - timedelta(days=7)
    stale = queue(db, clock, store, created_at=week - timedelta(seconds=1)).id
    new_pending = queue(db, clock, store, created_at=week).id
    engine = RolledBackEngine(db.connection())
    done = {"deleted_sent": 1, "blanked_failed": 1, "deleted_pending": 1}
    assert jobs.job_mail_retention(engine, clock) == done
    left = {row.id: row for row in rows(db)}
    assert set(left) == {new_sent, old_failed, new_failed, new_pending}
    assert old_sent not in left and stale not in left
    f = left[old_failed]
    assert (f.to_address, f.subject, f.body_text, f.body_html) == ("", "", "", "")
    assert f.status == "failed"
    assert left[new_failed].to_address == left[new_pending].to_address == EMAIL
    assert jobs.job_mail_retention(engine, clock) == dict.fromkeys(done, 0)


def test_app_role_cannot_rewrite_who_a_message_belongs_to(db, clock):
    queue(db, clock, make_store(db, clock))
    with pytest.raises(Exception, match="permission denied"), db.begin_nested():
        db.execute(update(EmailOutbox).values(customer_id=None))


# ---- settings, schedule and the sender --------------------------------------------------


def test_smtp_settings_come_from_sm_smtp_variables(monkeypatch):
    for name, value in {
        "SM_SMTP_HOST": "mail.local",
        "SM_SMTP_PORT": "2525",
        "SM_SMTP_USER": "u",
        "SM_SMTP_PASSWORD": PASSWORD,
        "SM_SMTP_FROM": "a@b.co",
        "SM_SMTP_STARTTLS": "false",
    }.items():
        monkeypatch.setenv(name, value)
    s = Settings(database_url="postgresql://x")
    assert (s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_from) == (
        "mail.local",
        2525,
        "u",
        "a@b.co",
    )
    assert s.smtp_password.get_secret_value() == PASSWORD and s.smtp_starttls is False
    for name in ("SM_SMTP_HOST", "SM_SMTP_PORT", "SM_SMTP_STARTTLS"):
        monkeypatch.delenv(name)
    s = Settings(database_url="postgresql://x")
    assert (s.smtp_host, s.smtp_port, s.smtp_starttls) == (None, 587, True)


def test_mail_jobs_are_scheduled():
    send = JOB_SCHEDULE["send_receipt_emails"]
    assert send.interval_minutes == 1 and send.heartbeat == timedelta(hours=12)
    assert send.idle({"skipped": "smtp_not_configured"}) and send.idle({"attempted": 0})
    assert not send.idle({"attempted": 1})
    assert JOB_SCHEDULE["mail_retention"].cron == {"hour": 1, "minute": 15}


class FakeSMTP:
    calls: list = []

    def __init__(self, host, port, timeout):
        self.calls.append(("connect", host, port, timeout))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def starttls(self, *, context):
        self.calls.append(("starttls", context))

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.calls.append(("send", message))


def test_sender_uses_verified_starttls(monkeypatch, settings):
    FakeSMTP.calls = []
    monkeypatch.setattr(sender.smtplib, "SMTP", FakeSMTP)
    message = EmailMessage()
    sender.send(mail_settings(settings), message)
    connect, tls, login, sent = FakeSMTP.calls
    assert connect == ("connect", "smtp.example.com", 587, sender.TIMEOUT_SECONDS)
    context = tls[1]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert login == ("login", "shop", PASSWORD) and sent == ("send", message)


def test_sender_never_logs_in_without_starttls(monkeypatch, settings):
    FakeSMTP.calls = []
    monkeypatch.setattr(sender.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(RuntimeError, match="^smtp_login_requires_tls$") as raised:
        sender.send(mail_settings(settings, smtp_starttls=False), EmailMessage())
    assert FakeSMTP.calls == []  # not even a connection
    assert PASSWORD not in repr(raised.value)


def test_sender_without_starttls_warns_without_secrets(monkeypatch, settings, caplog):
    FakeSMTP.calls = []
    monkeypatch.setattr(sender.smtplib, "SMTP", FakeSMTP)
    with caplog.at_level(logging.WARNING):
        sender.send(
            mail_settings(settings, smtp_starttls=False, smtp_user=None, smtp_password=None),
            EmailMessage(),
        )
    assert [c[0] for c in FakeSMTP.calls] == ["connect", "send"]
    (record,) = caplog.records
    assert "STARTTLS" in record.getMessage() and PASSWORD not in caplog.text
