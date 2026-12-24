"""M1, M10, M11: schema rules edited into migrations 0010-0016 before the first deploy."""

import secrets
from datetime import date
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ADMIN_URL, API_DIR
from factories import make_pin_user, make_store
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from test_baskets import product, setup

from supermarket.checkout.basket_models import Basket
from supermarket.reports.z_report import z_report


def _violates(db, sql, params=None):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text(sql), params or {})


def test_resume_drops_an_empty_basket_as_abandoned_not_voided(client, db, clock):
    """M1: an empty basket dropped on resume is 'abandoned'; the Z report counts no void."""
    store, *_ = setup(db, clock, client)
    a = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(a.id)})
    bid = client.post("/api/baskets/current/suspend").json()["id"]
    line = client.post("/api/baskets/current/lines", json={"product_id": str(a.id)}).json()[
        "lines"
    ][0]
    client.post(f"/api/baskets/current/lines/{line['id']}/void", json={})
    assert client.post(f"/api/baskets/{bid}/resume").status_code == 200
    old = db.execute(select(Basket).where(Basket.id != bid)).scalar_one()
    assert old.status == "abandoned" and old.closed_at is not None
    z = z_report(db, store.id, date(2026, 12, 18), None, now=clock.now())
    assert z.voids.baskets_count == 0 and z.voids.lines_count == 1


def test_baskets_status_allows_abandoned_only_as_listed(db, clock):
    store = make_store(db, clock)
    user = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    sql = (
        "insert into baskets (id, store_id, status, created_by, created_at) "
        "values (:i, :s, :st, :u, now())"
    )
    with db.begin_nested():
        db.execute(text(sql), {"i": uuid4(), "s": store.id, "st": "abandoned", "u": user.id})
    _violates(db, sql, {"i": uuid4(), "s": store.id, "st": "lost", "u": user.id})


def test_basket_sale_id_references_sales(db, clock):
    store = make_store(db, clock)
    user = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    _violates(
        db,
        "insert into baskets (id, store_id, status, created_by, created_at, sale_id) "
        "values (:i, :s, 'completed', :u, now(), :sale)",
        {"i": uuid4(), "s": store.id, "u": user.id, "sale": uuid4()},
    )


def test_tax_rounding_is_checked_in_the_database(db, clock):
    store = make_store(db, clock)
    _violates(
        db,
        "update checkout_settings set tax_rounding = 'up' where store_id = :s",
        {"s": store.id},
    )


@pytest.mark.parametrize(
    ("kind", "amount", "ok"),
    [
        ("float", 0, True),
        ("float", -1, False),
        ("sale", 100, True),
        ("sale", -100, False),
        ("refund", -100, True),
        ("refund", 100, False),
        ("paid_in", 100, True),
        ("paid_in", -100, False),
        ("paid_out", -100, True),
        ("paid_out", 100, False),
        ("pickup", -100, True),
        ("pickup", 0, False),
    ],
)
def test_drawer_entry_sign_follows_its_kind(client, db, clock, kind, amount, ok):
    setup(db, clock, client)
    shift_id = client.get("/api/shifts/current").json()["id"]
    sql = "insert into drawer_entries (id, shift_id, kind, amount_minor) values (:i, :s, :k, :a)"
    params = {"i": uuid4(), "s": shift_id, "k": kind, "a": amount}
    if ok:
        with db.begin_nested():
            db.execute(text(sql), params)
    else:
        _violates(db, sql, params)


@pytest.mark.parametrize(
    ("reason", "ok"), [("x", True), ("x" * 200, True), ("", False), ("x" * 201, False)]
)
def test_cash_movement_reason_length_is_checked(client, db, clock, reason, ok):
    _, _, _, cashier = setup(db, clock, client)
    shift_id = client.get("/api/shifts/current").json()["id"]
    sql = (
        "insert into cash_movements (id, shift_id, idempotency_key, kind, amount_minor, reason,"
        " created_by) values (:i, :s, :k, 'paid_in', 1, :r, :u)"
    )
    params = {"i": uuid4(), "s": shift_id, "k": uuid4(), "r": reason, "u": cashier.id}
    if ok:
        with db.begin_nested():
            db.execute(text(sql), params)
    else:
        _violates(db, sql, params)


def _scratch_db(owner_engine):
    """An empty scratch database owned by sm_owner, dropped by the caller."""
    url = make_url(owner_engine.url.render_as_string(False))
    name = f"sm_cycle_{secrets.token_hex(4)}"
    # sm_owner may not end an autovacuum worker, which would stop the drop WITH (FORCE)
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER sm_owner'))
    return admin, name, url.set(database=name).render_as_string(False)


def test_migrations_cycle_from_phase_1_head_and_downgrade_revokes_till_sessions(owner_engine):
    """0008 -> head -> 0008 -> head on a scratch DB; below 0011 till sessions are revoked (M10)."""
    admin, name, url = _scratch_db(owner_engine)
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = url
        command.upgrade(cfg, "0008")
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                store = conn.execute(text("select id from stores limit 1")).scalar()
                if store is None:
                    store = uuid4()
                    conn.execute(
                        text(
                            "insert into stores (id, code, name, currency_code,"
                            " currency_exponent, prices_include_tax, timezone)"
                            " values (:i, 'S1', 'S', 'USD', 2, true, 'UTC')"
                        ),
                        {"i": store},
                    )
                user = uuid4()
                conn.execute(
                    text(
                        "insert into users (id, store_id, username, display_name, password_hash,"
                        " role_code, password_changed_at)"
                        " values (:i, :s, 'amal', 'Amal', 'x', 'cashier', now())"
                    ),
                    {"i": user, "s": store},
                )
                till = uuid4()
                conn.execute(
                    text("insert into tills (id, store_id, code, name) values (:i, :s, 'T1', 'T')"),
                    {"i": till, "s": store},
                )
                for till_id in (till, None):
                    conn.execute(
                        text(
                            "insert into sessions (id, user_id, token_hash, created_at,"
                            " last_seen_at, expires_at, till_id) values (:i, :u, :h, now(),"
                            " now(), now() + interval '1 day', :t)"
                        ),
                        {"i": uuid4(), "u": user, "h": secrets.token_bytes(32), "t": till_id},
                    )
            command.downgrade(cfg, "0010")
            with engine.connect() as conn:
                rows = conn.execute(text("select revoked_at from sessions")).scalars().all()
            assert len(rows) == 2
            assert sum(r is not None for r in rows) == 1  # only the till session is revoked
            command.downgrade(cfg, "0008")
            command.upgrade(cfg, "head")
        finally:
            engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
