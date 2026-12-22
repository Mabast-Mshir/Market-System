from datetime import datetime
from uuid import uuid4

import pytest
from factories import (
    device,
    make_pin_user,
    make_store,
    make_till,
    sign_in,
    system_ctx,
)
from factories import open_shift_api as open_shift
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit.models import AuditLog
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.shifts.models import CashMovement, DrawerEntry, Shift

PIN = "4821"
DENOMS = [250, 500, 1000, 5000, 10000, 25000, 50000]


def setup(db, clock, client, *, denominations=DENOMS, blind_close=True):
    store = make_store(db, clock)
    update_checkout_settings(
        system_ctx(db, clock, store.id),
        CheckoutSettingsPatch(denominations=denominations, blind_close=blind_close),
    )
    till, token = make_till(db, clock, store)
    cashier = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    device(client, token)
    sign_in(client, "amal")
    return store, till, token, cashier


def test_open_with_counts_totals_float(client, db, clock):
    _, _, _, cashier = setup(db, clock, client)
    r = client.post("/api/shifts/open", json={"counts": {"50000": 2, "5000": 3}})
    assert r.status_code == 200, r.text
    assert r.json()["opening_float_minor"] == 115_000
    shift = db.execute(select(Shift)).scalar_one()
    assert shift.opening_counts == {"50000": 2, "5000": 3}
    assert shift.user_id == cashier.id
    entry = db.execute(select(DrawerEntry)).scalar_one()
    assert (entry.kind, entry.amount_minor, entry.shift_id) == ("float", 115_000, shift.id)
    assert db.execute(select(AuditLog).where(AuditLog.action == "shift.open")).scalar_one()


def test_open_input_validation(client, db, clock):
    setup(db, clock, client)
    for body in (
        {},
        {"opening_float_minor": 1, "counts": {"250": 1}},
    ):
        r = client.post("/api/shifts/open", json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "float_input_invalid"
    r = client.post("/api/shifts/open", json={"counts": {"7": 1}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_denomination"
    r = client.post("/api/shifts/open", json={"opening_float_minor": -1})
    assert r.status_code == 422
    r = client.post("/api/shifts/open", json={"opening_float_minor": 2**53})
    assert r.status_code == 422
    assert open_shift(client, 0)["opening_float_minor"] == 0


def test_one_open_shift_per_till_and_per_user(client, db, clock):
    store, till, token, cashier = setup(db, clock, client)
    open_shift(client)
    r = client.post("/api/shifts/open", json={"opening_float_minor": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "shift_open"
    # another user on the same till
    make_pin_user(db, clock, store, role_code="cashier", username="bob")
    c2 = TestClient(client.app)
    device(c2, token)
    sign_in(c2, "bob")
    r = c2.post("/api/shifts/open", json={"opening_float_minor": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "shift_open"
    # same user on another till
    _, token2 = make_till(db, clock, store, code="T2")
    c3 = TestClient(client.app)
    device(c3, token2)
    sign_in(c3, "amal")
    r = c3.post("/api/shifts/open", json={"opening_float_minor": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "shift_open"


def test_blind_close_hides_expected_from_cashier_until_closed(client, db, clock):
    store, _, token, _ = setup(db, clock, client)
    assert client.get("/api/shifts/current").json() is None
    open_shift(client)
    body = client.get("/api/shifts/current").json()
    assert body["expected_minor"] is None and body["opening_float_minor"] == 100_000
    # a manager sees it
    make_pin_user(db, clock, store, role_code="manager", username="mona")
    close = client.post("/api/shifts/current/close", json={"counts": {"50000": 2}})
    assert close.status_code == 200
    assert close.json()["expected_minor"] == 100_000  # shown once closed
    # manager opens a new shift on the same till and sees expected
    m = TestClient(client.app)
    device(m, token)
    sign_in(m, "mona")
    open_shift(m, 5000)
    assert m.get("/api/shifts/current").json()["expected_minor"] == 5000


def test_blind_close_off_shows_expected(client, db, clock):
    setup(db, clock, client, blind_close=False)
    open_shift(client)
    assert client.get("/api/shifts/current").json()["expected_minor"] == 100_000


def _supervisor(db, clock, store):
    return make_pin_user(db, clock, store, role_code="supervisor", username="sue")


def test_paid_out_needs_supervisor_approval_and_records_both(client, db, clock):
    store, _, _, cashier = setup(db, clock, client, blind_close=False)
    sue = _supervisor(db, clock, store)
    open_shift(client)
    url = "/api/shifts/current/cash-movements"
    body = {"kind": "paid_out", "amount_minor": 2000, "reason": "  Ice delivery "}
    body["idempotency_key"] = str(uuid4())
    r = client.post(url, json=body)
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_required"
    r = client.post(url, json=body | {"approval": {"username": "sue", "pin": "0000"}})
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_invalid"
    r = client.post(url, json=body | {"approval": {"username": "sue", "pin": PIN}})
    assert r.status_code == 200, r.text
    assert r.json()["reason"] == "Ice delivery"
    cm = db.execute(select(CashMovement)).scalar_one()
    assert (cm.kind, cm.amount_minor, cm.created_by, cm.approved_by) == (
        "paid_out",
        2000,
        cashier.id,
        sue.id,
    )
    entries = sorted(db.execute(select(DrawerEntry)).scalars(), key=lambda e: e.amount_minor)
    assert [(e.kind, e.amount_minor) for e in entries] == [("paid_out", -2000), ("float", 100_000)]
    assert entries[0].reference_type == "cash_movement" and entries[0].reference_id == cm.id
    audit = db.execute(select(AuditLog).where(AuditLog.action == "cash.paid_out")).scalar_one()
    assert audit.approved_by == sue.id and audit.till_id is not None
    assert client.get("/api/shifts/current").json()["expected_minor"] == 98_000


def test_supervisor_needs_no_approval_and_input_validation(client, db, clock):
    store, _, token, _ = setup(db, clock, client)
    _supervisor(db, clock, store)
    c = TestClient(client.app)
    device(c, token)
    sign_in(c, "sue")
    open_shift(c)
    url = "/api/shifts/current/cash-movements"
    ok = {"kind": "paid_in", "amount_minor": 500, "reason": "float top-up"}
    ok["idempotency_key"] = str(uuid4())
    r = c.post(url, json=ok)
    assert r.status_code == 200 and r.json()["approved_by"] is None
    for bad in (
        ok | {"amount_minor": 0},
        ok | {"amount_minor": -5},
        ok | {"amount_minor": 2**53},
        ok | {"reason": "   "},
        ok | {"reason": "x" * 201},
        ok | {"kind": "sale"},
    ):
        assert c.post(url, json=bad).status_code == 422, bad


def test_pickup_reduces_expected_cash(client, db, clock):
    store, _, token, _ = setup(db, clock, client)
    sue = _supervisor(db, clock, store)
    open_shift(client)
    r = client.post(
        "/api/shifts/current/cash-movements",
        json={
            "idempotency_key": str(uuid4()),
            "kind": "pickup",
            "amount_minor": 50_000,
            "reason": "safe drop",
            "approval": {"username": sue.username, "pin": PIN},
        },
    )
    assert r.status_code == 200
    from supermarket.shifts.service import expected_cash

    shift = db.execute(select(Shift)).scalar_one()
    assert expected_cash(db, shift.id) == 50_000
    assert db.execute(select(AuditLog).where(AuditLog.action == "cash.pickup")).scalar_one()


def test_close_variance(client, db, clock):
    store, _, _, _ = setup(db, clock, client)
    sue = _supervisor(db, clock, store)
    open_shift(client, 100_000)
    appr = {"username": sue.username, "pin": PIN}
    url = "/api/shifts/current/cash-movements"
    r = client.post(
        url,
        json={"kind": "paid_in", "amount_minor": 5000, "reason": "change", "approval": appr}
        | {"idempotency_key": str(uuid4())},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        url,
        json={"kind": "pickup", "amount_minor": 50_000, "reason": "drop", "approval": appr}
        | {"idempotency_key": str(uuid4())},
    )
    assert r.status_code == 200
    # 54,750 = 1x50000 + 4x1000 + 1x500 + 1x250
    r = client.post(
        "/api/shifts/current/close",
        json={"counts": {"50000": 1, "1000": 4, "500": 1, "250": 1}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["counted_minor"], body["expected_minor"], body["variance_minor"]) == (
        54_750,
        55_000,
        -250,
    )
    shift = db.execute(select(Shift)).scalar_one()
    assert shift.closed_at is not None and shift.closing_counts["1000"] == 4
    assert db.execute(select(AuditLog).where(AuditLog.action == "shift.close")).scalar_one()
    assert client.get("/api/shifts/current").json() is None
    # closed shift: no further selling/movement
    r = client.post(
        url,
        json={"kind": "paid_in", "amount_minor": 1, "reason": "x", "approval": appr}
        | {"idempotency_key": str(uuid4())},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_shift"


def test_close_unknown_denomination_422(client, db, clock):
    setup(db, clock, client)
    open_shift(client)
    r = client.post("/api/shifts/current/close", json={"counts": {"7": 1}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_denomination"
    r = client.post("/api/shifts/current/close", json={"counts": {"250": -1}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "negative_count"
    assert db.execute(select(Shift)).scalar_one().closed_at is None


def test_close_by_amount_without_denominations(client, db, clock):
    setup(db, clock, client, denominations=[])
    open_shift(client, 10_000)
    r = client.post("/api/shifts/current/close", json={"counted_minor": 9_700})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["counted_minor"], body["expected_minor"], body["variance_minor"]) == (
        9_700,
        10_000,
        -300,
    )
    shift = db.execute(select(Shift)).scalar_one()
    assert shift.closed_at is not None and shift.closing_counts is None


def test_close_input_must_be_exactly_one_kind(client, db, clock):
    setup(db, clock, client)
    open_shift(client)
    url = "/api/shifts/current/close"
    for body in ({"counts": {"250": 1}, "counted_minor": 250}, {}):
        r = client.post(url, json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "count_input_invalid"
    for bad in (-1, 2**53):
        r = client.post(url, json={"counted_minor": bad})
        assert r.status_code == 422 and r.json()["error"]["code"] == "amount_invalid"
    assert db.execute(select(Shift)).scalar_one().closed_at is None


def test_close_without_denominations_409(client, db, clock):
    setup(db, clock, client, denominations=[])
    open_shift(client)
    r = client.post("/api/shifts/current/close", json={"counts": {}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "denominations_not_configured"


def test_close_blocked_by_open_basket_hook(client, db, clock, monkeypatch):
    setup(db, clock, client)
    open_shift(client)
    from supermarket.shifts import service

    monkeypatch.setattr(service, "_till_has_open_basket", lambda session, till_id: True)
    r = client.post("/api/shifts/current/close", json={"counts": {}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "basket_open"


def test_no_shift_conflicts(client, db, clock):
    setup(db, clock, client)
    r = client.post("/api/shifts/current/close", json={"counts": {}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_shift"


def test_cash_movements_insert_only_for_sm_app(client, db, clock):
    setup(db, clock, client)
    open_shift(client)
    shift = db.execute(select(Shift)).scalar_one()
    for table in ("cash_movements", "drawer_entries"):
        for stmt in (f"UPDATE {table} SET created_at = now()", f"DELETE FROM {table}"):
            with pytest.raises(ProgrammingError):
                with db.begin_nested():
                    db.execute(text(stmt))
    assert shift.id is not None


def test_business_day_of_shift(client, db, clock):
    setup(db, clock, client)  # 2026-12-18 10:00Z = 13:00 Baghdad
    open_shift(client)
    shift = db.execute(select(Shift)).scalar_one()
    assert str(shift.business_day) == "2026-12-18"
    assert isinstance(shift.opened_at, datetime)


def test_other_user_cannot_sell_on_open_shift(client, db, clock):
    from supermarket.auth.deps import require_till  # noqa: F401
    from supermarket.shifts.service import require_own_shift

    store, _, token, cashier = setup(db, clock, client)
    ctx_c = _ctx_for(client, db, clock, cashier)
    with pytest.raises(Exception) as exc:
        require_own_shift(ctx_c)
    assert exc.value.code == "no_shift"
    open_shift(client)
    assert require_own_shift(ctx_c).user_id == cashier.id
    bob = make_pin_user(db, clock, store, role_code="cashier", username="bob")
    with pytest.raises(Exception) as exc:
        require_own_shift(_ctx_for(client, db, clock, bob))
    assert exc.value.code == "shift_not_yours" and exc.value.status == 409


def _ctx_for(client, db, clock, user):
    from supermarket.checkout.tills_models import Till
    from supermarket.core.context import Actor, Ctx

    till = db.execute(select(Till)).scalars().first()
    return Ctx(
        session=db,
        clock=clock,
        actor=Actor(user.id, user.username, "till"),
        store_id=user.store_id,
        permissions=frozenset({"till.sell"}),
        till_id=till.id,
    )


def test_requires_till_session(client_as):
    c = client_as("manager")
    assert c.get("/api/shifts/current").status_code == 403


def test_locked_sale_waits_for_close_then_gets_no_shift(app_engine, owner_engine, clock):
    import threading

    from factories import purge_store
    from sqlalchemy import func
    from sqlalchemy.orm import Session

    from supermarket.core.context import Actor, Ctx
    from supermarket.shifts.service import (
        add_drawer_entry,
        close_shift,
        open_shift,
        require_own_shift,
    )

    store_id = None
    try:
        with Session(app_engine) as setup:
            store = make_store(setup, clock, code="SHLK")
            store_id = store.id
            update_checkout_settings(
                system_ctx(setup, clock, store.id), CheckoutSettingsPatch(denominations=[100])
            )
            till, _ = make_till(setup, clock, store)
            user = make_pin_user(setup, clock, store, role_code="cashier", username="lk")
            setup.commit()

            def ctx_for(session):
                return Ctx(
                    session=session,
                    clock=clock,
                    actor=Actor(user.id, "lk", "till"),
                    store_id=store.id,
                    permissions=frozenset({"till.sell"}),
                    till_id=till.id,
                )

            open_shift(ctx_for(setup), opening_float_minor=1000, counts=None)
            setup.commit()
            with Session(app_engine) as closer, Session(app_engine) as seller:
                closer_ctx = ctx_for(closer)
                require_own_shift(closer_ctx, lock=True)  # the close holds the lock
                box: dict = {}

                def sale():
                    try:
                        sctx = ctx_for(seller)
                        shift = require_own_shift(sctx, lock=True)
                        add_drawer_entry(sctx, shift, kind="sale", amount_minor=500)
                        seller.commit()
                    except Exception as exc:  # noqa: BLE001
                        box["error"] = exc
                        seller.rollback()

                t = threading.Thread(target=sale, daemon=True)
                t.start()
                t.join(1)
                assert t.is_alive(), "the sale should be waiting on the shift lock"
                close_shift(closer_ctx, counts={100: 10})
                closer.commit()
                t.join(10)
                assert not t.is_alive()
                assert box["error"].code == "no_shift"
            with Session(app_engine) as check:
                kinds = check.execute(select(DrawerEntry.kind)).scalars().all()
                assert kinds == ["float"]
                assert check.execute(select(func.count()).select_from(Shift)).scalar_one() == 1
    finally:
        purge_store(owner_engine, store_id)
