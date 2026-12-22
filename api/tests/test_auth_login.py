from datetime import timedelta

from factories import make_store, make_user
from sqlalchemy import select, update

from supermarket.audit.models import AuditLog
from supermarket.auth.models import User, UserSession
from supermarket.core.db import get_session

PW = "correct horse battery"
BAD = "wrong-wrong-wrong"


def attempt(client, username, password=PW):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_login_sets_httponly_cookie_and_me(client, db, clock):
    store = make_store(db, clock)
    make_user(db, clock, store, username="mia", role_code="manager")
    r = client.post("/api/auth/login", json={"username": "MIA", "password": PW})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "sm_session=" in cookie and "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie.replace("strict", "Strict")
    assert "Path=/api" in cookie
    me = client.get("/api/auth/me").json()
    assert me["role"] == "manager" and "prices.edit" in me["permissions"]
    assert me["store"]["currency_exponent"] == 2
    assert me["store"]["business_day_cutoff"] == "04:00"


def test_wrong_password_and_unknown_user_identical(client, db, clock):
    store = make_store(db, clock)
    make_user(db, clock, store, username="mia")
    a = client.post("/api/auth/login", json={"username": "mia", "password": "nope-nope-nope"})
    b = client.post("/api/auth/login", json={"username": "ghost", "password": "nope-nope-nope"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()
    assert a.json()["error"]["code"] == "invalid_credentials"


def test_account_locks_after_five_failures(client, db, clock):
    store = make_store(db, clock)
    make_user(db, clock, store, username="mia")
    for _ in range(5):
        attempt(client, "mia", BAD)
    assert attempt(client, "mia").status_code == 401
    locked = select(AuditLog).where(AuditLog.action == "auth.account_locked")
    assert db.execute(locked).scalars().one()
    clock.advance(timedelta(minutes=15))
    assert attempt(client, "mia").status_code == 200


def test_failure_counter_persists_and_lockout_at_threshold(client, db, clock):
    """Failed logins return (not raise), so the real session dependency commits them."""
    store = make_store(db, clock)
    user = make_user(db, clock, store, username="mia")
    outcomes: list[str] = []

    def tracking_session():
        try:
            yield db
        except BaseException:
            outcomes.append("rollback")
            raise
        outcomes.append("commit")

    client.app.dependency_overrides[get_session] = tracking_session
    for expected in range(1, 5):
        r = attempt(client, "mia", BAD)
        assert r.status_code == 401
        db.refresh(user)
        assert user.failed_login_count == expected and user.locked_until is None
    r = attempt(client, "mia", BAD)
    assert r.status_code == 401
    db.refresh(user)
    assert user.failed_login_count == 5
    assert user.locked_until == clock.now() + timedelta(minutes=15)
    assert outcomes == ["commit"] * 5


def test_success_resets_failure_count(client, db, clock):
    store = make_store(db, clock)
    user = make_user(db, clock, store, username="mia")
    attempt(client, "mia", BAD)
    assert attempt(client, "mia").status_code == 200
    db.refresh(user)
    assert user.failed_login_count == 0


def test_session_idle_timeout(client_as, clock):
    c = client_as("manager")
    clock.advance(timedelta(minutes=61))
    assert c.get("/api/auth/me").status_code == 401


def test_session_absolute_lifetime(client_as, clock):
    c = client_as("manager")
    for _ in range(24):
        clock.advance(timedelta(minutes=30))
        c.get("/api/auth/me")
    assert c.get("/api/auth/me").status_code == 401


def test_last_seen_updates_only_after_60_seconds(client_as, db, clock):
    c = client_as("manager")
    row = db.execute(select(UserSession)).scalars().one()
    first = row.last_seen_at
    clock.advance(timedelta(seconds=30))
    c.get("/api/auth/me")
    db.refresh(row)
    assert row.last_seen_at == first
    clock.advance(timedelta(seconds=30))
    c.get("/api/auth/me")
    db.refresh(row)
    assert row.last_seen_at == first + timedelta(seconds=60)


def test_token_stored_only_as_hash(client_as, db):
    c = client_as("manager")
    token = c.cookies["sm_session"]
    row = db.execute(select(UserSession)).scalars().one()
    assert len(row.token_hash) == 32 and token.encode() not in bytes(row.token_hash)


def test_logout_revokes(client_as):
    c = client_as("manager")
    assert c.post("/api/auth/logout").status_code == 204
    assert c.get("/api/auth/me").status_code == 401


def test_me_without_cookie_is_401(client):
    assert client.get("/api/auth/me").json()["error"]["code"] == "not_authenticated"


def test_deactivated_user_session_rejected(client_as, db):
    c = client_as("manager")
    db.execute(update(User).values(is_active=False))
    assert c.get("/api/auth/me").status_code == 401


def test_deactivated_user_cannot_login(client, db, clock):
    store = make_store(db, clock)
    make_user(db, clock, store, username="mia")
    db.execute(update(User).values(is_active=False))
    assert attempt(client, "mia").status_code == 401


def test_role_change_applies_immediately(client_as, db):
    c = client_as("cashier")
    assert "prices.edit" not in c.get("/api/auth/me").json()["permissions"]
    db.execute(update(User).values(role_code="manager"))
    assert "prices.edit" in c.get("/api/auth/me").json()["permissions"]


def test_require_denies_missing_permission(client_as):
    assert client_as("cashier").get("/api/_needs_prices").json()["error"]["code"] == "forbidden"
    assert client_as("manager").get("/api/_needs_prices").status_code == 200


POLL = {"X-Background-Poll": "1"}


def test_background_poll_does_not_slide_last_seen(client_as, db, clock):
    # R37d: the ops banner's 5-minute poll must not keep an idle session alive
    c = client_as("admin")
    row = db.execute(select(UserSession)).scalars().one()
    first = row.last_seen_at
    for _ in range(3):
        clock.advance(timedelta(minutes=5))
        assert c.get("/api/auth/me", headers=POLL).status_code == 200
        db.refresh(row)
        assert row.last_seen_at == first
    # any other header value is an ordinary request and does slide it
    c.get("/api/auth/me", headers={"X-Background-Poll": "0"})
    db.refresh(row)
    assert row.last_seen_at == first + timedelta(minutes=15)


def test_idle_session_expires_despite_background_polls(client_as, clock):
    c = client_as("admin")
    for _ in range(12):
        clock.advance(timedelta(minutes=5))
        assert c.get("/api/auth/me", headers=POLL).status_code == 200
    clock.advance(timedelta(minutes=1))  # 61 minutes since the last real request
    assert c.get("/api/auth/me", headers=POLL).status_code == 401
    assert c.get("/api/auth/me").status_code == 401
