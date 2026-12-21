import hashlib

from factories import make_store, system_ctx
from sqlalchemy import select, text

from supermarket.audit.models import AuditLog
from supermarket.auth.permissions import DEFAULT_ROLE_PERMISSIONS, Permission
from supermarket.checkout import tills_service as tills
from supermarket.checkout.tills_models import TillCounter


def test_default_roles_have_new_permissions():
    d = DEFAULT_ROLE_PERMISSIONS
    assert Permission.TILL_SELL in d["cashier"]
    assert Permission.REFUNDS_ISSUE not in d["cashier"]
    assert d["cashier"] <= d["supervisor"] <= d["manager"] <= d["admin"]
    assert Permission.REFUNDS_LARGE not in d["supervisor"]
    assert Permission.REFUNDS_LARGE in d["manager"]
    holders = [r for r, ps in d.items() if Permission.TILLS_MANAGE in ps]
    assert holders == ["admin"]


def test_migration_grants_new_permissions_to_existing_roles(db):
    rows = db.execute(text("select role_code, permission from role_permissions")).all()
    granted: dict[str, set[str]] = {}
    for role, perm in rows:
        granted.setdefault(role, set()).add(perm)
    assert "till.sell" in granted["cashier"]
    assert "refunds.issue" in granted["supervisor"]
    assert "reports.view" in granted["manager"]
    assert "tills.manage" in granted["admin"]
    assert all("tills.manage" not in ps for r, ps in granted.items() if r != "admin")
    assert "till.sell" not in granted["stock_clerk"]


def _store_and_admin(client_as):
    return client_as("admin")


def test_register_device_sets_cookie_and_replaces_old(client_as, db, clock):
    admin = client_as("admin")
    till = admin.post("/api/tills", json={"code": "T1", "name": "Till 1"}).json()
    r = admin.post(f"/api/tills/{till['id']}/register-device")
    assert r.status_code == 200
    header = r.headers["set-cookie"]
    assert "sm_till=" in header and "HttpOnly" in header
    assert "SameSite=strict" in header and "Path=/api" in header
    assert f"Max-Age={10 * 365 * 24 * 3600}" in header
    first = r.cookies["sm_till"]
    got = admin.get("/api/till/device")
    assert got.status_code == 200
    assert got.json()["till"] == {"id": till["id"], "code": "T1", "name": "Till 1"}
    assert got.json()["store"]["currency_code"] == "USD"
    assert set(got.json()["store"]) == {
        "id",
        "name",
        "currency_code",
        "currency_exponent",
        "default_locale",
    }
    row = db.execute(text("select device_token_hash from tills")).scalar_one()
    assert bytes(row) == hashlib.sha256(first.encode()).digest()

    second = admin.post(f"/api/tills/{till['id']}/register-device").cookies["sm_till"]
    assert second != first
    assert tills.till_for_device(db, first) is None
    found = tills.till_for_device(db, second)
    assert found is not None and str(found.id) == till["id"]
    assert tills.till_for_device(db, None) is None
    actions = db.execute(
        select(AuditLog.action).where(AuditLog.action.like("till.%")).order_by(AuditLog.id)
    ).scalars()
    assert list(actions) == ["till.create", "till.register_device", "till.register_device"]


def test_device_endpoint_unknown_cookie_404(client):
    assert client.get("/api/till/device").json()["error"]["code"] == "not_a_till"
    client.cookies.set("sm_till", "nope", path="/api")
    r = client.get("/api/till/device")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_a_till"


def test_inactive_till_is_not_a_till(client_as):
    admin = client_as("admin")
    till = admin.post("/api/tills", json={"code": "T1", "name": "Till 1"}).json()
    admin.post(f"/api/tills/{till['id']}/register-device")
    r = admin.patch(f"/api/tills/{till['id']}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert admin.get("/api/till/device").status_code == 404
    admin.patch(f"/api/tills/{till['id']}", json={"is_active": True, "name": "Front"})
    assert admin.get("/api/till/device").json()["till"]["name"] == "Front"


def test_till_code_unique_per_store(client_as):
    admin = client_as("admin")
    assert admin.post("/api/tills", json={"code": "T1", "name": "a"}).status_code == 201
    r = admin.post("/api/tills", json={"code": "T1", "name": "b"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "till_code_taken"
    bad = admin.post("/api/tills", json={"code": "t-1", "name": "b"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "till_code_invalid"
    assert [t["code"] for t in admin.get("/api/tills").json()] == ["T1"]


def test_till_gets_counter_and_same_code_in_other_store(db, clock):
    s1 = make_store(db, clock)
    s2 = make_store(db, clock, code="OTHER")
    t1 = tills.create_till(system_ctx(db, clock, s1.id), code="T1", name="a")
    tills.create_till(system_ctx(db, clock, s2.id), code="T1", name="b")
    assert db.get(TillCounter, t1.id).next_receipt_number == 1


def test_tills_need_tills_manage(client_as):
    manager = client_as("manager")
    assert manager.get("/api/tills").status_code == 403
    assert manager.post("/api/tills", json={"code": "T1", "name": "a"}).status_code == 403
