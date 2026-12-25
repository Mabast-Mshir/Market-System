import json
from datetime import timedelta

import pytest
from factories import (
    device,
    make_pin_user,
    make_store,
    make_till,
    make_user,
    pin_login,
    system_ctx,
    without_ids,
)
from fastapi import Depends
from sqlalchemy import select

from supermarket.audit.models import AuditLog
from supermarket.auth import service as auth
from supermarket.auth.deps import require_till
from supermarket.auth.models import RolePermission, User, UserSession
from supermarket.auth.permissions import TILL_SESSION_PERMISSIONS, Permission
from supermarket.checkout import tills_service
from supermarket.core.errors import PermissionDenied, ValidationFailed

PIN = "4821"
BAD = "9999"
POLL = {"X-Background-Poll": "1"}


def setup_till(db, clock, client, role="cashier", username="amal"):
    store = _store(db) or make_store(db, clock)
    till, token = make_till(db, clock, store)
    user = make_pin_user(db, clock, store, role_code=role, username=username)
    device(client, token)
    return store, till, token, user


def test_pin_login_requires_registered_till(client, db, clock):
    store = make_store(db, clock)
    till, token = make_till(db, clock, store)
    make_pin_user(db, clock, store, role_code="cashier", username="amal")
    r = pin_login(client, "amal")
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_a_till"
    device(client, token)
    tills_service.update_till(system_ctx(db, clock, store.id), till.id, is_active=False)
    r = pin_login(client, "amal")
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_a_till"
    device(client, "not-a-real-token")
    assert pin_login(client, "amal").json()["error"]["code"] == "not_a_till"


def test_pin_login_success_creates_till_session(client, db, clock):
    store, till, _, user = setup_till(db, clock, client)
    user.failed_login_count = 3
    db.flush()
    r = pin_login(client, "AMAL")
    assert r.status_code == 200
    body = r.json()
    assert body["username"] == "amal"
    assert body["till"] == {"id": str(till.id), "code": "T1", "name": "Till T1"}
    assert "sm_session=" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    row = db.execute(select(UserSession)).scalars().one()
    assert row.till_id == till.id
    db.refresh(user)
    assert user.failed_login_count == 0
    assert client.get("/api/auth/me").json()["till"]["code"] == "T1"


def test_backoffice_me_has_null_till(client_as):
    assert client_as("manager").get("/api/auth/me").json()["till"] is None


def test_pin_login_wrong_pin_locks_after_max_failures(client, db, clock):
    _, _, _, user = setup_till(db, clock, client)
    for _ in range(5):
        r = pin_login(client, "amal", BAD)
        assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"
    db.refresh(user)
    assert user.failed_login_count == 5
    assert user.locked_until == clock.now() + timedelta(minutes=15)
    assert pin_login(client, "amal").status_code == 401  # right PIN, but locked
    assert db.execute(select(AuditLog).where(AuditLog.action == "auth.account_locked")).scalar()
    clock.advance(timedelta(minutes=15))
    assert pin_login(client, "amal").status_code == 200


def test_pin_and_password_failures_share_one_counter(client, db, clock):
    _, _, _, user = setup_till(db, clock, client)
    for _ in range(2):
        pin_login(client, "amal", BAD)
    client.post("/api/auth/login", json={"username": "amal", "password": "wrong-wrong-wrong"})
    db.refresh(user)
    assert user.failed_login_count == 3


def test_user_without_pin_fails_like_wrong_pin(client, db, clock, monkeypatch):
    store, _, _, user = setup_till(db, clock, client)
    make_user(db, clock, store, role_code="cashier", username="nopin")
    calls: list[str] = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda h, p: calls.append(p) or real(h, p))
    wrong = pin_login(client, "amal", BAD)
    nopin = pin_login(client, "nopin", PIN)
    ghost = pin_login(client, "ghost", PIN)
    assert wrong.status_code == nopin.status_code == ghost.status_code == 401
    assert wrong.json() == nopin.json() == ghost.json()
    assert len(calls) == 3  # exactly one Argon2 verify each, dummy hash where needed
    nopin_user = db.execute(select(User).where(User.username == "nopin")).scalar_one()
    assert nopin_user.failed_login_count == 1  # counted like a wrong PIN


def test_pin_login_user_from_other_store_refused(client, db, clock):
    _, _, _, _ = setup_till(db, clock, client)
    other = make_store(db, clock, code="OTH", name="Other")
    make_pin_user(db, clock, other, role_code="cashier", username="zed")
    r = pin_login(client, "zed")
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"  # M6
    assert db.execute(select(UserSession)).first() is None


def test_pin_login_user_without_till_sell_refused(client, db, clock):
    store, _, _, _ = setup_till(db, clock, client)
    make_pin_user(db, clock, store, role_code="stock_clerk", username="sam")
    r = pin_login(client, "sam")
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"  # M6


def test_inactive_user_cannot_pin_login(client, db, clock):
    _, _, _, user = setup_till(db, clock, client)
    user.is_active = False
    db.flush()
    assert pin_login(client, "amal").status_code == 401


def test_till_session_unusable_without_till_cookie(client, db, clock):
    _, _, token, _ = setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    seen = db.execute(select(UserSession.last_seen_at)).scalar_one()
    clock.advance(timedelta(minutes=2))
    client.cookies.delete("sm_till", path="/api")
    assert client.get("/api/auth/me").status_code == 401
    # a refused request must not slide the session
    assert db.execute(select(UserSession.last_seen_at)).scalar_one() == seen
    device(client, "someone-elses-token")
    assert client.get("/api/auth/me").status_code == 401
    device(client, token)
    assert client.get("/api/auth/me").status_code == 200


def test_till_session_refused_on_a_different_tills_device(client, db, clock):
    store, _, _, _ = setup_till(db, clock, client)
    _, other_token = make_till(db, clock, store, code="T2")
    assert pin_login(client, "amal").status_code == 200
    device(client, other_token)
    assert client.get("/api/auth/me").status_code == 401


def test_till_session_idle_expiry_uses_till_setting(client, db, clock):
    setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    clock.advance(timedelta(minutes=4))
    assert client.get("/api/auth/me").status_code == 200  # slides
    clock.advance(timedelta(minutes=6))
    assert client.get("/api/auth/me").status_code == 401


def test_backoffice_session_keeps_the_long_idle_limit(client_as, clock):
    c = client_as("manager")
    clock.advance(timedelta(minutes=6))
    assert c.get("/api/auth/me").status_code == 200


def test_till_session_background_poll_does_not_slide(client, db, clock):
    setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    clock.advance(timedelta(minutes=3))
    assert client.get("/api/auth/me", headers=POLL).status_code == 200
    clock.advance(timedelta(minutes=3))
    assert client.get("/api/auth/me", headers=POLL).status_code == 401


def test_till_session_absolute_limit_unchanged(client, db, clock):
    setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    for _ in range(12 * 60 // 4):
        clock.advance(timedelta(minutes=4))
        client.get("/api/auth/me")
    clock.advance(timedelta(minutes=2))
    assert client.get("/api/auth/me").status_code == 401


def test_deactivating_till_revokes_its_sessions(client, db, clock):
    store, till, _, _ = setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    tills_service.update_till(system_ctx(db, clock, store.id), till.id, is_active=False)
    row = db.execute(select(UserSession).where(UserSession.till_id == till.id)).scalar_one()
    assert row.revoked_at == clock.now()


def test_deactivating_till_leaves_other_sessions_alone(client_as, client, db, clock):
    admin = client_as("admin")
    store, till, _, _ = setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    r = admin.patch(f"/api/tills/{till.id}", json={"is_active": False})
    assert r.status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    assert admin.get("/api/auth/me").status_code == 200
    assert (
        db.execute(
            select(UserSession).where(
                UserSession.till_id.is_(None), UserSession.revoked_at.is_not(None)
            )
        ).first()
        is None
    )


@pytest.fixture
def probe(client):
    sell = Depends(require_till(Permission.TILL_SELL), scope="function")

    @client.app.get("/api/_till_probe")
    def till_probe(ctx=sell) -> dict:
        return {"till_id": str(ctx.till_id), "source": ctx.actor.source}

    return client


def test_require_till_refuses_backoffice_session(probe, db, clock):
    store = make_store(db, clock)
    user = make_user(db, clock, store, role_code="manager")
    probe.post(
        "/api/auth/login", json={"username": user.username, "password": "correct horse battery"}
    )
    r = probe.get("/api/_till_probe")
    assert r.status_code == 403 and r.json()["error"]["code"] == "till_required"


def test_require_till_accepts_till_session_with_till_ctx(probe, db, clock):
    _, till, _, _ = setup_till(db, clock, probe)
    pin_login(probe, "amal")
    r = probe.get("/api/_till_probe")
    assert r.status_code == 200
    assert r.json() == {"till_id": str(till.id), "source": "till"}


def test_require_till_still_checks_permissions(probe, db, clock):
    store = make_store(db, clock)
    _, token = make_till(db, clock, store)
    make_pin_user(db, clock, store, role_code="cashier", username="amal")
    device(probe, token)
    pin_login(probe, "amal")
    sell_only = Depends(require_till(Permission.TILL_NO_SALE), scope="function")

    @probe.app.get("/api/_till_probe2")
    def p2(ctx=sell_only) -> dict:
        return {}

    r = probe.get("/api/_till_probe2")
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


# --- setting PINs ---------------------------------------------------------------------


def test_set_pin_validation_and_r30(db, clock):
    store = make_store(db, clock)
    target = make_user(db, clock, store, role_code="cashier")
    admin_ctx = system_ctx(db, clock, store.id)
    for bad in ("", "123", "123456789", "12a4", "12 4", "１２３４", "-1234", "1234\n"):
        with pytest.raises(ValidationFailed) as e:
            auth.set_pin(admin_ctx, target.id, bad)
        assert e.value.code == "pin_invalid"
    auth.set_pin(admin_ctx, target.id, "1234")
    auth.set_pin(admin_ctx, target.id, "12345678")
    assert target.pin_hash is not None and target.pin_hash.startswith("$argon2id$")
    # R30: a signed-in actor cannot touch a more powerful account
    sup = make_user(db, clock, store, role_code="supervisor")
    boss = make_user(db, clock, store, role_code="manager")
    db.add(RolePermission(role_code="supervisor", permission="users.manage"))
    db.flush()
    from supermarket.core.context import Actor, Ctx

    ctx = Ctx(
        session=db,
        clock=clock,
        actor=Actor(sup.id, sup.username, "backoffice"),
        store_id=store.id,
        permissions=auth.permissions_for_role(db, "supervisor"),
    )
    with pytest.raises(PermissionDenied) as e:
        auth.set_pin(ctx, boss.id, "1234")
    assert e.value.code == "role_not_assignable"
    auth.set_pin(ctx, target.id, "5678")  # a cashier is fine


def test_set_pin_r30_binds_till_sourced_actors(db, clock):
    from supermarket.core.context import Actor, Ctx

    store = make_store(db, clock)
    sup = make_user(db, clock, store, role_code="supervisor")
    boss = make_user(db, clock, store, role_code="manager")
    db.add(RolePermission(role_code="supervisor", permission="users.manage"))
    db.flush()
    ctx = Ctx(
        session=db,
        clock=clock,
        actor=Actor(sup.id, sup.username, "till"),
        store_id=store.id,
        permissions=auth.permissions_for_role(db, "supervisor"),
    )
    with pytest.raises(PermissionDenied) as e:
        auth.set_pin(ctx, boss.id, "1234")
    assert e.value.code == "role_not_assignable"


def test_till_session_cannot_reach_back_office_api(client, db, clock):
    store, _, _, _ = setup_till(db, clock, client)
    make_pin_user(db, clock, store, role_code="admin", username="root")
    target = make_user(db, clock, store, role_code="cashier")
    assert pin_login(client, "root").status_code == 200
    me = client.get("/api/auth/me").json()
    assert set(me["permissions"]) == {str(p) for p in TILL_SESSION_PERMISSIONS}
    assert "users.manage" not in me["permissions"]
    for r in (
        client.put(f"/api/users/{target.id}/pin", json={"pin": "1234"}),
        client.get("/api/users"),
        client.post(f"/api/users/{target.id}/password", json={"new_password": "x" * 12}),
        client.get("/api/roles"),
        client.put("/api/roles/cashier/permissions", json={"permissions": []}),
        client.get("/api/tills"),
    ):
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


def test_till_session_keeps_till_and_catalogue_permissions(probe, db, clock):
    _, _, _, _ = setup_till(db, clock, probe)
    pin_login(probe, "amal")
    assert probe.get("/api/_till_probe").status_code == 200
    assert "catalogue.view" in probe.get("/api/auth/me").json()["permissions"]
    assert probe.get("/api/products").status_code in (200, 404)


def test_login_routes_declare_a_response_model(client):
    spec = client.get("/openapi.json").json()["paths"]
    for path in ("/api/till/login", "/api/auth/login"):
        schema = spec[path]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/MeOut"}


def test_set_pin_route(client_as, db, clock):
    admin = client_as("admin")
    cashier = make_user(db, clock, _store(db), role_code="cashier")
    assert admin.put(f"/api/users/{cashier.id}/pin", json={"pin": "1234"}).status_code == 204
    r = admin.put(f"/api/users/{cashier.id}/pin", json={"pin": "12"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "pin_invalid"
    plain = client_as("cashier")
    assert plain.put(f"/api/users/{cashier.id}/pin", json={"pin": "1234"}).status_code == 403
    ghost = "00000000-0000-0000-0000-000000000000"
    assert admin.put(f"/api/users/{ghost}/pin", json={"pin": "1234"}).status_code == 404


def _store(db):
    from supermarket.stores.models import Store

    return db.execute(select(Store)).scalars().first()


def test_set_pin_audit_has_no_pin(db, clock):
    store = make_store(db, clock)
    target = make_user(db, clock, store, role_code="cashier")
    auth.set_pin(system_ctx(db, clock, store.id), target.id, "7351")
    row = db.execute(select(AuditLog).where(AuditLog.action == "user.set_pin")).scalars().one()
    assert row.entity_id == str(target.id)
    dumped = json.dumps([row.before, row.after, row.reason, row.entity_id, row.actor_label])
    assert "7351" not in without_ids(dumped) and target.pin_hash not in dumped


def test_set_pin_revokes_the_users_sessions_and_audits_the_count(client, db, clock):
    """I5: like reset_password, a new PIN ends every session the user has (till or not)."""
    store, _, _, user = setup_till(db, clock, client)
    assert pin_login(client, "amal").status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    auth.set_pin(system_ctx(db, clock, store.id), user.id, "7351")
    assert client.get("/api/auth/me").status_code == 401
    rows = db.execute(select(UserSession).where(UserSession.user_id == user.id)).scalars().all()
    assert rows and all(r.revoked_at is not None for r in rows)
    row = (
        db.execute(
            select(AuditLog)
            .where(AuditLog.action == "user.set_pin")
            .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        )
        .scalars()
        .first()
    )
    assert row.after == {"has_pin": True, "sessions_revoked": 1}


def test_till_login_returns_only_till_session_permissions(client, db, clock):
    """M5: the PIN login body lists what the till session can do, not the whole role."""
    setup_till(db, clock, client, role="admin", username="ada")
    r = pin_login(client, "ada")
    assert r.status_code == 200, r.text
    allowed = {str(p) for p in TILL_SESSION_PERMISSIONS}
    assert set(r.json()["permissions"]) <= allowed
    assert "users.manage" not in r.json()["permissions"]
    assert set(r.json()["permissions"]) == set(client.get("/api/auth/me").json()["permissions"])


def test_till_not_allowed_answers_like_bad_credentials_but_is_recorded(client, db, clock):
    """M6: a right PIN for an account that may not use this till looks like a wrong one."""
    store, *_ = setup_till(db, clock, client)
    make_pin_user(db, clock, store, role_code="stock_clerk", username="sam")
    wrong = pin_login(client, "amal", BAD)
    refused = pin_login(client, "sam")
    assert refused.status_code == wrong.status_code == 401
    assert refused.json() == wrong.json()
    other = make_store(db, clock, code="OTH", name="Other")
    make_pin_user(db, clock, other, role_code="cashier", username="zed")
    assert pin_login(client, "zed").json() == wrong.json()
    rows = (
        db.execute(select(AuditLog).where(AuditLog.action == "auth.till_login_refused"))
        .scalars()
        .all()
    )
    assert sorted(r.reason for r in rows) == ["till_not_allowed", "till_not_allowed"]
    assert db.execute(select(UserSession)).first() is None


def test_till_not_allowed_counts_toward_lockout_like_a_wrong_pin(client, db, clock):
    """A right PIN that may not use this till must move the lockout counter exactly like a
    wrong one, or the lockout tells an attacker which guess was right."""
    store, *_ = setup_till(db, clock, client)
    sam = make_pin_user(db, clock, store, role_code="stock_clerk", username="sam")
    pin_login(client, "sam", BAD)
    db.expire_all()
    after_wrong = db.get(type(sam), sam.id).failed_login_count
    pin_login(client, "sam")
    db.expire_all()
    assert db.get(type(sam), sam.id).failed_login_count == after_wrong + 1
