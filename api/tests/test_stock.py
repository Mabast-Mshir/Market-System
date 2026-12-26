import base64
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from factories import make_product, make_store, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from supermarket.audit.models import AuditLog
from supermarket.auth.models import User
from supermarket.core.errors import NotFound, PermissionDenied, ValidationFailed
from supermarket.stock import service
from supermarket.stock.ledger_check import LedgerMismatch, verify_ledger
from supermarket.stock.models import StockBalance, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


@pytest.fixture
def setup(db, clock, client_as):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store)
    return manager, store, product


def adjust(client, product, movement_type="count_correction", delta=5, reason="stock take"):
    return client.post(
        "/api/stock/adjustments",
        json={
            "product_id": str(product.id),
            "movement_type": movement_type,
            "quantity_delta": delta,
            "reason": reason,
            "idempotency_key": str(uuid4()),
        },
    )


def balance_of(client, product):
    items = client.get("/api/stock").json()["items"]
    return next(i["quantity"] for i in items if i["product_id"] == str(product.id))


def test_adjustment_writes_movement_balance_and_audit(setup, db, clock):
    manager, store, product = setup
    r = adjust(manager, product, "count_correction", 7, "  opening count  ")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["quantity_delta"] == 7 and body["movement_type"] == "count_correction"
    assert body["reason"] == "opening count"
    movement = db.scalars(select(StockMovement)).one()
    assert movement.store_id == store.id and movement.product_id == product.id
    assert movement.occurred_at == clock.now()
    assert movement.created_by is not None
    assert db.get(StockBalance, (store.id, product.id)).quantity == 7
    adjust(manager, product, "damaged", -2, "dropped")
    assert db.get(StockBalance, (store.id, product.id)).quantity == 5
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "stock.adjusted")).first()
    assert entry is not None and entry.entity_type == "stock_movement"
    assert entry.after["quantity_delta"] == 7 and entry.reason == "opening count"
    assert entry.store_id == store.id


def test_balance_can_go_negative_and_appears_in_negative_only(setup):
    manager, _, product = setup
    adjust(manager, product, "unknown_loss", -3, "missing")
    assert balance_of(manager, product) == -3
    items = manager.get("/api/stock", params={"negative_only": "true"}).json()["items"]
    assert [i["product_id"] for i in items] == [str(product.id)]
    adjust(manager, product, "count_correction", 10, "recount")
    assert manager.get("/api/stock", params={"negative_only": "true"}).json()["items"] == []


def test_stock_clerk_can_record_damage_but_not_count_correction(setup, client_as):
    _, _, product = setup
    clerk = client_as("stock_clerk")
    assert adjust(clerk, product, "damaged", -1, "broken").status_code == 201
    err(adjust(clerk, product, "count_correction", 1, "recount"), 403, "forbidden")


def test_cashier_cannot_adjust_and_anonymous_is_401(setup, client_as, client):
    _, _, product = setup
    err(adjust(client_as("cashier"), product, "damaged", -1), 403, "forbidden")
    anon = client.__class__(client.app)
    err(adjust(anon, product), 401, "not_authenticated")


def test_view_needs_permission(setup, client_as):
    _, _, product = setup
    err(client_as("cashier").get("/api/stock"), 403, "forbidden")
    err(client_as("cashier").get(f"/api/stock/{product.id}/movements"), 403, "forbidden")


@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
def test_reason_required(setup, reason):
    manager, _, product = setup
    err(adjust(manager, product, reason=reason), 422, "reason_required")


def test_reason_nul_and_overlong_rejected(setup):
    manager, _, product = setup
    err(adjust(manager, product, reason="a\x00b"), 422, "invalid_reason")
    err(adjust(manager, product, reason="x" * 501), 422, "invalid_reason")
    assert adjust(manager, product, reason="x" * 500).status_code == 201


def test_sold_type_not_adjustable_by_hand(setup):
    manager, _, product = setup
    for t in ("sold", "received", "customer_return", "transfer_in"):
        err(adjust(manager, product, t, 1 if t != "sold" else -1), 422, "not_adjustable")


def test_unknown_type_and_garbled_ids_are_422(setup):
    manager, _, product = setup
    err(adjust(manager, product, "bogus"), 422, "invalid_request")
    r = manager.post(
        "/api/stock/adjustments",
        json={
            "product_id": "nope",
            "movement_type": "damaged",
            "quantity_delta": -1,
            "reason": "x",
            "idempotency_key": str(uuid4()),
        },
    )
    err(r, 422, "invalid_request")
    err(manager.get("/api/stock/not-a-uuid/movements"), 422, "invalid_request")


def test_wrong_sign_zero_and_huge_deltas(setup):
    manager, _, product = setup
    err(adjust(manager, product, "damaged", 1), 422, "invalid_delta")
    err(adjust(manager, product, "count_correction", 0), 422, "invalid_delta")
    err(adjust(manager, product, "count_correction", 10**12 + 1), 422, "invalid_delta")
    err(adjust(manager, product, "count_correction", -(10**12) - 1), 422, "invalid_delta")
    err(adjust(manager, product, "count_correction", 2**70), 422, "invalid_delta")
    assert adjust(manager, product, "count_correction", 10**12).status_code == 201


def test_unknown_product_is_404(setup):
    manager, _, product = setup

    class P:
        id = uuid4()

    err(adjust(manager, P), 404, "not_found")
    err(manager.get(f"/api/stock/{P.id}/movements"), 404, "not_found")


def test_product_without_movements_lists_zero(setup):
    manager, _, product = setup
    items = manager.get("/api/stock").json()["items"]
    row = next(i for i in items if i["product_id"] == str(product.id))
    assert row["quantity"] == 0 and row["sku"] == "P1" and row["unit"] == "piece"
    assert row["name"] == "Product P1" and row["unit_type"] == "each"


def test_weight_product_unit_is_grams(setup, db, clock):
    manager, store, _ = setup
    make_product(db, clock, store, sku="W1", unit_type="weight")
    items = manager.get("/api/stock").json()["items"]
    assert next(i for i in items if i["sku"] == "W1")["unit"] == "g"


def test_balances_paging_and_search(setup, db, clock):
    manager, store, _ = setup
    for sku in ("A1", "a2", "B_1"):
        make_product(db, clock, store, sku=sku)
    make_product(db, clock, store, sku="J1", name={"en": "Juice 100% pure"})
    seen, cursor = [], None
    while True:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = manager.get("/api/stock", params=params).json()
        seen += [i["sku"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ["A1", "a2", "B_1", "J1", "P1"]
    found = manager.get("/api/stock", params={"search": "b_"}).json()["items"]
    assert [i["sku"] for i in found] == ["B_1"]
    found = manager.get("/api/stock", params={"search": "100%"}).json()["items"]
    assert [i["sku"] for i in found] == ["J1"]
    assert manager.get("/api/stock", params={"search": "%"}).json()["items"][0]["sku"] == "J1"
    assert manager.get("/api/stock", params={"search": "_"}).json()["items"][0]["sku"] == "B_1"


def test_bad_cursor_and_limit(setup):
    manager, _, product = setup
    err(manager.get("/api/stock", params={"cursor": "!!!"}), 422, "invalid_cursor")
    junk = base64.urlsafe_b64encode(json.dumps(["x", "y", "z"]).encode()).decode()
    err(manager.get("/api/stock", params={"cursor": junk}), 422, "invalid_cursor")
    err(
        manager.get(f"/api/stock/{product.id}/movements", params={"cursor": "!!!"}),
        422,
        "invalid_cursor",
    )
    for bad in (0, 201):
        assert manager.get("/api/stock", params={"limit": bad}).status_code == 422
    err(manager.get("/api/stock", params={"search": "a\x00b"}), 422, "invalid_search")


def test_movements_newest_first_with_paging(setup, clock):
    manager, _, product = setup
    for i in range(1, 6):
        adjust(manager, product, "count_correction", i, f"r{i}")
        clock.advance(timedelta(minutes=1))
    other = manager.get(f"/api/stock/{product.id}/movements", params={"limit": 2}).json()
    assert [m["quantity_delta"] for m in other["items"]] == [5, 4]
    deltas = [m["quantity_delta"] for m in other["items"]]
    cursor = other["next_cursor"]
    while cursor:
        page = manager.get(
            f"/api/stock/{product.id}/movements", params={"limit": 2, "cursor": cursor}
        ).json()
        deltas += [m["quantity_delta"] for m in page["items"]]
        cursor = page["next_cursor"]
    assert deltas == [5, 4, 3, 2, 1]


def test_same_instant_movements_page_without_gaps(setup):
    manager, _, product = setup  # the clock is fixed, so all share occurred_at
    for i in range(1, 5):
        adjust(manager, product, "count_correction", i, "same instant")
    seen, cursor = [], None
    while True:
        params = {"limit": 3} | ({"cursor": cursor} if cursor else {})
        page = manager.get(f"/api/stock/{product.id}/movements", params=params).json()
        seen += [m["id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 4 == len(set(seen))
    assert seen == sorted(seen, reverse=True)


# ---- service-level -------------------------------------------------------------------------


def test_record_movement_with_reference(db, clock, setup):
    _, store, product = setup
    ctx = system_ctx(db, clock, store.id)
    ref = uuid4()
    m = service.record_movement(
        ctx,
        product_id=product.id,
        movement_type=MovementType.RECEIVED,
        quantity_delta=12,
        reason=None,
        reference=("goods_receipt", ref),
    )
    assert (m.reference_type, m.reference_id, m.reason) == ("goods_receipt", ref, None)
    assert db.get(StockBalance, (store.id, product.id)).quantity == 12


def test_record_movement_validation(db, clock, setup):
    _, store, product = setup
    ctx = system_ctx(db, clock, store.id)
    with pytest.raises(ValidationFailed) as exc:
        service.record_movement(
            ctx, product_id=product.id, movement_type=MovementType.SOLD, quantity_delta=1,
            reason=None,
        )  # fmt: skip
    assert exc.value.code == "invalid_delta"
    with pytest.raises(NotFound):
        service.record_movement(
            ctx, product_id=uuid4(), movement_type=MovementType.RECEIVED, quantity_delta=1,
            reason=None,
        )  # fmt: skip


def test_adjust_stock_service_checks_permission(db, clock, setup):
    _, store, product = setup
    ctx = system_ctx(db, clock, store.id)  # no permissions
    with pytest.raises(PermissionDenied):
        service.adjust_stock(
            ctx, product_id=product.id, movement_type=MovementType.DAMAGED, quantity_delta=-1,
            reason="x", idempotency_key=uuid4(),
        )  # fmt: skip


# ---- append-only grants --------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "update stock_movements set quantity_delta = 1",
        "update stock_movements set reason = 'x'",
        "delete from stock_movements",
        "truncate stock_movements",
    ],
)
def test_app_role_cannot_update_or_delete_movements(db, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def test_app_role_may_select_and_insert_movements(db, clock, setup):
    _, store, product = setup
    service.record_movement(
        system_ctx(db, clock, store.id), product_id=product.id,
        movement_type=MovementType.RECEIVED, quantity_delta=1, reason=None,
    )  # fmt: skip
    assert db.scalar(text("select count(*) from stock_movements")) == 1


def test_movement_check_constraints(owner_conn):
    names = set(
        owner_conn.execute(
            text("select conname from pg_constraint where conrelid = 'stock_movements'::regclass")
        ).scalars()
    )
    assert {
        "stock_movements_delta_bounds",
        "stock_movements_type",
        "stock_movements_reason_len",
    } <= names


def test_stock_movements_is_partitioned_with_default(owner_conn):
    rows = set(
        owner_conn.execute(
            text(
                "select c.relname from pg_inherits i join pg_class c on c.oid = i.inhrelid "
                "where i.inhparent = 'stock_movements'::regclass"
            )
        ).scalars()
    )
    assert "stock_movements_default" in rows
    assert sum(r.startswith("stock_movements_p") for r in rows) >= 4


# ---- ledger check --------------------------------------------------------------------------


@pytest.fixture
def owner_world(owner_conn, clock):
    """A store, product and one movement of +10, all inside the rolled-back owner transaction."""
    session = Session(bind=owner_conn, join_transaction_mode="create_savepoint")
    store = make_store(session, clock, code="LEDG")
    product = make_product(session, clock, store, sku="LEDG-1")
    service.record_movement(
        system_ctx(session, clock, store.id), product_id=product.id,
        movement_type=MovementType.RECEIVED, quantity_delta=10, reason=None,
    )  # fmt: skip
    session.flush()
    yield owner_conn, store, product, session
    session.close()


def test_verify_ledger_clean(owner_world):
    conn, store, _, _ = owner_world
    assert verify_ledger(conn) == []
    assert verify_ledger(conn, store.id) == []


def test_verify_ledger_reports_corrupted_balance(owner_world):
    conn, store, product, _ = owner_world
    conn.execute(text("update stock_balances set quantity = quantity + 1"))
    assert verify_ledger(conn, store.id) == [
        LedgerMismatch(store.id, product.id, balance=11, ledger_sum=10)
    ]
    assert verify_ledger(conn, uuid4()) == []


def test_verify_ledger_balance_without_movements(owner_world):
    conn, store, _, session = owner_world
    other = make_product(session, system_clock(), store, sku="LEDG-2")
    session.flush()
    conn.execute(
        text("insert into stock_balances values (:s, :p, 0, now())"),
        {"s": store.id, "p": other.id},
    )
    assert verify_ledger(conn, store.id) == []  # zero balance, no movements: fine
    conn.execute(
        text("update stock_balances set quantity = 3 where product_id = :p"), {"p": other.id}
    )
    assert verify_ledger(conn, store.id) == [LedgerMismatch(store.id, other.id, 3, 0)]


def test_verify_ledger_movements_without_balance(owner_world):
    conn, store, product, _ = owner_world
    conn.execute(text("delete from stock_balances"))
    assert verify_ledger(conn, store.id) == [LedgerMismatch(store.id, product.id, 0, 10)]


def test_verify_ledger_tampered_as_app_role(db, clock, setup):
    _, store, product = setup
    service.record_movement(
        system_ctx(db, clock, store.id), product_id=product.id,
        movement_type=MovementType.RECEIVED, quantity_delta=4, reason=None,
    )  # fmt: skip
    db.execute(text("update stock_balances set quantity = quantity + 1"))
    assert verify_ledger(db.connection(), store.id) == [LedgerMismatch(store.id, product.id, 5, 4)]


def system_clock():
    from datetime import UTC, datetime

    from supermarket.core.clock import FixedClock

    return FixedClock(datetime(2026, 12, 18, 10, 0, tzinfo=UTC))


def test_movements_show_creator_username_and_null_for_system(setup, db, clock):
    manager, store, product = setup
    adjust(manager, product, "count_correction", 4, "by manager")
    clock.advance(timedelta(minutes=1))
    service.record_movement(
        system_ctx(db, clock, store.id),
        product_id=product.id,
        movement_type=MovementType.RECEIVED,
        quantity_delta=2,
        reason="system",
    )
    items = manager.get(f"/api/stock/{product.id}/movements").json()["items"]
    assert [i["quantity_delta"] for i in items] == [2, 4]  # the join drops no row
    assert items[0]["created_by"] is None and items[0]["created_by_username"] is None
    creator = db.get(
        User,
        db.scalars(select(StockMovement).where(StockMovement.reason == "by manager"))
        .one()
        .created_by,
    )
    assert items[1]["created_by_username"] == creator.username


def test_the_stock_of_one_product(client_as, db, clock):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    one = make_product(db, clock, store, sku="A1")
    make_product(db, clock, store, sku="A12")
    page = manager.get("/api/stock", params={"product_id": str(one.id)}).json()
    assert [r["sku"] for r in page["items"]] == ["A1"]
