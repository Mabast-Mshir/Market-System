from datetime import timedelta

import pytest
from factories import assert_purged, make_store, make_user
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from supermarket.audit.models import AuditLog
from supermarket.auth import service
from supermarket.auth.models import RolePermission, User
from supermarket.auth.permissions import ADMIN_PERMISSIONS, Permission
from supermarket.stores.models import Store

PW = "correct horse battery"


def fresh_client(client: TestClient) -> TestClient:
    return TestClient(client.app)


def user_row(db, username) -> User:
    return db.execute(select(User).where(User.username == username)).scalar_one()


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


def test_manager_cannot_list_users(client_as):
    err(client_as("manager").get("/api/users"), 403, "forbidden")


def test_manager_cannot_manage_roles(client_as):
    c = client_as("manager")
    err(c.get("/api/roles"), 403, "forbidden")
    err(c.get("/api/permissions"), 403, "forbidden")


def test_admin_creates_user_and_it_can_log_in(client_as, client):
    admin = client_as("admin")
    r = admin.post(
        "/api/users",
        json={
            "username": "Newbie",
            "display_name": "New B",
            "password": PW,
            "role_code": "cashier",
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["username"] == "newbie" and body["role"] == "cashier"
    assert body["is_active"] is True and body["locked"] is False
    assert "password_hash" not in body
    login = fresh_client(client).post(
        "/api/auth/login", json={"username": "newbie", "password": PW}
    )
    assert login.status_code == 200
    listed = {u["username"] for u in admin.get("/api/users").json()}
    assert "newbie" in listed


@pytest.mark.parametrize("dropped", [str(p) for p in Permission])
def test_admin_role_permission_set_is_immutable(client_as, db, dropped):
    # R37b: removing ANY permission from admin is refused (it could never be given back)
    admin = client_as("admin")
    keep = sorted(ADMIN_PERMISSIONS - {dropped})
    body = err(admin.put("/api/roles/admin/permissions", json={"permissions": keep}), 403,
               "admin_role_protected")  # fmt: skip
    assert body["details"] == {"permissions": [dropped]}
    roles = {r["code"]: r for r in admin.get("/api/roles").json()}
    assert sorted(roles["admin"]["permissions"]) == sorted(ADMIN_PERMISSIONS)


def test_admin_role_same_set_is_a_no_op(client_as, db):
    admin = client_as("admin")
    everything = admin.get("/api/permissions").json()
    r = admin.put("/api/roles/admin/permissions", json={"permissions": everything})
    assert r.status_code == 200, r.text
    assert not db.execute(
        select(AuditLog).where(AuditLog.action == "role.permissions_changed")
    ).first()


def test_admin_role_protected_for_cli_context_too(db, clock):
    from factories import system_ctx

    from supermarket.core.errors import PermissionDenied

    store = make_store(db, clock, code="ADMPROT")
    with pytest.raises(PermissionDenied) as exc:
        service.set_role_permissions(system_ctx(db, clock, store.id), "admin", ["catalogue.view"])
    assert exc.value.code == "admin_role_protected"


def test_cannot_deactivate_last_admin(client_as, db):
    admin = client_as("admin")
    only_admin = db.execute(select(User).where(User.role_code == "admin")).scalar_one()
    # Give managers user administration, then let a manager try to remove the only admin.
    perms = [*admin.get("/api/roles").json()[0]["permissions"], "users.manage"]
    assert (
        admin.put("/api/roles/manager/permissions", json={"permissions": perms}).status_code == 200
    )
    manager = client_as("manager")
    r = manager.patch(f"/api/users/{only_admin.id}", json={"is_active": False})
    err(r, 422, "last_admin")
    r = manager.patch(f"/api/users/{only_admin.id}", json={"role_code": "cashier"})
    err(r, 422, "last_admin")
    assert db.get(User, only_admin.id).is_active is True


def test_second_admin_can_be_deactivated(client_as, db, clock):
    admin = client_as("admin")
    store = db.execute(select(Store)).scalars().first()
    other = make_user(db, clock, store, role_code="admin")
    r = admin.patch(f"/api/users/{other.id}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False


def test_cannot_deactivate_self(client_as, db):
    admin = client_as("admin")
    me = admin.get("/api/auth/me").json()["id"]
    err(admin.patch(f"/api/users/{me}", json={"is_active": False}), 422, "cannot_deactivate_self")


def test_unknown_permission_rejected(client_as):
    admin = client_as("admin")
    r = admin.put(
        "/api/roles/cashier/permissions", json={"permissions": ["catalogue.view", "nope"]}
    )
    err(r, 422, "unknown_permission")
    assert r.json()["error"]["details"] == {"permissions": ["nope"]}


def test_permission_change_takes_effect_on_next_request(client_as):
    admin = client_as("admin")
    cashier = client_as("cashier")
    assert cashier.get("/api/auth/me").status_code == 200
    r = admin.put("/api/roles/cashier/permissions", json={"permissions": []})
    assert r.status_code == 200 and r.json()["permissions"] == []
    # the cashier role no longer holds catalogue.view
    assert cashier.get("/api/auth/me").json()["permissions"] == []
    admin.put("/api/roles/cashier/permissions", json={"permissions": ["catalogue.view"]})
    assert cashier.get("/api/auth/me").json()["permissions"] == ["catalogue.view"]


def test_permission_removal_gets_403_on_guarded_route(client_as):
    admin = client_as("admin")
    manager = client_as("manager")
    assert manager.get("/api/_needs_prices").status_code == 200
    everything = [
        p for p in manager.get("/api/auth/me").json()["permissions"] if p != "prices.edit"
    ]
    admin.put("/api/roles/manager/permissions", json={"permissions": everything})
    err(manager.get("/api/_needs_prices"), 403, "forbidden")


def test_password_reset_revokes_sessions(client_as, client, db):
    admin = client_as("admin")
    target = client_as("manager")
    me = target.get("/api/auth/me").json()
    r = admin.post(f"/api/users/{me['id']}/password", json={"new_password": "brand new passphrase"})
    assert r.status_code == 204
    err(target.get("/api/auth/me"), 401, "not_authenticated")
    login = fresh_client(client).post(
        "/api/auth/login", json={"username": me["username"], "password": "brand new passphrase"}
    )
    assert login.status_code == 200
    old = fresh_client(client).post(
        "/api/auth/login", json={"username": me["username"], "password": PW}
    )
    assert old.status_code == 401


def test_password_reset_rejects_weak_password_and_audits_without_hash(client_as, db):
    admin = client_as("admin")
    target = client_as("manager").get("/api/auth/me").json()
    weak = admin.post(f"/api/users/{target['id']}/password", json={"new_password": "short"})
    assert weak.status_code == 422
    ok = admin.post(
        f"/api/users/{target['id']}/password", json={"new_password": "another good passphrase"}
    )
    assert ok.status_code == 204
    entry = db.execute(
        select(AuditLog).where(AuditLog.action == "user.password_reset")
    ).scalar_one()
    assert entry.entity_id == target["id"]
    assert "hash" not in str(entry.before) + str(entry.after)
    assert "another good passphrase" not in str(entry.after)


def test_deactivation_revokes_sessions(client_as):
    admin = client_as("admin")
    target = client_as("manager")
    me = target.get("/api/auth/me").json()
    assert admin.patch(f"/api/users/{me['id']}", json={"is_active": False}).status_code == 200
    err(target.get("/api/auth/me"), 401, "not_authenticated")


def test_unlock_clears_lockout(client_as, client, db, clock):
    store = make_store(db, clock)
    victim = make_user(db, clock, store, username="victim", role_code="cashier")
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "victim", "password": "wrong-wrong-wrong"})
    admin = client_as("admin")
    row = next(u for u in admin.get("/api/users").json() if u["username"] == "victim")
    assert row["locked"] is True
    r = admin.patch(f"/api/users/{victim.id}", json={"unlock": True})
    assert r.status_code == 200 and r.json()["locked"] is False
    db.refresh(victim)
    assert victim.locked_until is None and victim.failed_login_count == 0
    ok = fresh_client(client).post("/api/auth/login", json={"username": "victim", "password": PW})
    assert ok.status_code == 200


def test_user_update_audited_with_before_after_and_no_hashes(client_as, db):
    admin = client_as("admin")
    target = client_as("cashier").get("/api/auth/me").json()
    r = admin.patch(
        f"/api/users/{target['id']}", json={"role_code": "supervisor", "display_name": "Renamed"}
    )
    assert r.status_code == 200 and r.json()["role"] == "supervisor"
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.updated")).scalar_one()
    assert entry.before["role_code"] == "cashier" and entry.after["role_code"] == "supervisor"
    assert entry.after["display_name"] == "Renamed"
    assert "hash" not in str(entry.before) + str(entry.after)


def test_unknown_role_and_user(client_as):
    admin = client_as("admin")
    me = admin.get("/api/auth/me").json()["id"]
    err(admin.patch(f"/api/users/{me}", json={"role_code": "wizard"}), 422, "unknown_role")
    err(
        admin.patch("/api/users/00000000-0000-7000-8000-000000000000", json={"is_active": True}),
        404,
        "user_not_found",
    )
    err(admin.put("/api/roles/ghost/permissions", json={"permissions": []}), 404, "role_not_found")


def test_role_change_audited_with_before_after(client_as, db):
    admin = client_as("admin")
    admin.put(
        "/api/roles/cashier/permissions", json={"permissions": ["catalogue.view", "stock.view"]}
    )
    entry = db.execute(
        select(AuditLog).where(AuditLog.action == "role.permissions_changed")
    ).scalar_one()
    assert entry.entity_id == "cashier"
    assert entry.before == {"permissions": ["catalogue.view", "customers.enrol", "till.sell"]}
    assert entry.after == {"permissions": ["catalogue.view", "stock.view"]}
    rows = db.execute(
        select(RolePermission.permission).where(RolePermission.role_code == "cashier")
    )
    assert sorted(rows.scalars()) == ["catalogue.view", "stock.view"]


def test_list_roles_and_permissions(client_as):
    admin = client_as("admin")
    roles = {r["code"]: r for r in admin.get("/api/roles").json()}
    assert set(roles) == {"cashier", "supervisor", "stock_clerk", "manager", "admin"}
    assert roles["cashier"]["permissions"] == ["catalogue.view", "customers.enrol", "till.sell"]
    assert sorted(admin.get("/api/permissions").json()) == sorted(str(p) for p in Permission)


def test_revoke_user_sessions_only_touches_that_users_live_sessions(client, db, clock):
    store = make_store(db, clock)
    a = make_user(db, clock, store, username="alice")
    b = make_user(db, clock, store, username="bob")
    a1, a2, b1 = (fresh_client(client) for _ in range(3))
    for c, name in ((a1, "alice"), (a2, "alice"), (b1, "bob")):
        assert c.post("/api/auth/login", json={"username": name, "password": PW}).status_code == 200
    # one alice session already revoked earlier: must not be counted again
    a2.post("/api/auth/logout")
    assert service.revoke_user_sessions(db, clock, a.id) == 1
    err(a1.get("/api/auth/me"), 401, "not_authenticated")
    assert b1.get("/api/auth/me").status_code == 200
    assert service.revoke_user_sessions(db, clock, a.id) == 0
    assert service.revoke_user_sessions(db, clock, b.id) == 1
    err(b1.get("/api/auth/me"), 401, "not_authenticated")


def test_create_user_cli(db, clock, settings, monkeypatch):
    import supermarket.cli as cli

    class SharedSession:  # run the command inside the test's rolled-back transaction
        def __init__(self, _engine):
            pass

        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(cli, "Session", SharedSession)
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("SUPERMARKET_OWNER_DATABASE_URL", settings.owner_database_url)
    monkeypatch.setenv("SUPERMARKET_NEW_USER_PASSWORD", PW)
    args = ["create-user", "--username", "clitest", "--display-name", "CLI", "--role", "cashier"]
    runner = CliRunner()
    no_store = runner.invoke(cli.app, args)
    assert no_store.exit_code == 1 and "not_initialised" in no_store.output
    make_store(db, clock)
    ok = runner.invoke(cli.app, args)
    assert ok.exit_code == 0, ok.output
    assert PW not in ok.output
    assert user_row(db, "clitest").role_code == "cashier"
    created = db.execute(select(AuditLog).where(AuditLog.action == "user.created")).scalar_one()
    assert created.source == "cli"
    bad = runner.invoke(cli.app, [*args[:-1], "wizard"])
    assert bad.exit_code == 1 and "unknown_role" in bad.output
    flag = runner.invoke(cli.app, [*args, "--password", "x"])
    assert flag.exit_code != 0 and "No such option" in flag.output


def test_concurrent_admin_removals_leave_one_admin(app_engine, owner_engine, clock):
    """Two admins deactivate each other at once: the second must see last_admin."""
    import threading
    import time

    from sqlalchemy.orm import Session

    from supermarket.core.context import Actor, Ctx
    from supermarket.core.errors import ValidationFailed

    ids: dict = {}
    with Session(app_engine) as setup:
        store = make_store(setup, clock, code="CONC")
        a = make_user(setup, clock, store, role_code="admin", username="conc-a")
        b = make_user(setup, clock, store, role_code="admin", username="conc-b")
        ids.update(store=store.id, a=a.id, b=b.id)
        setup.commit()

    def ctx_for(session, actor_id, label):
        return Ctx(
            session=session,
            clock=clock,
            actor=Actor(actor_id, label, "backoffice"),
            store_id=ids["store"],
        )

    outcome: dict = {}

    def second(session):
        try:
            service.update_user(ctx_for(session, ids["b"], "conc-b"), ids["a"], is_active=False)
            session.commit()
            outcome["second"] = "ok"
        except ValidationFailed as exc:
            session.rollback()
            outcome["second"] = exc.code

    try:
        with Session(app_engine) as s1, Session(app_engine) as s2:
            service.update_user(ctx_for(s1, ids["a"], "conc-a"), ids["b"], is_active=False)
            worker = threading.Thread(target=second, args=(s2,))
            worker.start()
            time.sleep(1)  # let the second request reach (and block on) the admin lock
            assert worker.is_alive(), "second request should be waiting on the first"
            s1.commit()
            worker.join(timeout=10)
            assert not worker.is_alive()
        assert outcome["second"] == "last_admin"
        with Session(app_engine) as check:
            active = check.execute(
                select(User.username).where(User.role_code == "admin", User.is_active.is_(True))
            ).scalars()
            assert list(active) == ["conc-a"]
    finally:
        from factories import purge_store

        purge_store(owner_engine, ids.get("store"))
    assert_purged(owner_engine, ids.get("store"))


def test_validation_errors_do_not_echo_passwords(client_as):
    admin = client_as("admin")
    secret = "Sup3r-Secret-Passphrase-123"
    missing_role = admin.post(
        "/api/users", json={"username": "x", "display_name": "X", "password": secret}
    )
    err(missing_role, 422, "invalid_request")
    assert secret not in missing_role.text
    me = admin.get("/api/auth/me").json()["id"]
    malformed = admin.post(f"/api/users/{me}/password", json={"password": secret})
    err(malformed, 422, "invalid_request")
    assert secret not in malformed.text
    assert {"loc", "msg", "type"} <= set(malformed.json()["error"]["details"][0])


def test_login_validation_error_does_not_echo_password(client):
    secret = "Sup3r-Secret-Passphrase-123"
    r = client.post("/api/auth/login", json={"password": secret})
    err(r, 422, "invalid_request")
    assert secret not in r.text


def _grant_users_manage(admin, role):
    perms = admin.get("/api/roles").json()
    current = next(r for r in perms if r["code"] == role)["permissions"]
    assert (
        admin.put(
            f"/api/roles/{role}/permissions", json={"permissions": [*current, "users.manage"]}
        ).status_code
        == 200
    )


def test_users_manage_only_actor_can_list_roles(client_as):
    admin = client_as("admin")
    _grant_users_manage(admin, "manager")
    c = client_as("manager")
    assert c.get("/api/roles").status_code == 200
    err(c.get("/api/permissions"), 403, "forbidden")
    err(c.put("/api/roles/cashier/permissions", json={"permissions": []}), 403, "forbidden")


def test_actor_with_neither_permission_cannot_list_roles(client_as):
    err(client_as("manager").get("/api/roles"), 403, "forbidden")


def test_manager_with_users_manage_cannot_assign_admin(client_as, db, clock):
    admin = client_as("admin")
    _grant_users_manage(admin, "manager")
    manager = client_as("manager")
    me = manager.get("/api/auth/me").json()["id"]
    body = {"username": "sneaky", "display_name": "S", "password": PW, "role_code": "admin"}
    err(manager.post("/api/users", json=body), 403, "role_not_assignable")
    err(manager.patch(f"/api/users/{me}", json={"role_code": "admin"}), 403, "role_not_assignable")
    store = db.execute(select(Store)).scalars().first()
    other = make_user(db, clock, store, role_code="cashier")
    err(
        manager.patch(f"/api/users/{other.id}", json={"role_code": "admin"}),
        403,
        "role_not_assignable",
    )
    assert db.execute(select(User).where(User.username == "sneaky")).first() is None
    assert user_row(db, other.username).role_code == "cashier"


def test_equal_or_smaller_roles_are_assignable_and_admin_can_assign_admin(client_as, db, clock):
    admin = client_as("admin")
    _grant_users_manage(admin, "manager")
    manager = client_as("manager")
    for role in ("manager", "cashier", "stock_clerk"):
        r = manager.post(
            "/api/users",
            json={"username": f"u-{role}", "display_name": "X", "password": PW, "role_code": role},
        )
        assert r.status_code == 201, r.text
    store = db.execute(select(Store)).scalars().first()
    target = make_user(db, clock, store, role_code="cashier")
    assert (
        manager.patch(f"/api/users/{target.id}", json={"role_code": "supervisor"}).status_code
        == 200
    )
    r = admin.post(
        "/api/users",
        json={"username": "boss", "display_name": "B", "password": PW, "role_code": "admin"},
    )
    assert r.status_code == 201, r.text
    assert admin.patch(f"/api/users/{target.id}", json={"role_code": "admin"}).status_code == 200


def _audit_count(db) -> int:
    return len(db.execute(select(AuditLog)).scalars().all())


def test_manager_with_users_manage_cannot_touch_an_admin_account(client_as, db, clock):
    admin = client_as("admin")
    _grant_users_manage(admin, "manager")
    manager = client_as("manager")
    store = db.execute(select(Store)).scalars().first()
    target = make_user(db, clock, store, role_code="admin")
    target.locked_until = clock.now() + timedelta(hours=1)
    target.failed_login_count = 5
    db.flush()
    before_hash = target.password_hash
    audits = _audit_count(db)
    url = f"/api/users/{target.id}"
    err(manager.patch(url, json={"display_name": "Hacked"}), 403, "role_not_assignable")
    err(manager.patch(url, json={"is_active": False}), 403, "role_not_assignable")
    err(manager.patch(url, json={"unlock": True}), 403, "role_not_assignable")
    err(
        manager.post(f"{url}/password", json={"new_password": "brand new passphrase"}),
        403,
        "role_not_assignable",
    )
    db.refresh(target)
    assert target.display_name == "Test User" and target.is_active is True
    assert target.locked_until is not None and target.failed_login_count == 5
    assert target.password_hash == before_hash
    assert _audit_count(db) == audits


def test_manager_with_users_manage_can_manage_a_cashier(client_as, db, clock):
    admin = client_as("admin")
    _grant_users_manage(admin, "manager")
    manager = client_as("manager")
    store = db.execute(select(Store)).scalars().first()
    target = make_user(db, clock, store, role_code="cashier")
    target.locked_until = clock.now() + timedelta(hours=1)
    db.flush()
    url = f"/api/users/{target.id}"
    assert manager.patch(url, json={"display_name": "Renamed"}).status_code == 200
    assert manager.patch(url, json={"unlock": True}).json()["locked"] is False
    assert manager.patch(url, json={"is_active": False}).json()["is_active"] is False
    r = manager.post(f"{url}/password", json={"new_password": "brand new passphrase"})
    assert r.status_code == 204


def test_admin_can_manage_another_admin(client_as, db, clock):
    admin = client_as("admin")
    store = db.execute(select(Store)).scalars().first()
    target = make_user(db, clock, store, role_code="admin")
    target.locked_until = clock.now() + timedelta(hours=1)
    db.flush()
    url = f"/api/users/{target.id}"
    assert admin.patch(url, json={"display_name": "Renamed"}).status_code == 200
    assert admin.patch(url, json={"unlock": True}).json()["locked"] is False
    assert (
        admin.post(f"{url}/password", json={"new_password": "brand new passphrase"}).status_code
        == 204
    )
    assert admin.patch(url, json={"is_active": False}).json()["is_active"] is False


def _grant(admin, role, *extra):
    current = next(r for r in admin.get("/api/roles").json() if r["code"] == role)["permissions"]
    r = admin.put(
        f"/api/roles/{role}/permissions", json={"permissions": sorted({*current, *extra})}
    )
    assert r.status_code == 200, r.text


def test_roles_manager_cannot_escalate_or_strip_roles(client_as, db):
    admin = client_as("admin")
    _grant(admin, "manager", "roles.manage")
    manager = client_as("manager")
    own = set(manager.get("/api/auth/me").json()["permissions"])
    assert "users.manage" not in own and "settings.manage" not in own
    audits = _audit_count(db)
    roles = {r["code"]: r["permissions"] for r in manager.get("/api/roles").json()}
    put = lambda code, perms: manager.put(  # noqa: E731
        f"/api/roles/{code}/permissions", json={"permissions": perms}
    )
    err(put("manager", sorted(own | {"users.manage"})), 403, "role_not_assignable")
    err(put("manager", sorted(own | {"settings.manage"})), 403, "role_not_assignable")
    err(put("cashier", [*roles["cashier"], "users.manage"]), 403, "role_not_assignable")
    err(put("cashier", [*roles["cashier"], "settings.manage"]), 403, "role_not_assignable")
    # admin outranks the manager: not editable at all, even to remove something
    err(put("admin", roles["admin"][:-1]), 403, "role_not_assignable")
    err(put("admin", roles["admin"]), 403, "role_not_assignable")
    after = {r["code"]: r["permissions"] for r in admin.get("/api/roles").json()}
    assert after["admin"] == roles["admin"] and after["cashier"] == roles["cashier"]
    assert (
        set(after["manager"]) == own | {"roles.manage"} and "users.manage" not in after["manager"]
    )
    assert _audit_count(db) == audits


def test_roles_manager_can_edit_a_cashier_within_own_permissions(client_as):
    admin = client_as("admin")
    _grant(admin, "manager", "roles.manage")
    manager = client_as("manager")
    r = manager.put(
        "/api/roles/cashier/permissions", json={"permissions": ["catalogue.view", "stock.view"]}
    )
    assert r.status_code == 200, r.text
    assert (
        manager.put("/api/roles/cashier/permissions", json={"permissions": []}).status_code == 200
    )


def test_admin_still_edits_roles_freely_and_keeps_protection(client_as):
    admin = client_as("admin")
    everything = admin.get("/api/permissions").json()
    assert (
        admin.put("/api/roles/manager/permissions", json={"permissions": everything}).status_code
        == 200
    )
    assert (
        admin.put("/api/roles/admin/permissions", json={"permissions": everything}).status_code
        == 200
    )
    err(
        admin.put("/api/roles/admin/permissions", json={"permissions": ["catalogue.view"]}),
        403,
        "admin_role_protected",
    )
