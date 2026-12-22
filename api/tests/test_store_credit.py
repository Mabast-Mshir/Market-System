"""Store credit: refunds as a credit note (with or without a receipt, per the store's
setting), redeeming the note like a gift card, its code, its receipt and the Z report."""

import json
import re
from datetime import date
from uuid import UUID, uuid4

import pytest
from factories import make_product, make_store, system_ctx
from sqlalchemy import select, text
from test_customers import attach, enrol
from test_gift_cards import CARD_A, GIFT_TENDER, gift, loaded, register, sell_load
from test_returns import MAX, SUE, refund, staff
from test_sales import add, card, cash, complete, err, product, setup
from test_z_report import check_identity

from supermarket.audit.models import AuditLog
from supermarket.checkout import rules, sale_service
from supermarket.checkout.sale_models import SalePayment
from supermarket.checkout.sale_service import ManualSaleBody, TenderBody
from supermarket.checkout.settings_models import DEFAULT_TENDERS
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    update_checkout_settings,
)
from supermarket.core.errors import ValidationFailed
from supermarket.reports.z_report import z_report
from supermarket.returns.models import Return
from supermarket.shifts.models import DrawerEntry
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry

SC_TENDER = {
    "code": "store_credit",
    "kind": "store_credit",
    "label": {"en": "Store credit", "ar": "رصيد المتجر"},
}
TENDERS = [*DEFAULT_TENDERS, GIFT_TENDER, SC_TENDER]
CODE_RE = re.compile(r"SC[0-9ABCDEFGHJKMNPQRSTVWXYZ]{10}")
DAY = date(2026, 12, 18)


@pytest.fixture(autouse=True)
def _drop_committed_misses(owner_engine):
    """Unknown-code misses are committed in their own transaction (R29): remove them."""
    yield
    with owner_engine.begin() as conn:
        conn.execute(text("delete from audit_log where action = 'stored_value.lookup_failed'"))


def credited(db, clock, client, **settings):
    """A store with gift card and store credit tenders, and the approvers."""
    settings.setdefault("tenders", TENDERS)
    store, till, cashier = setup(db, clock, client, **settings)
    staff(db, clock, store)
    return store, till, cashier


def settings(db, clock, store, **values):
    update_checkout_settings(system_ctx(db, clock, store.id), CheckoutSettingsPatch(**values))


def no_receipt(client, p, quantity=2, **kw):
    kw.setdefault("method", "store_credit")
    return refund(client, None, [(p, quantity, "sellable")], reason="lost receipt", **kw)


def sell(client, p, quantity, tenders):
    b = add(client, p, quantity)
    r = complete(client, b, tenders)
    assert r.status_code == 201, r.text
    return r.json()


def note_of(db, return_id) -> StoredValueAccount:
    db.expire_all()
    ret = db.get(Return, UUID(return_id))
    assert ret.stored_value_account_id is not None
    return db.get(StoredValueAccount, ret.stored_value_account_id)


def ledger(db, account_id):
    db.expire_all()
    return [
        (e.kind, e.amount_minor, e.balance_after)
        for e in db.scalars(
            select(StoredValueEntry)
            .where(StoredValueEntry.account_id == account_id)
            .order_by(StoredValueEntry.created_at, StoredValueEntry.id)
        )
    ]


def credit(code, amount):
    return {"method": "store_credit", "amount_minor": amount, "code": code}


def audit_text(db) -> str:
    db.expire_all()
    rows = db.scalars(select(AuditLog)).all()
    return json.dumps(
        [[r.action, r.entity_id, r.before, r.after, r.reason] for r in rows], ensure_ascii=False
    )


def test_no_receipt_refund_as_store_credit_when_enabled(client, db, clock, client_as):
    store, till, _ = credited(db, clock, client, tenders=[*DEFAULT_TENDERS])
    p = product(db, clock, store, "MILK", "2.50")
    # no store_credit tender configured: refused whatever the setting
    err(no_receipt(client, p), 422, "method_not_allowed")
    settings(db, clock, store, tenders=TENDERS, store_credit_refunds="off")
    err(no_receipt(client, p), 422, "method_not_allowed")
    settings(db, clock, store, store_credit_refunds="no_receipt")  # the default
    key = uuid4()
    r = no_receipt(client, p, key=key)
    assert r.status_code == 201, r.text
    out = r.json()
    note = note_of(db, out["id"])
    assert out["stored_value_account_id"] == str(note.id)
    assert CODE_RE.fullmatch(note.code)
    assert (note.kind, note.status, note.balance_minor) == ("store_credit", "active", 500)
    assert (note.customer_id, note.expires_at, note.batch_id) == (None, None, None)
    assert (note.issued_store_id, note.activated_at) == (store.id, clock.now())
    masked = stored_value.mask_code(note.code)
    assert (out["method"], out["is_cash"], out["reference"]) == ("store_credit", False, masked)
    assert ledger(db, note.id) == [("issued", 500, 500)]
    entry = db.scalar(select(StoredValueEntry).where(StoredValueEntry.account_id == note.id))
    assert entry.return_id == UUID(out["id"]) and entry.sale_id is None
    # no cash left the drawer
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "refund")) is None
    row = db.scalar(select(AuditLog).where(AuditLog.action == "store_credit.issue"))
    assert row.entity_type == "stored_value_account" and row.entity_id == str(note.id)
    assert row.after == {
        "code": masked,
        "amount_minor": 500,
        "return_id": out["id"],
        "expires_at": None,
    }
    assert note.code not in audit_text(db)  # never in the clear in audit rows

    # the receipt prints the full code (a Code 128 barcode) and so does an approved reprint
    doc = client.post(f"/api/returns/{out['id']}/receipt", json={}).json()
    assert doc["is_copy"] is False
    assert doc["store_credit"] == {"code": note.code, "amount_minor": 500, "expires_at": None}
    (pay,) = doc["payments"]
    assert (pay["method"], pay["reference"], pay["balance_after"]) == ("store_credit", masked, 500)
    err(client.post(f"/api/returns/{out['id']}/receipt", json={}), 403, "approval_required")
    again = client.post(f"/api/returns/{out['id']}/receipt", json={"approval": SUE}).json()
    assert again["is_copy"] is True and again["store_credit"]["code"] == note.code
    # the back office sees the receipt, but the code only masked
    view = client_as("manager").get(f"/api/returns/{out['id']}/receipt").json()
    assert view["store_credit"]["code"] == masked
    assert note.code not in json.dumps(view)

    # a replay answers the stored return and issues no second note
    replay = no_receipt(client, p, key=key)
    assert (replay.status_code, replay.json()["id"]) == (200, out["id"])
    db.expire_all()
    assert len(db.scalars(select(StoredValueAccount)).all()) == 1
    assert len(db.scalars(select(StoredValueEntry)).all()) == 1

    # an expiry period dates the note from its issue
    settings(db, clock, store, store_credit_expiry_months=6)
    r = no_receipt(client, p, quantity=1)
    assert r.status_code == 201, r.text
    later = note_of(db, r.json()["id"])
    assert later.expires_at == clock.now().replace(year=2027, month=6)
    assert later.code != note.code
    doc = client.post(f"/api/returns/{r.json()['id']}/receipt", json={}).json()
    assert doc["store_credit"]["amount_minor"] == 250
    assert doc["store_credit"]["expires_at"].startswith("2027-06-18")


def test_receipt_refund_to_store_credit_needs_always(client, db, clock):
    store, _, _ = credited(db, clock, client, loyalty_enabled=True)
    p = product(db, clock, store, "TOWEL", "5.00")
    member = enrol(client, phone="07701234567")
    attach(client, member["id"])
    sale = sell(client, p, 2, [card(1000, "AUTH-9")])  # paid by card only
    err(
        refund(client, sale, [(0, 1, "sellable")], method="store_credit"),
        422,
        "method_not_allowed",
    )
    settings(db, clock, store, store_credit_refunds="off")
    err(
        refund(client, sale, [(0, 1, "sellable")], method="store_credit"),
        422,
        "method_not_allowed",
    )
    settings(db, clock, store, store_credit_refunds="always")
    r = refund(client, sale, [(0, 1, "sellable")], method="store_credit")
    assert r.status_code == 201, r.text
    note = note_of(db, r.json()["id"])
    # the sale's member owns the note; not capped by what the sale took by store credit (0)
    assert (note.balance_minor, note.customer_id) == (500, UUID(member["id"]))
    # nor by earlier credit notes: the rest of the sale goes to credit as well
    r = refund(client, sale, [(0, 1, "sellable")], method="store_credit", approval=MAX)
    assert r.status_code == 201, r.text
    assert note_of(db, r.json()["id"]).balance_minor == 500
    # "always" covers a no-receipt return too
    assert no_receipt(client, p, quantity=1).status_code == 201


def test_credit_note_redeemed_in_two_sales(client, db, clock):
    store, _, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "SOAP", "2.00")
    r = no_receipt(client, p, quantity=5)  # 10.00 of credit
    assert r.status_code == 201, r.text
    note = note_of(db, r.json()["id"])
    sell_load(client, CARD_A, 1000)
    b = add(client, p, 3)
    # the tender kind must match the code's kind
    err(complete(client, b, [gift(note.code, 600)]), 409, "not_a_gift_card")
    err(complete(client, b, [credit(CARD_A, 600)]), 409, "not_store_credit")
    err(
        complete(client, b, [credit(note.code, 500), credit(note.code, 100)]),
        422,
        "tender_duplicate_card",
    )
    first = complete(client, b, [credit(note.code.lower(), 600)])
    assert first.status_code == 201, first.text
    assert ledger(db, note.id)[-1] == ("redeemed", -600, 400)
    pay = db.scalar(select(SalePayment).where(SalePayment.sale_id == UUID(first.json()["id"])))
    assert (pay.method, pay.reference, pay.stored_value_account_id) == (
        "store_credit",
        stored_value.mask_code(note.code),
        note.id,
    )
    b = add(client, p, 3)
    e = err(complete(client, b, [credit(note.code, 600)]), 409, "stored_value_insufficient")
    assert e["details"] == {"balance_minor": 400}
    second = complete(client, b, [credit(note.code, 400), cash(200)])
    assert second.status_code == 201, second.text
    assert ledger(db, note.id) == [
        ("issued", 1000, 1000),
        ("redeemed", -600, 400),
        ("redeemed", -400, 0),
    ]
    # store credit, like a gift card, never pays for a gift card load
    r = no_receipt(client, p, quantity=1)
    other = note_of(db, r.json()["id"])
    b = loaded(client, CARD_A, 500)
    err(
        complete(client, b, [credit(other.code, 200), cash(300)]),
        422,
        "stored_value_for_card_load",
    )


def test_manual_sale_refuses_store_credit(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    update_checkout_settings(ctx, CheckoutSettingsPatch(tenders=TENDERS))
    p = make_product(db, clock, store, sku="TEA")
    body = ManualSaleBody(
        idempotency_key=uuid4(),
        occurred_at=clock.now(),
        lines=[{"product_id": p.id, "quantity": 1, "unit_price_minor": 100}],
        tenders=[TenderBody(method="store_credit", amount_minor=100, code="SC0000000000")],
        note="paper slip 12",
    )
    with pytest.raises(ValidationFailed) as e:
        sale_service.create_manual_sale(ctx, body)
    assert e.value.code == "method_not_allowed"  # R7


def test_code_is_unguessable_and_not_digits_only(client, db, clock, monkeypatch):
    store, _, _ = credited(db, clock, client)
    p = product(db, clock, store, "SOAP", "2.00")
    codes = []
    for _ in range(5):
        r = no_receipt(client, p, quantity=1)
        assert r.status_code == 201, r.text
        codes.append(note_of(db, r.json()["id"]).code)
    assert len(set(codes)) == 5
    for code in codes:
        assert CODE_RE.fullmatch(code)
        assert not code.isdigit() and not rules.contains_card_number(code)
    # drawn with `secrets`, one character at a time from the Crockford alphabet; a code that
    # clashes with any other shop code (here a product barcode) is drawn again
    make_product(db, clock, store, sku="ODD", barcodes=("SC0000000000",))
    drawn: list[str] = []
    script = iter("0" * 10 + "1" * 10)

    def choice(alphabet):
        assert alphabet == "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        drawn.append(next(script))
        return drawn[-1]

    monkeypatch.setattr(stored_value.secrets, "choice", choice)
    r = no_receipt(client, p, quantity=1)
    assert r.status_code == 201, r.text
    assert note_of(db, r.json()["id"]).code == "SC1111111111"
    assert len(drawn) == 20
    # a note committed with the same code between the check and the insert (the unique
    # index) is drawn again too, in its own savepoint
    script = iter("1" * 10 + "2" * 10)
    monkeypatch.setattr(stored_value, "code_in_use", lambda session, code: None)
    r = no_receipt(client, p, quantity=1)
    assert r.status_code == 201, r.text
    assert note_of(db, r.json()["id"]).code == "SC2222222222"


def test_store_credit_settings_validated(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    for patch, code in (
        ({"store_credit_refunds": "sometimes"}, "store_credit_refunds_invalid"),
        ({"store_credit_expiry_months": 121}, "store_credit_expiry_invalid"),
        ({"store_credit_expiry_months": -1}, "store_credit_expiry_invalid"),
        ({"tenders": [*TENDERS, {**SC_TENDER, "code": "credit2"}]}, "tender_store_credit_invalid"),
        (
            {"tenders": [*DEFAULT_TENDERS, {**SC_TENDER, "requires_reference": True}]},
            "tender_store_credit_invalid",
        ),
        (
            {"tenders": [*DEFAULT_TENDERS, {**SC_TENDER, "code": "credit"}]},
            "tender_store_credit_invalid",
        ),
    ):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(**patch))
        assert e.value.code == code, patch
    row = update_checkout_settings(
        ctx, CheckoutSettingsPatch(store_credit_refunds="always", store_credit_expiry_months=12)
    )
    assert (row.store_credit_refunds, row.store_credit_expiry_months) == ("always", 12)


def test_z_identity_with_store_credit(client, db, clock):
    store, till, _ = credited(db, clock, client, store_credit_refunds="always")
    p = product(db, clock, store, "JAM", "2.50")
    sale = sell(client, p, 4, [cash(1000)])
    r = refund(client, sale, [(0, 2, "sellable")], method="store_credit")
    assert r.status_code == 201, r.text
    note = note_of(db, r.json()["id"])
    spent = sell(client, p, 1, [credit(note.code, 250)])
    assert spent["total_minor"] == 250
    assert refund(client, sale, [(0, 1, "sellable")]).status_code == 201  # cash
    for till_id in (None, till.id):
        report = z_report(db, store.id, DAY, till_id)
        check_identity(report)
        assert report.stored_value.store_credit_issued_minor == 500
        assert report.stored_value.redeemed_by_kind.store_credit == 250
        assert report.stored_value.refunded_to_cards_minor == 0
        by = {t.method: t for t in report.tenders}
        assert (by["store_credit"].sales_minor, by["store_credit"].refunds_minor) == (250, 500)
        assert by["store_credit"].net_minor == -250
        assert report.refunds.total_minor == 750
