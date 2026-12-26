"""Weighted average cost in the stock ledger."""

import secrets
import threading
from datetime import date
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ADMIN_URL, API_DIR
from factories import assert_purged, make_product, make_store, purge_store, system_ctx
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.auth.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    TILL_SESSION_PERMISSIONS,
    Permission,
)
from supermarket.core.partitions import ensure_monthly_partitions
from supermarket.stock import service
from supermarket.stock.models import StockBalance
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store

ONE = 100_000_000  # 1.00 a piece, in micro-minor

PHASE_4_PERMISSIONS = {
    "suppliers.manage": {"manager"},
    "purchase_orders.manage": {"manager"},
    "goods_in.no_order": {"manager"},
    "goods_in.correct": {"manager"},
    "supplier_returns.manage": {"manager"},
    "costs.view": {"manager"},
    "stock_counts.post": {"manager"},
    "goods_in.receive": {"stock_clerk", "manager"},
    "stock_counts.count": {"stock_clerk", "manager"},
    "refunds.credit_as_cash": {"supervisor", "manager"},
}


def move(ctx, product_id, movement_type, delta, **kwargs):
    return service.record_movement(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=delta,
        reason=None,
        **kwargs,
    )


def receive(ctx, product_id, quantity, cost):
    return move(ctx, product_id, MovementType.RECEIVED, quantity, unit_cost_micro=cost)


def balance(session, store_id, product_id):
    """(quantity, average), read from the database."""
    return tuple(
        session.execute(
            select(StockBalance.quantity, StockBalance.avg_cost_micro).where(
                StockBalance.store_id == store_id, StockBalance.product_id == product_id
            )
        ).one()
    )


@pytest.fixture
def world(db, clock, client_as):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store)
    return manager, store, product, system_ctx(db, clock, store.id)


# ---- recording --------------------------------------------------------------------------


def test_receipts_average_and_store_their_own_cost(world, db):
    _, store, product, ctx = world
    assert receive(ctx, product.id, 10, ONE).unit_cost_micro == ONE
    assert balance(db, store.id, product.id) == (10, ONE)
    assert receive(ctx, product.id, 10, 2 * ONE).unit_cost_micro == 2 * ONE
    assert balance(db, store.id, product.id) == (20, 150_000_000)
    assert receive(ctx, product.id, 5, None).unit_cost_micro is None  # unknown stays unknown
    assert balance(db, store.id, product.id) == (25, 150_000_000)


def test_sold_movement_stores_the_average(world, db):
    _, store, product, ctx = world
    receive(ctx, product.id, 10, ONE)
    receive(ctx, product.id, 10, 2 * ONE)
    average = 150_000_000
    for movement_type, delta in (
        (MovementType.SOLD, -3),
        (MovementType.CUSTOMER_RETURN, 1),
        (MovementType.DAMAGED, -1),
        (MovementType.COUNT_CORRECTION, 4),
        (MovementType.OPENING_BALANCE, 2),
        (MovementType.SOLD, -30),
    ):
        movement = move(ctx, product.id, movement_type, delta)
        db.expire(movement)
        assert movement.unit_cost_micro == average, movement_type
        assert balance(db, store.id, product.id)[1] == average, movement_type
    assert balance(db, store.id, product.id)[0] == -7
    # Receiving into negative stock starts the average again.
    receive(ctx, product.id, 10, 2 * ONE)
    assert balance(db, store.id, product.id) == (3, 2 * ONE)


def test_unknown_average_stays_null(world, db):
    _, store, product, ctx = world
    assert move(ctx, product.id, MovementType.SOLD, -2).unit_cost_micro is None
    assert balance(db, store.id, product.id) == (-2, None)
    assert receive(ctx, product.id, 5, None).unit_cost_micro is None
    assert balance(db, store.id, product.id) == (3, None)


@pytest.mark.parametrize(
    "movement_type",
    [t for t in MovementType if t not in (MovementType.RECEIVED, MovementType.RECEIPT_CORRECTION)],
)
def test_only_a_receipt_may_name_its_cost(world, db, movement_type):
    _, _, product, ctx = world
    with pytest.raises(ValueError, match="unit_cost_micro"):
        move(ctx, product.id, movement_type, -1, unit_cost_micro=ONE)
    assert db.scalar(text("select count(*) from stock_balances")) == 0


def test_statements_per_movement(world, db):
    """The till calls record_movement once per sale line: keep its round trips pinned."""
    _, _, product, ctx = world
    seen: list[str] = []

    def count(_conn, _cursor, statement, *_):
        seen.append(statement)

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", count)
    try:
        move(ctx, product.id, MovementType.SOLD, -1)
        first = len(seen)
        seen.clear()
        move(ctx, product.id, MovementType.SOLD, -1)
        later = len(seen)
    finally:
        event.remove(connection, "before_cursor_execute", count)
    assert (first, later) == (5, 3)


# ---- concurrency ------------------------------------------------------------------------


@pytest.mark.concurrency
@pytest.mark.parametrize("stocked", [False, True], ids=["no balance row", "balance row"])
def test_concurrent_receipts_give_the_exact_average(owner_engine, app_engine, clock, stocked):
    """The second receipt waits for the first and averages over what it left."""
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCAV")
            product = make_product(setup, clock, store, sku="CONCAV-1")
            ids.update(store=store.id, product=product.id)
            if stocked:
                receive(system_ctx(setup, clock, store.id), product.id, 10, 3 * ONE)
            setup.commit()

        errors: list[BaseException] = []

        def second() -> None:
            try:
                with Session(app_engine) as s:
                    receive(system_ctx(s, clock, ids["store"]), ids["product"], 7, 110_000_000)
                    s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        thread = threading.Thread(target=second)
        with Session(app_engine) as s:
            receive(system_ctx(s, clock, ids["store"]), ids["product"], 3, ONE)
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), errors or "the second receipt must wait"
            s.commit()
        thread.join(timeout=30)
        assert not thread.is_alive() and not errors, errors

        with Session(app_engine) as check:
            # 3 at 1.00 + 7 at 1.10 = 10.70; with 10 at 3.00 before them, 40.70 over 20.
            # (10 at 3.00 and 3 at 1.00 average 2.538461538..., rounded once on the way.)
            step = (10 * 3 * ONE + 3 * ONE + 6) // 13
            expected = (
                (20, (13 * step + 7 * 110_000_000 + 10) // 20) if stocked else (10, 107_000_000)
            )
            assert balance(check, ids["store"], ids["product"]) == expected
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONCAV-1"], tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCAV-1"], tax_codes=["STD"])


# ---- who sees costs ---------------------------------------------------------------------


def test_costs_hidden_without_permission(world, client_as):
    manager, _, product, ctx = world
    receive(ctx, product.id, 10, 150_000_000)

    def seen(client):
        row = client.get("/api/stock").json()["items"][0]
        moved = client.get(f"/api/stock/{product.id}/movements").json()["items"][0]
        return row["avg_cost_micro"], row["value_minor"], moved["unit_cost_micro"]

    assert seen(manager) == (150_000_000, 1500, 150_000_000)
    clerk = client_as("stock_clerk")
    assert seen(clerk) == (None, None, None)
    assert seen(client_as("supervisor")) == (None, None, None)

    def adjusted(client):
        r = client.post(
            "/api/stock/adjustments",
            json={
                "product_id": str(product.id),
                "movement_type": "damaged",
                "quantity_delta": -1,
                "reason": "broken",
                "idempotency_key": str(uuid4()),
            },
        )
        assert r.status_code == 201, r.text
        return r.json()["unit_cost_micro"]

    assert adjusted(manager) == 150_000_000
    assert adjusted(clerk) is None


def test_stock_lists_declare_their_response_models(client):
    paths = client.app.openapi()["paths"]
    for path, model in (
        ("/api/stock", "BalancePage"),
        ("/api/stock/{product_id}/movements", "MovementPage"),
    ):
        schema = paths[path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema == {"$ref": f"#/components/schemas/{model}"}


def test_product_never_stocked_has_no_average(world):
    manager, *_ = world
    row = manager.get("/api/stock").json()["items"][0]
    assert (row["quantity"], row["avg_cost_micro"], row["value_minor"]) == (0, None, 0)


def test_phase_4_permissions_go_to_their_default_roles():
    for code, roles in PHASE_4_PERMISSIONS.items():
        holders = {r for r, ps in DEFAULT_ROLE_PERMISSIONS.items() if code in ps}
        assert holders == roles | {"admin"}, code
    on_till = {p for p in PHASE_4_PERMISSIONS if p in TILL_SESSION_PERMISSIONS}
    assert on_till == {Permission.REFUNDS_CREDIT_AS_CASH}


# ---- schema -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "column"),
    [("stock_movements", "unit_cost_micro"), ("stock_balances", "avg_cost_micro")],
)
def test_negative_cost_refused_by_the_database(world, db, table, column):
    _, store, product, _ = world
    values = {
        "stock_movements": "(id, occurred_at, store_id, product_id, movement_type, "
        "quantity_delta, unit_cost_micro) values (gen_random_uuid(), now(), :s, :p, 'received', "
        "1, -1)",
        "stock_balances": "(store_id, product_id, quantity, updated_at, avg_cost_micro) "
        "values (:s, :p, 1, now(), -1)",
    }[table]
    with pytest.raises(IntegrityError, match=f"{table}_{column.removesuffix('_micro')}"):
        db.execute(text(f"insert into {table} {values}"), {"s": store.id, "p": product.id})


def test_new_partitions_inherit_the_cost_column_and_check(owner_conn, clock):
    """Also with a costed row already waiting in the default partition."""
    session = Session(bind=owner_conn, join_transaction_mode="create_savepoint")
    store = make_store(session, clock, code="PART")
    product = make_product(session, clock, store, sku="PART-1")
    session.flush()
    insert = text(
        "insert into stock_movements (id, occurred_at, store_id, product_id, movement_type, "
        "quantity_delta, unit_cost_micro) values (gen_random_uuid(), '2031-05-10T00:00Z', :s, :p, "
        "'received', 1, :c)"
    )
    ids = {"s": store.id, "p": product.id}
    owner_conn.execute(insert, ids | {"c": 7})
    month = date(2031, 5, 1)
    assert ensure_monthly_partitions(owner_conn, "stock_movements", start=month, through=month) == [
        "stock_movements_p203105"
    ]
    moved = owner_conn.scalars(text("select unit_cost_micro from stock_movements_p203105")).all()
    assert moved == [7]
    with pytest.raises(IntegrityError, match="stock_movements_unit_cost"):
        owner_conn.execute(insert, ids | {"c": -1})
    session.close()


def test_existing_phase3_rows_have_null_cost(owner_engine):
    """0026 -> 0027 backfills nothing and grants the roles that exist; 0026 again is clean."""
    url = make_url(owner_engine.url.render_as_string(False))
    name = f"sm_cost_{secrets.token_hex(4)}"
    # sm_owner may not end an autovacuum worker, which would stop the drop WITH (FORCE)
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER sm_owner'))
    scratch = url.set(database=name).render_as_string(False)
    grants = text("select role_code, permission from role_permissions")
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = scratch
        command.upgrade(cfg, "0026")
        engine = create_engine(scratch)
        try:
            ids = {"s": uuid4(), "t": uuid4(), "p": uuid4()}
            with engine.begin() as conn:
                before = set(map(tuple, conn.execute(grants)))
                for sql in (
                    "insert into stores (id, code, name, currency_code, currency_exponent,"
                    " prices_include_tax, timezone) values (:s, 'S1', 'S', 'USD', 2, true, 'UTC')",
                    "insert into tax_classes (id, code, name) values (:t, 'STD', 'Std')",
                    "insert into products (id, sku, name, unit_type, tax_class_id, search_text,"
                    " created_at, updated_at) values (:p, 'P1', '{\"en\": \"P\"}', 'each', :t,"
                    " 'p1', now(), now())",
                    "insert into stock_movements (id, occurred_at, store_id, product_id,"
                    " movement_type, quantity_delta) values"
                    " (gen_random_uuid(), now(), :s, :p, 'received', 5)",
                    "insert into stock_balances (store_id, product_id, quantity, updated_at)"
                    " values (:s, :p, 5, now())",
                ):
                    conn.execute(text(sql), ids)
            command.upgrade(cfg, "0027")
            with engine.connect() as conn:
                costs = conn.execute(
                    text(
                        "select m.unit_cost_micro, b.avg_cost_micro, b.quantity"
                        " from stock_movements m join stock_balances b using (product_id)"
                    )
                ).all()
                added = set(map(tuple, conn.execute(grants))) - before
            assert costs == [(None, None, 5)]
            assert added == {
                (role, code)
                for code, roles in PHASE_4_PERMISSIONS.items()
                for role in roles | {"admin"}
            }
            command.downgrade(cfg, "0026")
            with engine.connect() as conn:
                assert set(map(tuple, conn.execute(grants))) == before
                assert conn.scalar(text("select sum(quantity_delta) from stock_movements")) == 5
            command.upgrade(cfg, "0027")
        finally:
            engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
