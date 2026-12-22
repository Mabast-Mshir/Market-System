"""I3 (ruling F-3): a supervisor force-closes a shift the cashier forgot to close."""

from conftest import login
from factories import make_user
from sqlalchemy import select, text
from test_sales import add, cash, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.auth.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    TILL_SESSION_PERMISSIONS,
    Permission,
)
from supermarket.shifts.models import Shift


def _shift_id(client):
    return client.get("/api/shifts/current").json()["id"]


def _boss(db, clock, store, client_factory, role="supervisor", username="sue"):
    make_user(db, clock, store, role_code=role, username=username)
    c = client_factory()
    login(c, username)
    return c


def _new_client(client):
    from fastapi.testclient import TestClient

    return lambda: TestClient(client.app)


def test_force_close_permission_is_granted_to_supervisors_and_up():
    holders = {
        r for r, ps in DEFAULT_ROLE_PERMISSIONS.items() if Permission.SHIFTS_FORCE_CLOSE in ps
    }
    assert holders == {"supervisor", "manager", "admin"}
    # a back-office action: a PIN-only till session never carries it
    assert Permission.SHIFTS_FORCE_CLOSE not in TILL_SESSION_PERMISSIONS


def test_migration_grants_force_close(db):
    rows = db.execute(
        text("select role_code from role_permissions where permission = 'shifts.force_close'")
    ).scalars()
    assert set(rows) == {"supervisor", "manager", "admin"}


def test_supervisor_force_closes_with_a_blind_count(client, db, clock):
    store, till, cashier = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    assert complete(client, add(client, p, 2), [cash(500)]).status_code == 201
    shift_id = _shift_id(client)
    boss = _boss(db, clock, store, _new_client(client))
    listed = boss.get("/api/shifts/open")
    assert listed.status_code == 200, listed.text
    (row,) = listed.json()
    assert row["id"] == shift_id and row["till_code"] == "T1" and row["cashier"] == "Test User"
    assert "expected_minor" not in row  # a blind count: nothing to anchor the count on
    r = boss.post(
        f"/api/shifts/{shift_id}/force-close",
        json={"counted_minor": 100_400, "reason": "  cashier went home  "},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["expected_minor"], out["counted_minor"], out["variance_minor"]) == (
        100_500,
        100_400,
        -100,
    )
    db.expire_all()
    shift = db.get(Shift, shift_id)
    sue = db.scalar(text("select id from users where username = 'sue'"))
    assert shift.closed_at is not None and shift.closed_by == sue and shift.user_id == cashier.id
    entry = db.execute(select(AuditLog).where(AuditLog.action == "shift.force_close")).scalar_one()
    assert entry.actor_user_id == sue and entry.reason == "cashier went home"
    assert entry.before["closed_at"] is None and entry.after["variance_minor"] == -100
    assert entry.after["closed_by"] == str(sue)
    # the till is free again; the cashier's session finds no shift
    assert client.get("/api/shifts/current").json() is None
    assert boss.get("/api/shifts/open").json() == []
    del till


def test_force_close_with_counts(client, db, clock):
    store, *_ = setup(db, clock, client)
    shift_id = _shift_id(client)
    boss = _boss(db, clock, store, _new_client(client))
    r = boss.post(
        f"/api/shifts/{shift_id}/force-close",
        json={"counts": {"10000": 10}, "reason": "forgot"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["counted_minor"] == 100_000 and r.json()["variance_minor"] == 0


def test_force_close_input_rules(client, db, clock):
    store, *_ = setup(db, clock, client)
    shift_id = _shift_id(client)
    boss = _boss(db, clock, store, _new_client(client))
    url = f"/api/shifts/{shift_id}/force-close"
    err(boss.post(url, json={"reason": "x"}), 422, "count_input_invalid")
    both = {"counts": {"10000": 1}, "counted_minor": 1, "reason": "x"}
    err(boss.post(url, json=both), 422, "count_input_invalid")
    err(boss.post(url, json={"counted_minor": 1, "reason": "  "}), 422, "reason_required")
    err(boss.post(url, json={"counted_minor": 1, "reason": "x" * 201}), 422, "reason_required")
    card = {"counted_minor": 1, "reason": "card 4111 1111 1111 1111"}
    err(boss.post(url, json=card), 422, "card_number")
    err(boss.post(url, json={"counted_minor": -1, "reason": "x"}), 422, "amount_invalid")
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "shift.force_close")) is None


def test_force_close_refused_with_a_live_basket(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    add(client, p, 1)
    shift_id = _shift_id(client)
    boss = _boss(db, clock, store, _new_client(client))
    url = f"/api/shifts/{shift_id}/force-close"
    body = {"counted_minor": 1, "reason": "forgot"}
    err(boss.post(url, json=body), 409, "shift_has_basket")
    # a basket suspended during this shift counts too: someone means to come back to it
    assert client.post("/api/baskets/current/suspend").status_code == 200
    err(boss.post(url, json=body), 409, "shift_has_basket")


def test_force_close_needs_the_permission_and_an_open_shift(client, db, clock, client_as):
    store, *_ = setup(db, clock, client)
    shift_id = _shift_id(client)
    body = {"counted_minor": 1, "reason": "forgot"}
    plain = client_as("cashier")
    assert plain.post(f"/api/shifts/{shift_id}/force-close", json=body).status_code == 403
    assert plain.get("/api/shifts/open").status_code == 403
    # a till session (even a supervisor's) cannot: it is a back-office action
    assert client.post(f"/api/shifts/{shift_id}/force-close", json=body).status_code == 403
    boss = _boss(db, clock, store, _new_client(client))
    assert boss.post(f"/api/shifts/{shift_id}/force-close", json=body).status_code == 200
    err(boss.post(f"/api/shifts/{shift_id}/force-close", json=body), 409, "shift_closed")
    ghost = "00000000-0000-0000-0000-000000000000"
    err(boss.post(f"/api/shifts/{ghost}/force-close", json=body), 404, "not_found")


def test_force_close_other_store_is_404(client, db, clock):
    from factories import make_store

    _, *_ = setup(db, clock, client)
    shift_id = _shift_id(client)
    other = make_store(db, clock, code="OTH", name="Other")
    boss = _boss(db, clock, other, _new_client(client), username="olga")
    body = {"counted_minor": 1, "reason": "forgot"}
    err(boss.post(f"/api/shifts/{shift_id}/force-close", json=body), 404, "not_found")
    assert boss.get("/api/shifts/open").json() == []
