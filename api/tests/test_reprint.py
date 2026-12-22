"""I2 (ruling F-2): the server decides COPY; every till reprint is approved like a no-sale."""

from datetime import date

from factories import PIN, make_pin_user
from sqlalchemy import func, select
from test_receipts import err, sell
from test_returns import refund, staff
from test_returns import sell as sell_for_return
from test_sales import cash, product, setup

from supermarket.audit.models import AuditLog
from supermarket.reports.z_report import z_report

SUE = {"username": "sue", "pin": PIN}


def _count(db, action):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == action))


def test_first_print_is_the_original_and_a_second_needs_approval(client, db, clock):
    store, till, cashier = setup(db, clock, client)
    sue = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    first = client.post(url, json={})
    assert first.status_code == 200, first.text
    assert first.json()["is_copy"] is False
    assert _count(db, "receipt.print") == 1
    # the reprint opens the drawer again: a cashier needs a supervisor, as for a no-sale
    err(client.post(url, json={}), 403, "approval_required")
    assert client.post(url, json={}).json()["error"]["details"] == {"permission": "till.no_sale"}
    again = client.post(url, json={"approval": SUE})
    assert again.status_code == 200, again.text
    assert again.json()["is_copy"] is True
    row = db.execute(select(AuditLog).where(AuditLog.action == "receipt.reprint")).scalar_one()
    assert (row.actor_user_id, row.approved_by, row.till_id) == (cashier.id, sue.id, till.id)
    assert row.after["receipt_code"] == "T1-000001"


def test_client_copy_false_is_ignored(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    assert client.get(url, params={"copy": "false"}).json()["is_copy"] is False
    # a second print, whatever the client says, is a copy and needs the approval
    err(client.get(url, params={"copy": "false"}), 403, "approval_required")
    d = client.post(url, params={"copy": "false"}, json={"approval": SUE}).json()
    assert d["is_copy"] is True


def test_supervisor_reprints_without_asking(client, db, clock):
    from factories import device, sign_in
    from fastapi.testclient import TestClient

    store, till, _ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    assert client.post(url, json={}).json()["is_copy"] is False
    # sue signs in on the same till (amal's shift is still open there, so she cannot sell,
    # but the reprint needs the actor's own shift): give her a till of her own
    from factories import make_till, open_shift_api

    till2, token2 = make_till(db, clock, store, code="T2")
    c2 = TestClient(client.app)
    device(c2, token2)
    sign_in(c2, "sue")
    open_shift_api(c2)
    r = c2.post(url, json={})
    assert r.status_code == 200 and r.json()["is_copy"] is True
    row = db.execute(select(AuditLog).where(AuditLog.action == "receipt.reprint")).scalar_one()
    assert row.approved_by is None and row.till_id == till2.id
    del till


def test_back_office_read_is_always_a_copy_and_audited(client, db, clock, client_as):
    store, *_ = setup(db, clock, client)
    sale = sell(client, db, clock, store)
    manager = client_as("manager")
    d = manager.get(f"/api/sales/{sale['id']}/receipt", params={"copy": "false"})
    assert d.status_code == 200, d.text
    assert d.json()["is_copy"] is True
    row = db.execute(select(AuditLog).where(AuditLog.action == "receipt.view")).scalar_one()
    assert row.till_id is None and row.entity_id == sale["id"]
    # a back-office read does not use up the original
    assert client.post(f"/api/sales/{sale['id']}/receipt", json={}).json()["is_copy"] is False


def test_return_receipt_follows_the_same_rule(client, db, clock):
    store, *_ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell_for_return(client, p, 2, [cash(500)])
    made = refund(client, sale, [(0, 1, "sellable")]).json()
    url = f"/api/returns/{made['id']}/receipt"
    assert client.post(url, json={}).json()["is_copy"] is False
    err(client.post(url, json={}), 403, "approval_required")
    assert client.post(url, json={"approval": SUE}).json()["is_copy"] is True


def test_reprint_needs_the_actors_open_shift(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    assert client.post(url, json={}).status_code == 200
    assert client.post("/api/shifts/current/close", json={"counted_minor": 0}).status_code == 200
    err(client.post(url, json={"approval": SUE}), 409, "no_shift")
    assert _count(db, "receipt.reprint") == 0


def test_z_report_counts_no_sales_and_reprints(client, db, clock):
    from uuid import uuid4

    store, till, _ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    sale = sell(client, db, clock, store)
    url = f"/api/sales/{sale['id']}/receipt"
    client.post(url, json={})
    assert client.post(url, json={"approval": SUE}).status_code == 200
    assert client.post(url, json={"approval": SUE}).status_code == 200
    body = {"idempotency_key": str(uuid4()), "reason": "change", "approval": SUE}
    assert client.post("/api/till/no-sale", json=body).status_code == 200
    day = date(2026, 12, 18)
    for till_id in (None, till.id):
        z = z_report(db, store.id, day, till_id, now=clock.now())
        assert (z.drawer.no_sales, z.drawer.reprints) == (1, 2)
    other = z_report(db, store.id, date(2026, 12, 17), None, now=clock.now())
    assert (other.drawer.no_sales, other.drawer.reprints) == (0, 0)
