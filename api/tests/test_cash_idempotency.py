"""I4: cash movements and no-sale are replay-safe by idempotency key."""

from datetime import timedelta
from uuid import uuid4

from factories import assert_replay, make_pin_user
from sqlalchemy import func, select
from test_sales import err, setup

from supermarket.audit.models import AuditLog
from supermarket.shifts.models import CashMovement, DrawerEntry

SUE = {"username": "sue", "pin": "4821"}
MOVE_URL = "/api/shifts/current/cash-movements"


def _count(db, model, *where):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model).where(*where))


def _move(key, **over):
    return {
        "idempotency_key": str(key),
        "kind": "paid_out",
        "amount_minor": 700,
        "reason": "ice",
        "approval": SUE,
    } | over


def test_cash_movement_replay_returns_the_stored_row_once(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    first = client.post(MOVE_URL, json=_move(key))
    assert first.status_code == 200, first.text
    again = client.post(MOVE_URL, json=_move(key, reason="  ice "))
    assert again.status_code == 200, again.text
    assert_replay(again.json(), first.json())
    assert _count(db, CashMovement) == 1
    assert _count(db, DrawerEntry, DrawerEntry.kind == "paid_out") == 1
    assert _count(db, AuditLog, AuditLog.action == "cash.paid_out") == 1


def test_cash_movement_replay_after_close_still_returns_the_row(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    first = client.post(MOVE_URL, json=_move(key)).json()
    r = client.post("/api/shifts/current/close", json={"counted_minor": 99_300})
    assert r.status_code == 200, r.text
    again = client.post(MOVE_URL, json=_move(key))
    assert again.status_code == 200 and again.json()["id"] == first["id"]


def test_cash_movement_same_key_different_body_is_409(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    assert client.post(MOVE_URL, json=_move(key)).status_code == 200
    for change in ({"amount_minor": 701}, {"kind": "pickup"}, {"reason": "other"}):
        err(client.post(MOVE_URL, json=_move(key, **change)), 409, "idempotency_conflict")
    assert _count(db, CashMovement) == 1


def test_cash_movement_needs_a_key(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    body = _move(uuid4())
    del body["idempotency_key"]
    assert client.post(MOVE_URL, json=body).status_code == 422
    assert _count(db, CashMovement) == 0


def test_cash_movement_key_is_unique_in_the_database(db):
    from sqlalchemy import text

    row = db.execute(
        text(
            "select is_nullable from information_schema.columns "
            "where table_name = 'cash_movements' and column_name = 'idempotency_key'"
        )
    ).scalar_one()
    assert row == "NO"
    constraint = db.execute(
        text(
            "select 1 from pg_constraint where conname = 'cash_movements_idempotency_key_key' "
            "and contype = 'u'"
        )
    ).scalar_one_or_none()
    assert constraint == 1


def _no_sale(key, reason="change for a customer"):
    return {"idempotency_key": str(key), "reason": reason, "approval": SUE}


def test_no_sale_replay_is_recorded_once(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    first = client.post("/api/till/no-sale", json=_no_sale(key))
    assert first.status_code == 200, first.text
    clock.advance(timedelta(minutes=2))
    again = client.post("/api/till/no-sale", json=_no_sale(key))
    assert again.status_code == 200, again.text
    assert_replay(again.json(), first.json())
    assert _count(db, AuditLog, AuditLog.action == "drawer.no_sale") == 1


def test_no_sale_same_key_different_reason_is_409(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    assert client.post("/api/till/no-sale", json=_no_sale(key)).status_code == 200
    err(client.post("/api/till/no-sale", json=_no_sale(key, "else")), 409, "idempotency_conflict")
    assert _count(db, AuditLog, AuditLog.action == "drawer.no_sale") == 1


def test_no_sale_needs_a_key(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    r = client.post("/api/till/no-sale", json={"reason": "x", "approval": SUE})
    assert r.status_code == 422


def test_no_sale_replay_is_audited_and_counted_as_a_drawer_opening(client, db, clock):
    """A replay hands the slip out again, and printing it opens the drawer: never silently."""
    from datetime import date

    from supermarket.reports.z_report import z_report

    store, till, _ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    key = uuid4()
    assert client.post("/api/till/no-sale", json=_no_sale(key)).status_code == 200
    assert client.post("/api/till/no-sale", json=_no_sale(key)).status_code == 200
    assert client.post("/api/till/no-sale", json=_no_sale(key)).status_code == 200
    assert _count(db, AuditLog, AuditLog.action == "drawer.no_sale") == 1
    assert _count(db, AuditLog, AuditLog.action == "drawer.no_sale_replay") == 2
    z = z_report(db, store.id, date(2026, 12, 18), till.id, now=clock.now())
    assert z.drawer.no_sales == 3
