from datetime import timedelta

import pytest
from factories import make_pin_user, make_store, make_till, make_user, system_ctx
from fastapi import Depends
from sqlalchemy import select

from supermarket.audit.models import AuditLog
from supermarket.auth import service as auth
from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission as P
from supermarket.checkout import tills_service
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import PermissionDenied

PIN = "4821"
VOID = P.TILL_VOID_BASKET


def till_ctx(db, clock, store, till, user, permissions=None) -> Ctx:
    perms = auth.permissions_for_role(db, user.role_code) if permissions is None else permissions
    return Ctx(
        session=db,
        clock=clock,
        actor=Actor(user.id, user.username, "till"),
        store_id=store.id,
        permissions=frozenset(perms),
        till_id=till.id if till else None,
    )


@pytest.fixture
def world(db, clock):
    store = make_store(db, clock)
    till, _ = make_till(db, clock, store)
    cashier = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    sup = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    return store, till, cashier, sup


def approve(sup_name="sue", pin=PIN):
    return ApprovalIn(username=sup_name, pin=pin)


def refused(ctx, approval, code):
    with pytest.raises(PermissionDenied) as e:
        authorize(ctx, VOID, approval)
    assert e.value.code == code
    return e.value


def test_authorize_holder_needs_no_approval(db, clock, world):
    store, till, _, sup = world
    ctx = till_ctx(db, clock, store, till, sup)
    assert authorize(ctx, VOID, None) is None
    assert authorize(ctx, VOID, approve("whoever", "0000")) is None  # ignored, not checked


def test_authorize_missing_returns_approval_required(db, clock, world):
    store, till, cashier, _ = world
    err = refused(till_ctx(db, clock, store, till, cashier), None, "approval_required")
    assert err.details == {"permission": "till.void_basket"}


def test_authorize_returns_approver_id(db, clock, world):
    store, till, cashier, sup = world
    assert authorize(till_ctx(db, clock, store, till, cashier), VOID, approve()) == sup.id


def test_authorize_requires_a_till_ctx(db, clock, world):
    store, _, cashier, _ = world
    refused(till_ctx(db, clock, store, None, cashier), approve(), "till_required")
    holder = till_ctx(db, clock, store, None, cashier, permissions={str(VOID)})
    refused(holder, None, "till_required")


def test_authorize_wrong_pin_counts_failure_on_approver(db, clock, world):
    store, till, cashier, sup = world
    ctx = till_ctx(db, clock, store, till, cashier)
    for n in range(1, 5):
        refused(ctx, approve(pin="9999"), "approval_invalid")
        db.refresh(sup)  # counted by the approval's own session
        assert sup.failed_login_count == n
    refused(ctx, approve(pin="9999"), "approval_invalid")
    db.refresh(sup)
    assert sup.locked_until == clock.now() + timedelta(minutes=15)
    # locked: even the right PIN is refused
    refused(ctx, approve(), "approval_invalid")
    clock.advance(timedelta(minutes=15))
    assert authorize(ctx, VOID, approve()) == sup.id


def test_authorize_failure_persists_without_touching_callers_transaction(
    app_engine, owner_engine, clock
):
    """A wrong PIN commits only the approver's counter; the caller's work stays pending."""
    from factories import purge_store
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from supermarket.stores.models import Store

    store_id = None
    try:
        with Session(app_engine) as setup:
            store = make_store(setup, clock, code="APRV")
            store_id = store.id
            till, _ = make_till(setup, clock, store)
            cashier = make_pin_user(setup, clock, store, role_code="cashier", username="cc")
            sup = make_pin_user(setup, clock, store, role_code="supervisor", username="ss")
            setup.commit()
            sup_id = sup.id
            ctx_args = (store.id, till.id, cashier.id, cashier.username)

        def visible(sql, **p):
            with app_engine.connect() as fresh:  # a fresh connection sees committed rows only
                return fresh.execute(text(sql), p).scalar_one()

        with Session(app_engine) as caller:
            sid, tid, uid, uname = ctx_args
            ctx = Ctx(
                session=caller,
                clock=clock,
                actor=Actor(uid, uname, "till"),
                store_id=sid,
                permissions=frozenset({"till.sell"}),
                till_id=tid,
            )
            # a pending write and a row lock held by the caller's transaction
            caller.get(Store, sid).name = "Pending rename"
            caller.flush()
            caller.execute(text("select 1 from tills where id = :t for update"), {"t": tid})
            refused(ctx, approve("ss", "9999"), "approval_invalid")
            count = "select failed_login_count from users where id = :u"
            assert visible(count, u=sup_id) == 1  # persisted on its own
            assert visible("select name from stores where id = :s", s=sid) != "Pending rename"
            # the caller's session is still usable and still owns its transaction + locks
            assert caller.get(Store, sid).name == "Pending rename"
            with app_engine.connect() as other:
                locked = other.execute(
                    text("select id from tills where id = :t for update skip locked"), {"t": tid}
                ).first()
            assert locked is None
            caller.rollback()
        assert visible("select name from stores where id = :s", s=sid) != "Pending rename"
        assert visible(count, u=sup_id) == 1
    finally:
        purge_store(owner_engine, store_id)


def test_authorize_never_commits_or_rolls_back_the_callers_session(db, clock, world, monkeypatch):
    store, till, cashier, _ = world
    monkeypatch.setattr(db, "commit", lambda: pytest.fail("commit"))
    monkeypatch.setattr(db, "rollback", lambda: pytest.fail("rollback"))
    refused(till_ctx(db, clock, store, till, cashier), approve(pin="9999"), "approval_invalid")
    assert authorize(till_ctx(db, clock, store, till, cashier), VOID, approve()) is not None


def test_authorize_unknown_or_pinless_approver_refused_with_one_verify(
    db, clock, world, monkeypatch
):
    store, till, cashier, _ = world
    make_user(db, clock, store, role_code="supervisor", username="nopin")
    calls: list[str] = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda h, p: calls.append(p) or real(h, p))
    ctx = till_ctx(db, clock, store, till, cashier)
    refused(ctx, approve("nopin"), "approval_invalid")
    refused(ctx, approve("ghost"), "approval_invalid")
    refused(ctx, approve(pin="9999"), "approval_invalid")
    assert len(calls) == 3


def test_authorize_cannot_approve_self(db, clock, world):
    store, till, _, sup = world
    ctx = till_ctx(db, clock, store, till, sup, permissions=set())  # a holder whose ctx lacks it
    refused(ctx, approve(), "approval_invalid")


def test_authorize_approver_without_permission_refused(db, clock, world):
    store, till, cashier, _ = world
    make_pin_user(db, clock, store, role_code="cashier", username="bob")
    refused(till_ctx(db, clock, store, till, cashier), approve("bob"), "approval_invalid")


def test_authorize_inactive_or_other_store_approver_refused(db, clock, world):
    store, till, cashier, sup = world
    other = make_store(db, clock, code="OTH", name="Other")
    make_pin_user(db, clock, other, role_code="supervisor", username="olga")
    ctx = till_ctx(db, clock, store, till, cashier)
    refused(ctx, approve("olga"), "approval_invalid")
    sup.is_active = False
    db.flush()
    refused(ctx, approve(), "approval_invalid")


def test_authorize_never_leaks_the_pin(db, clock, world):
    store, till, cashier, sup = world
    ctx = till_ctx(db, clock, store, till, cashier)
    err = refused(ctx, approve(pin="5550"), "approval_invalid")
    assert "5550" not in repr((err.message, err.details, err.args))
    for row in db.execute(select(AuditLog)).scalars():
        assert "5550" not in repr((row.before, row.after, row.reason))


def test_approval_http_wrong_pin_is_403_without_pin_in_body(client, db, clock, world):
    store, till, cashier, sup = world
    token = tills_service.register_device(system_ctx(db, clock, store.id), till.id)
    client.cookies.set("sm_till", token, path="/api")
    dep = Depends(require_till(P.TILL_SELL), scope="function")

    @client.app.post("/api/_guarded")
    def guarded(body: ApprovalIn | None = None, ctx=dep) -> dict:
        return {"approved_by": str(authorize(ctx, VOID, body))}

    assert client.post("/api/till/login", json={"username": "amal", "pin": PIN}).status_code == 200
    r = client.post("/api/_guarded")
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_required"
    r = client.post("/api/_guarded", json={"username": "sue", "pin": "7777"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_invalid"
    assert "7777" not in r.text
    r = client.post("/api/_guarded", json={"username": "sue", "pin": PIN})
    assert r.json() == {"approved_by": str(sup.id)}
