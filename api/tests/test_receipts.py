from uuid import uuid4

import pytest
from factories import (
    PIN,
    device,
    make_pin_user,
    make_store,
    make_till,
    sign_in,
    system_ctx,
)
from sqlalchemy import select
from test_sales import add, card, cash, complete, product, setup

from supermarket.audit.models import AuditLog
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.fiscal import FiscalModule, active_module
from supermarket.fiscal.plain import PlainReceiptModule
from supermarket.shifts.models import DrawerEntry


def err(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code, r.text


def sell(client, db, clock, store, tenders_for=None):
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p, 2)
    r = complete(client, b, tenders_for or [cash(300), card(200, "AUTH-9")])
    assert r.status_code == 201, r.text
    return r.json()


def test_receipt_has_legal_header_tax_bands_and_payments(client, db, clock):
    store, till, cashier = setup(db, clock, client)
    update_checkout_settings(
        system_ctx(db, clock, store.id),
        CheckoutSettingsPatch(receipt_header={"address": "1 Main St", "tax_id": "TX-1"}),
    )
    sale = sell(client, db, clock, store)
    r = client.get(f"/api/sales/{sale['id']}/receipt")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "sale" and d["is_copy"] is False
    assert d["header"]["legal_name"] == "Main Store"  # fallback to the store name
    assert d["header"]["address"] == "1 Main St" and d["header"]["tax_id"] == "TX-1"
    assert d["receipt_code"] == d["barcode"] == "T1-000001"
    assert d["till_code"] == "T1" and d["cashier"] == "Test User"
    assert (d["currency_code"], d["currency_exponent"], d["locale"]) == ("USD", 2, "en")
    assert (d["amount_minor"], d["tax_minor"], d["total_minor"]) == (500, 65, 500)
    assert d["bands"] == [{"rate_bp": 1500, "amount_minor": 500, "tax_minor": 65}]
    (line,) = d["lines"]
    assert line["sku"] == "MILK" and line["quantity"] == 2 and line["amount_minor"] == 500
    pays = {p["method"]: p for p in d["payments"]}
    assert pays["cash"]["label"] == "Cash" and pays["card"]["label"] == "Card"
    assert pays["card"]["reference"] == "AUTH-9" and pays["cash"]["reference"] is None
    assert (d["cash_tendered_minor"], d["change_minor"], d["cash_rounding_minor"]) == (300, 0, 0)
    assert "pin" not in str(d).lower() and d["is_manual"] is False


def test_receipt_time_is_store_local(client, db, clock):
    store, *_ = setup(db, clock, client)  # Asia/Baghdad, UTC+3; clock is 10:00 UTC
    sale = sell(client, db, clock, store)
    d = client.get(f"/api/sales/{sale['id']}/receipt").json()
    assert d["local_time"].startswith("2026-12-18T13:00:00") and d["local_time"].endswith("+03:00")


def test_reprint_marks_copy_and_audits(client, db, clock):
    store, *_ = setup(db, clock, client)
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    d = client.get(url, params={"copy": "false"}).json()
    assert d["is_copy"] is False
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "receipt.reprint")) is None
    # ruling F-2: a second print is a copy and is approved like a no-sale
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    err(client.get(url, params={"copy": "true"}), 403, "approval_required")
    d = client.post(url, json={"approval": {"username": "sue", "pin": PIN}}).json()
    assert d["is_copy"] is True
    row = db.execute(select(AuditLog).where(AuditLog.action == "receipt.reprint")).scalar_one()
    assert row.after["receipt_code"] == "T1-000001" and row.till_id is not None


def test_no_sale_requires_supervisor_and_audits_both(client, db, clock):
    store, till, cashier = setup(db, clock, client)
    sue = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    url = "/api/till/no-sale"
    err(
        client.post(url, json={"reason": "change", "idempotency_key": str(uuid4())}),
        403,
        "approval_required",
    )
    bad = {"username": "sue", "pin": "0000"}
    err(
        client.post(
            url, json={"reason": "change", "approval": bad, "idempotency_key": str(uuid4())}
        ),
        403,
        "approval_invalid",
    )
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "drawer.no_sale")) is None
    ok = {"username": "sue", "pin": PIN}
    r = client.post(
        url,
        json={
            "reason": "  change for a customer ",
            "approval": ok,
            "idempotency_key": str(uuid4()),
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "no_sale" and d["lines"] == [] and d["till_code"] == "T1"
    assert d["cashier"] == "Test User" and d["total_minor"] == 0
    row = db.execute(select(AuditLog).where(AuditLog.action == "drawer.no_sale")).scalar_one()
    assert row.actor_user_id == cashier.id and row.approved_by == sue.id
    assert row.till_id == till.id and row.reason == "change for a customer"
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "no_sale")) is None


def test_no_sale_without_shift_is_409(client, db, clock):
    store, *_ = setup(db, clock, client)
    client.post("/api/shifts/current/close", json={"counts": {}})
    sue = {"username": "sue", "pin": PIN}
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    r = client.post(
        "/api/till/no-sale", json={"reason": "x", "approval": sue, "idempotency_key": str(uuid4())}
    )
    err(r, 409, "no_shift")
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "drawer.no_sale")) is None


@pytest.mark.parametrize("reason", ["", "   ", "x" * 201])
def test_no_sale_reason_required(client, db, clock, reason):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    r = client.post(
        "/api/till/no-sale",
        json={
            "reason": reason,
            "approval": {"username": "sue", "pin": PIN},
            "idempotency_key": str(uuid4()),
        },
    )
    err(r, 422, "reason_required")


def test_receipt_other_store_404(client, db, clock):
    store, *_ = setup(db, clock, client)
    sale = sell(client, db, clock, store)
    other = make_store(db, clock, code="OTHER", name="Other")
    make_pin_user(db, clock, other, role_code="cashier", username="zed")
    from fastapi.testclient import TestClient

    _, token = make_till(db, clock, other)
    c2 = TestClient(client.app)
    device(c2, token)
    sign_in(c2, "zed")
    err(c2.get(f"/api/sales/{sale['id']}/receipt", params={"copy": "true"}), 404, "not_found")
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "receipt.reprint")) is None
    err(client.get(f"/api/sales/{uuid4()}/receipt"), 404, "not_found")


def test_active_module_is_plain():
    assert isinstance(active_module(), PlainReceiptModule)
    assert isinstance(active_module(), FiscalModule)


def test_receipt_carries_the_cash_due_after_rounding(client, db, clock):
    """M8: the receipt prints Total, Cash rounding, then To pay: the cash applied."""
    store, *_ = setup(db, clock, client, cash_rounding_minor=25)
    p = product(db, clock, store, "MILK", "2.40")
    b = add(client, p, 1)
    r = complete(client, b, [cash(500)])
    assert r.status_code == 201, r.text
    d = client.get(f"/api/sales/{r.json()['id']}/receipt").json()
    assert (d["total_minor"], d["cash_rounding_minor"], d["cash_due_minor"]) == (240, 10, 250)
    split = complete(client, add(client, p, 2), [card(300, "AUTH-1"), cash(200)])
    assert split.status_code == 201, split.text
    d = client.get(f"/api/sales/{split.json()['id']}/receipt").json()
    assert (d["cash_rounding_minor"], d["cash_due_minor"]) == (-5, 175)  # 180 left, to the 25
