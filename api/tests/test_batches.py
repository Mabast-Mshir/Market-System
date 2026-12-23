"""Batches beside the stock ledger, and which products track expiry."""

import random
import threading
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from factories import (
    assert_purged,
    make_product,
    make_store,
    purge_store,
    system_ctx,
)
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from supermarket.audit.models import AuditLog
from supermarket.catalogue import service as catalogue
from supermarket.stock import service
from supermarket.stock.batches import NewBatch, tracks_expiry
from supermarket.stock.ledger_check import LedgerMismatch, verify_ledger
from supermarket.stock.models import StockBalance, StockBatch, StockBatchEntry
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store

JAN, FEB, MAR = date(2027, 1, 10), date(2027, 2, 10), date(2027, 3, 10)


def move(ctx, product_id, movement_type, delta, **kwargs):
    return service.record_movement(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=delta,
        reason=None,
        **kwargs,
    )


def deliver(ctx, product_id, quantity, expiry, lot=None) -> UUID:
    """Receive a batch; returns its id."""
    movement = move(
        ctx, product_id, MovementType.RECEIVED, quantity, new_batch=NewBatch(lot, expiry)
    )
    return ctx.session.scalars(
        select(StockBatchEntry.batch_id)
        .where(StockBatchEntry.movement_id == movement.id)
        .distinct()
    ).one()


def remaining(session, product_id) -> dict[date, int]:
    """Expiry date -> what is left, read from the database (one batch per date)."""
    rows = session.execute(
        select(StockBatch.expiry_date, StockBatch.quantity_remaining).where(
            StockBatch.product_id == product_id
        )
    ).all()
    assert len({r[0] for r in rows}) == len(rows)
    return {d: q for d, q in rows}


def entries(session, batch_id) -> list[int]:
    return list(
        session.scalars(
            select(StockBatchEntry.quantity_delta)
            .where(StockBatchEntry.batch_id == batch_id)
            .order_by(StockBatchEntry.id)
        )
    )


def on_hand(session, product_id) -> int:
    return session.scalar(
        select(StockBalance.quantity).where(StockBalance.product_id == product_id)
    )


@pytest.fixture
def world(db, clock, client_as):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store)
    return manager, store, product, system_ctx(db, clock, store.id)


# ---- drawing ----------------------------------------------------------------------------


def test_sale_draws_earliest_expiry_first(world, db, clock):
    _, store, product, ctx = world
    late = deliver(ctx, product.id, 5, MAR, "L-3")
    early = deliver(ctx, product.id, 5, JAN)
    move(ctx, product.id, MovementType.OPENING_BALANCE, 4)  # no known batch
    sold = move(ctx, product.id, MovementType.SOLD, -7)
    assert remaining(db, product.id) == {JAN: 0, MAR: 3}
    assert (entries(db, early), entries(db, late)) == ([5, -5], [5, -2])
    rows = db.scalars(select(StockBatchEntry).where(StockBatchEntry.movement_id == sold.id)).all()
    assert {r.occurred_at for r in rows} == {sold.occurred_at}
    # past the batches, the rest comes from the stock with no known batch, then below zero
    move(ctx, product.id, MovementType.SOLD, -10)
    assert remaining(db, product.id) == {JAN: 0, MAR: 0}
    assert on_hand(db, product.id) == -3
    assert verify_ledger(db.connection(), store.id) == []
    batch = db.get(StockBatch, late)
    assert (batch.lot_code, batch.quantity_received, batch.received_at) == ("L-3", 5, clock.now())
    assert db.get(StockBatch, early).lot_code is None


def test_named_batch_is_drawn_first_then_fefo(world, db):
    _, _, product, ctx = world
    deliver(ctx, product.id, 2, JAN)
    deliver(ctx, product.id, 2, FEB)
    named = deliver(ctx, product.id, 2, MAR)
    move(ctx, product.id, MovementType.DAMAGED, -1, batch_id=named)
    assert remaining(db, product.id) == {JAN: 2, FEB: 2, MAR: 1}
    move(ctx, product.id, MovementType.SOLD, -2, batch_id=named)
    assert remaining(db, product.id) == {JAN: 1, FEB: 2, MAR: 0}
    move(ctx, product.id, MovementType.SOLD, -2, batch_id=named)  # empty: falls through
    assert remaining(db, product.id) == {JAN: 0, FEB: 1, MAR: 0}


def test_a_batch_of_another_product_or_store_is_never_drawn(world, db, clock):
    _, store, product, ctx = world
    other = make_product(db, clock, store, sku="P2")
    foreign = deliver(ctx, other.id, 5, JAN)
    second = system_ctx(db, clock, make_store(db, clock, code="TWO").id)
    elsewhere = deliver(second, product.id, 5, FEB)
    deliver(ctx, product.id, 5, MAR)
    for batch_id in (foreign, elsewhere, uuid4()):
        move(ctx, product.id, MovementType.SOLD, -1, batch_id=batch_id)
    assert remaining(db, other.id) == {JAN: 5}
    assert remaining(db, product.id) == {FEB: 5, MAR: 2}


def test_expired_batch_never_blocks_a_sale(world, db, clock):
    _, _, product, ctx = world
    deliver(ctx, product.id, 3, clock.now().date() - timedelta(days=30))
    deliver(ctx, product.id, 3, MAR)
    move(ctx, product.id, MovementType.SOLD, -4)
    assert list(remaining(db, product.id).values()) == [0, 2]
    assert on_hand(db, product.id) == 2


def test_receipt_into_negative_stock_reduces_the_batch(world, db):
    _, store, product, ctx = world
    move(ctx, product.id, MovementType.SOLD, -4)
    part = deliver(ctx, product.id, 10, JAN)
    assert (on_hand(db, product.id), remaining(db, product.id)) == (6, {JAN: 6})
    assert entries(db, part) == [10, -4]  # the shortfall is its own entry
    assert db.get(StockBatch, part).quantity_received == 10
    # a delivery that does not even reach zero opens an empty batch
    move(ctx, product.id, MovementType.SOLD, -20)
    gone = deliver(ctx, product.id, 5, FEB)
    assert (on_hand(db, product.id), remaining(db, product.id)) == (-9, {JAN: 0, FEB: 0})
    assert entries(db, gone) == [5, -5]
    # exactly up to zero
    level = deliver(ctx, product.id, 9, MAR)
    assert (on_hand(db, product.id), entries(db, level)) == (0, [9, -9])
    assert verify_ledger(db.connection(), store.id) == []


def test_stock_coming_in_without_a_batch_changes_no_batch(world, db):
    _, _, product, ctx = world
    batch = deliver(ctx, product.id, 5, JAN)
    for movement_type in (
        MovementType.CUSTOMER_RETURN,
        MovementType.COUNT_CORRECTION,
        MovementType.OPENING_BALANCE,
        MovementType.RECEIVED,
        MovementType.TRANSFER_IN,
    ):
        move(ctx, product.id, movement_type, 2)
    assert entries(db, batch) == [5]
    assert on_hand(db, product.id) == 15


def give_back(ctx, product_id, quantity):
    return move(ctx, product_id, MovementType.CUSTOMER_RETURN, quantity)


def test_wasted_return_draws_from_no_batch(world, db):
    """The returned units are thrown away themselves: the batch they were sold from does not
    change again, also when the stock is at or below zero."""
    _, store, product, ctx = world
    batch = deliver(ctx, product.id, 10, JAN)
    move(ctx, product.id, MovementType.SOLD, -2)

    def waste_two():
        returned = give_back(ctx, product.id, 2)
        move(ctx, product.id, MovementType.DAMAGED, -2, wasted_return=returned)
        assert verify_ledger(db.connection(), store.id) == []

    waste_two()
    assert (on_hand(db, product.id), entries(db, batch)) == (8, [10, -2])
    assert remaining(db, product.id) == {JAN: 8}
    for sold, left in ((8, 0), (1, -1), (4, -5)):
        move(ctx, product.id, MovementType.SOLD, -sold)
        waste_two()
        assert (on_hand(db, product.id), entries(db, batch)) == (left, [10, -2, -8])


def test_wasted_return_is_refused_where_the_batches_could_break(world, db, clock):
    _, store, product, ctx = world
    other = make_product(db, clock, store, sku="P2")
    batch = deliver(ctx, product.id, 10, JAN)

    def refused(
        returned, movement_type=MovementType.DAMAGED, delta=-2, product_id=product.id, **kw
    ):
        before = db.scalar(text("select count(*) from stock_movements"))
        with pytest.raises(ValueError, match="wasted_return"):
            move(ctx, product_id, movement_type, delta, wasted_return=returned, **kw)
        assert db.scalar(text("select count(*) from stock_movements")) == before

    returned = give_back(ctx, product.id, 2)
    for movement_type in MovementType:
        if movement_type != MovementType.DAMAGED:
            refused(returned, movement_type)
    refused(returned, delta=-3)
    refused(returned, delta=-1)
    refused(returned, product_id=other.id)
    refused(returned, batch_id=batch)
    move(ctx, product.id, MovementType.DAMAGED, -2, wasted_return=returned)
    refused(returned)  # only once
    refused(move(ctx, product.id, MovementType.OPENING_BALANCE, 2))  # not a return

    # another movement came in between
    returned = give_back(ctx, product.id, 2)
    move(ctx, product.id, MovementType.SOLD, -1)
    refused(returned)

    # the return belongs to an earlier transaction, or was rolled back
    returned = give_back(ctx, product.id, 2)
    db.commit()
    refused(returned)
    savepoint = db.begin_nested()
    returned = give_back(ctx, product.id, 2)
    savepoint.rollback()
    refused(returned)
    assert verify_ledger(db.connection(), store.id) == []


def test_new_batch_and_batch_id_only_where_they_make_sense(world, db):
    _, _, product, ctx = world
    with pytest.raises(ValueError, match="new_batch"):
        move(ctx, product.id, MovementType.CUSTOMER_RETURN, 1, new_batch=NewBatch(None, JAN))
    with pytest.raises(ValueError, match="batch_id"):
        move(ctx, product.id, MovementType.RECEIVED, 1, batch_id=uuid4())
    assert db.scalar(text("select count(*) from stock_balances")) == 0


def test_invariant_holds_after_every_movement(world, db):
    """0 <= sum of the open batches <= max(balance, 0), whatever happens in whatever order."""
    _, store, product, ctx = world
    rng = random.Random(28)
    out = [
        MovementType.SOLD,
        MovementType.SUPPLIER_RETURN,
        MovementType.DAMAGED,
        MovementType.EXPIRED,
        MovementType.UNKNOWN_LOSS,
        MovementType.TRANSFER_OUT,
        MovementType.COUNT_CORRECTION,
    ]
    back = [
        MovementType.CUSTOMER_RETURN,
        MovementType.COUNT_CORRECTION,
        MovementType.OPENING_BALANCE,
        MovementType.TRANSFER_IN,
        MovementType.RECEIVED,
    ]
    known: list[UUID] = []
    held = balance = 0
    seen: set[str] = set()
    for step in range(400):
        roll = rng.random()
        if roll < 0.05:
            quantity = rng.randint(1, 8)
            returned = give_back(ctx, product.id, quantity)
            move(ctx, product.id, MovementType.DAMAGED, -quantity, wasted_return=returned)
            quantity = 0
            expected = held
            seen.add("wasted return")
        elif roll < 0.2:
            quantity = rng.randint(1, 30)
            expiry = JAN + timedelta(days=rng.randint(0, 5))
            known.append(deliver(ctx, product.id, quantity, expiry))
            expected = held + max(0, min(quantity, balance + quantity))
            seen.add("short delivery" if balance < 0 else "delivery")
        elif roll < 0.35:
            quantity = rng.randint(1, 8)
            movement_type = rng.choice(back)
            move(ctx, product.id, movement_type, quantity)
            expected = held
            seen.add(f"+{movement_type}")
        else:
            movement_type = rng.choice(out)
            size = rng.randint(1, 9 if rng.random() < 0.9 else 60)
            quantity = -size
            named = rng.choice(known) if known and rng.random() < 0.3 else None
            move(ctx, product.id, movement_type, quantity, batch_id=named)
            expected = held - min(size, held)  # batches give all they can
            seen.add(f"-{movement_type}")
        balance += quantity
        rows = db.execute(
            select(StockBatch.quantity_remaining, StockBatch.quantity_received).where(
                StockBatch.product_id == product.id
            )
        ).all()
        held = sum(r[0] for r in rows)
        assert all(0 <= left <= received for left, received in rows), step
        assert 0 <= held <= max(balance, 0), step
        assert held == expected, step
        assert on_hand(db, product.id) == balance, step
        assert verify_ledger(db.connection(), store.id) == [], step
    assert len(seen) == 3 + len(out) + len(back), seen  # every kind of step happened


# ---- cost of a movement -------------------------------------------------------------------


def test_statements_per_movement_with_batches(world, db):
    """The till calls record_movement once per sale line: keep its round trips pinned."""
    _, _, product, ctx = world
    seen: list[str] = []

    def count(_conn, _cursor, statement, *_):
        seen.append(statement)

    def cost(movement_type, delta, **kwargs) -> int:
        seen.clear()
        move(ctx, product.id, movement_type, delta, **kwargs)
        return len(seen)

    move(ctx, product.id, MovementType.OPENING_BALANCE, 1)
    connection = db.connection()
    event.listen(connection, "before_cursor_execute", count)
    try:
        assert cost(MovementType.SOLD, -1) == 3  # no open batch: as before batches
        assert cost(MovementType.SOLD, -1, batch_id=uuid4()) == 3
        assert cost(MovementType.RECEIVED, 9, new_batch=NewBatch(None, JAN)) == 5
        assert cost(MovementType.RECEIVED, 9, new_batch=NewBatch(None, FEB)) == 5
        batch = db.scalars(select(StockBatch.id).where(StockBatch.expiry_date == FEB)).one()
        assert cost(MovementType.CUSTOMER_RETURN, 1) == 3
        assert cost(MovementType.SOLD, -1) == 6
        returned = move(ctx, product.id, MovementType.CUSTOMER_RETURN, 1)
        assert cost(MovementType.DAMAGED, -1, wasted_return=returned) == 3
        assert cost(MovementType.SOLD, -1, batch_id=batch) == 6
        assert cost(MovementType.SOLD, -12) == 6  # over both batches
    finally:
        event.remove(connection, "before_cursor_execute", count)


# ---- who tracks expiry --------------------------------------------------------------------


def test_category_setting_is_inherited_and_overridden(world, db, clock):
    manager, store, _, ctx = world
    food = catalogue.get_or_create_category_path(ctx, ["Food"])
    dairy = catalogue.get_or_create_category_path(ctx, ["Food", "Dairy"])
    milk = catalogue.get_or_create_category_path(ctx, ["Food", "Dairy", "Milk"])

    def add(sku, category, **extra):
        r = manager.post(
            "/api/products",
            json={
                "sku": sku,
                "name": {"en": sku},
                "unit_type": "each",
                "tax_class_code": "STD",
                "category_id": str(category.id) if category else None,
                **extra,
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["track_expiry"] is extra.get("track_expiry")
        return UUID(r.json()["id"])

    def set_category(category, value):
        r = manager.patch(f"/api/categories/{category.id}", json={"track_expiry": value})
        assert r.status_code == 200, r.text
        assert r.json() == {
            "id": str(category.id),
            "parent_id": str(category.parent_id) if category.parent_id else None,
            "name": category.name,
            "track_expiry": value,
        }

    loose, inherits = add("LOOSE", None), add("INHERITS", milk)
    on, off = add("ON", None, track_expiry=True), add("OFF", milk, track_expiry=False)
    ids = [loose, inherits, on, off]

    def tracked() -> list[bool]:
        found = tracks_expiry(db, ids)
        return [found[i] for i in ids]

    assert tracked() == [False, False, True, False]
    set_category(food, True)
    assert tracked() == [False, True, True, False]
    set_category(dairy, False)  # the nearest ancestor with a setting wins
    assert tracked() == [False, False, True, False]
    set_category(milk, True)
    assert tracked() == [False, True, True, False]
    set_category(milk, None)
    assert tracked() == [False, False, True, False]
    r = manager.patch(f"/api/products/{off}", json={"track_expiry": None})
    assert r.json()["track_expiry"] is None
    set_category(dairy, None)
    assert tracked() == [False, True, True, True]
    listed = {c["id"]: c["track_expiry"] for c in manager.get("/api/categories").json()}
    assert listed == {str(food.id): True, str(dairy.id): None, str(milk.id): None}


def test_a_category_cycle_does_not_hang(owner_conn, clock):
    """The API cannot make one, but a corrupt tree must still give an answer."""
    session = Session(bind=owner_conn, join_transaction_mode="create_savepoint")
    store = make_store(session, clock, code="CYCLE")
    product = make_product(session, clock, store, sku="CYCLE-1")
    ctx = system_ctx(session, clock, store.id)
    top = catalogue.get_or_create_category_path(ctx, ["Food"])
    low = catalogue.get_or_create_category_path(ctx, ["Food", "Dairy"])
    product.category_id = low.id
    top.parent_id = low.id
    session.flush()
    assert tracks_expiry(session, [product.id]) == {product.id: False}
    top.track_expiry = True
    session.flush()
    assert tracks_expiry(session, [product.id]) == {product.id: True}
    session.close()


def test_tracks_expiry_takes_two_queries(world, db, clock):
    _, store, product, _ = world
    others = [make_product(db, clock, store, sku=f"T{n}").id for n in range(3)]
    seen: list[str] = []

    def count(_conn, _cursor, statement, *_):
        seen.append(statement)

    connection = db.connection()
    event.listen(connection, "before_cursor_execute", count)
    try:
        assert tracks_expiry(db, []) == {}
        assert not seen
        assert tracks_expiry(db, [product.id, *others, uuid4()]) == dict.fromkeys(
            [product.id, *others], False
        )
    finally:
        event.remove(connection, "before_cursor_execute", count)
    assert len(seen) == 2


def test_tracking_changes_are_audited_and_need_catalogue_edit(world, db, client_as):
    manager, _, product, ctx = world
    food = catalogue.get_or_create_category_path(ctx, ["Food"])
    url = f"/api/categories/{food.id}"
    cashier = client_as("cashier")
    assert cashier.patch(url, json={"track_expiry": True}).status_code == 403
    assert manager.patch(url, json={"track_expiry": True}).status_code == 200
    assert manager.patch(url, json={}).status_code == 422
    assert manager.patch(url, json={"track_expiry": True, "name": {}}).status_code == 422
    missing = manager.patch(f"/api/categories/{uuid4()}", json={"track_expiry": True})
    assert missing.status_code == 404
    assert (
        manager.patch(f"/api/products/{product.id}", json={"track_expiry": True}).status_code == 200
    )

    def trail(action):
        return db.scalars(select(AuditLog).where(AuditLog.action == action)).one()

    changed = trail("category.updated")
    assert (changed.entity_type, changed.entity_id) == ("category", str(food.id))
    assert (changed.before, changed.after) == ({"track_expiry": None}, {"track_expiry": True})
    changed = trail("product.updated")
    assert (changed.before["track_expiry"], changed.after["track_expiry"]) == (None, True)
    # a patch that does not name it leaves it alone
    r = manager.patch(f"/api/products/{product.id}", json={"brand": "X"})
    assert r.json()["track_expiry"] is True


def test_product_that_stops_tracking_still_sells_its_batches_first(world, db):
    manager, _, product, ctx = world
    url = f"/api/products/{product.id}"
    assert manager.patch(url, json={"track_expiry": True}).status_code == 200
    batch = deliver(ctx, product.id, 5, JAN)
    move(ctx, product.id, MovementType.OPENING_BALANCE, 5)
    assert manager.patch(url, json={"track_expiry": False}).status_code == 200
    assert (on_hand(db, product.id), entries(db, batch)) == (10, [5])
    move(ctx, product.id, MovementType.SOLD, -3)
    assert remaining(db, product.id) == {JAN: 2}


# ---- the ledger check ---------------------------------------------------------------------


def test_ledger_check_finds_a_broken_batch(owner_conn, clock):
    session = Session(bind=owner_conn, join_transaction_mode="create_savepoint")
    store = make_store(session, clock, code="BLEDG")
    product = make_product(session, clock, store, sku="BLEDG-1")
    ctx = system_ctx(session, clock, store.id)
    batch = deliver(ctx, product.id, 10, JAN)
    move(ctx, product.id, MovementType.SOLD, -3)
    session.flush()
    assert verify_ledger(owner_conn) == []
    update = text("update stock_batches set quantity_remaining = :q where id = :b")

    # what is left differs from the entries
    owner_conn.execute(update, {"q": 6, "b": batch})
    broken = LedgerMismatch(store.id, product.id, 6, 7, kind="batch", batch_id=batch)
    assert verify_ledger(owner_conn, store.id) == [broken]
    assert verify_ledger(owner_conn) == [broken]
    assert verify_ledger(owner_conn, uuid4()) == []

    # the batches hold more than the stock
    owner_conn.execute(update, {"q": 7, "b": batch})
    owner_conn.execute(text("update stock_balances set quantity = 5"))
    owner_conn.execute(
        text("update stock_movements set quantity_delta = -5 where quantity_delta < 0")
    )
    over = LedgerMismatch(store.id, product.id, 5, 7, kind="batches_over_stock")
    assert verify_ledger(owner_conn, store.id) == [over]

    # the same with no balance row, or a negative one: nothing may be left in a batch
    owner_conn.execute(text("update stock_balances set quantity = -1"))
    owner_conn.execute(
        text("update stock_movements set quantity_delta = -11 where quantity_delta < 0")
    )
    assert verify_ledger(owner_conn, store.id) == [
        LedgerMismatch(store.id, product.id, -1, 7, kind="batches_over_stock")
    ]
    owner_conn.execute(text("delete from stock_balances"))
    owner_conn.execute(text("delete from stock_movements"))
    assert verify_ledger(owner_conn, store.id) == [
        LedgerMismatch(store.id, product.id, 0, 7, kind="batches_over_stock")
    ]

    # a batch without entries
    owner_conn.execute(text("delete from stock_batch_entries"))
    assert LedgerMismatch(store.id, product.id, 7, 0, kind="batch", batch_id=batch) in (
        verify_ledger(owner_conn, store.id)
    )
    session.close()


# ---- schema -------------------------------------------------------------------------------


def test_batch_entries_insert_only(world, db):
    _, _, product, ctx = world
    batch = deliver(ctx, product.id, 5, JAN)
    for sql in (
        "update stock_batch_entries set quantity_delta = 1",
        "delete from stock_batch_entries",
        "delete from stock_batches",
        "update stock_batches set expiry_date = '2030-01-01'",
        "update stock_batches set quantity_received = 9",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            with db.begin_nested():
                db.execute(text(sql))
    assert entries(db, batch) == [5]


@pytest.mark.parametrize(
    ("column", "value"),
    [("quantity_received", 0), ("quantity_remaining", -1), ("lot_code", "x" * 61)],
)
def test_batch_checks(world, db, column, value):
    _, store, product, _ = world
    values = {"lot_code": None, "quantity_received": 1, "quantity_remaining": 1} | {column: value}
    with pytest.raises(IntegrityError, match=f"stock_batches_{column}"):
        db.execute(
            text(
                "insert into stock_batches (id, store_id, product_id, lot_code, expiry_date, "
                "received_at, quantity_received, quantity_remaining) values (gen_random_uuid(), "
                ":s, :p, :lot_code, '2027-01-01', now(), :quantity_received, :quantity_remaining)"
            ),
            {"s": store.id, "p": product.id, **values},
        )


def test_batch_entry_cannot_be_zero(world, db):
    _, _, product, ctx = world
    batch = deliver(ctx, product.id, 5, JAN)
    with pytest.raises(IntegrityError, match="stock_batch_entries_quantity_delta"):
        db.execute(
            text(
                "insert into stock_batch_entries (id, batch_id, movement_id, occurred_at, "
                "quantity_delta) values (gen_random_uuid(), :b, gen_random_uuid(), now(), 0)"
            ),
            {"b": batch},
        )


# ---- concurrency --------------------------------------------------------------------------


@pytest.mark.concurrency
@pytest.mark.parametrize("opening", [0, 8], ids=["no balance row", "balance row"])
def test_sale_waiting_for_a_delivery_draws_its_batch(owner_engine, app_engine, clock, opening):
    """The sale started before the delivery was committed. Once it has the balance lock it must
    see the new batch, or the batch would hold more than the stock."""
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCWT")
            product = make_product(setup, clock, store, sku="CONCWT-1")
            ids.update(store=store.id, product=product.id)
            if opening:
                move(
                    system_ctx(setup, clock, store.id),
                    product.id,
                    MovementType.OPENING_BALANCE,
                    opening,
                )
            setup.commit()
        errors: list[BaseException] = []

        def sell() -> None:
            try:
                with Session(app_engine) as s:
                    move(system_ctx(s, clock, ids["store"]), ids["product"], MovementType.SOLD, -4)
                    s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        thread = threading.Thread(target=sell)
        with Session(app_engine) as s:
            deliver(system_ctx(s, clock, ids["store"]), ids["product"], 10, JAN)
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), errors or "the sale must wait for the delivery"
            s.commit()
        thread.join(timeout=30)
        assert not thread.is_alive() and not errors, errors
        with Session(app_engine) as check:
            assert remaining(check, ids["product"]) == {JAN: 6}
            assert on_hand(check, ids["product"]) == opening + 6
            assert verify_ledger(check.connection(), ids["store"]) == []
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONCWT-1"], tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCWT-1"], tax_codes=["STD"])


@pytest.mark.concurrency
def test_delivery_and_sale_waiting_for_a_sale_see_what_it_left(owner_engine, app_engine, clock):
    """An uncommitted sale empties the batch and takes the stock below zero. A delivery and a
    second sale wait for it; whichever goes next, the result is the same."""
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCRV")
            product = make_product(setup, clock, store, sku="CONCRV-1")
            ids.update(store=store.id, product=product.id)
            deliver(system_ctx(setup, clock, store.id), product.id, 3, JAN)
            setup.commit()
        errors: list[BaseException] = []

        def run(work) -> None:
            try:
                with Session(app_engine) as s:
                    work(system_ctx(s, clock, ids["store"]))
                    s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        def sell(ctx) -> None:
            move(ctx, ids["product"], MovementType.SOLD, -4)

        def receive(ctx) -> None:
            deliver(ctx, ids["product"], 10, FEB)

        threads = [threading.Thread(target=run, args=(work,)) for work in (receive, sell)]
        with Session(app_engine) as s:
            move(system_ctx(s, clock, ids["store"]), ids["product"], MovementType.SOLD, -5)
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=1)
                assert t.is_alive(), errors or "it must wait for the first sale"
            s.commit()
        for t in threads:
            t.join(timeout=30)
        assert not any(t.is_alive() for t in threads) and not errors, errors
        with Session(app_engine) as check:
            assert on_hand(check, ids["product"]) == 4
            assert remaining(check, ids["product"]) == {JAN: 0, FEB: 4}
            assert verify_ledger(check.connection(), ids["store"]) == []
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONCRV-1"], tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCRV-1"], tax_codes=["STD"])


@pytest.mark.concurrency
def test_concurrent_sales_and_receipt_keep_batches_consistent(owner_engine, app_engine, clock):
    """Two tills sell the last units of a batch while deliveries are posted, over two products
    taken in the same order: nothing deadlocks and no batch goes below zero."""
    skus = ["CONCBA-1", "CONCBA-2"]
    rounds = 25
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCBA")
            products = sorted(make_product(setup, clock, store, sku=s).id for s in skus)
            ids.update(store=store.id, products=products)
            for product_id in products:
                deliver(system_ctx(setup, clock, store.id), product_id, 3, JAN)
            setup.commit()

        errors: list[BaseException] = []
        barrier = threading.Barrier(3)

        def worker(delta: int) -> None:
            try:
                with Session(app_engine) as s:
                    ctx = system_ctx(s, clock, ids["store"])
                    barrier.wait(timeout=10)
                    for n in range(rounds):
                        for product_id in ids["products"]:
                            if delta < 0:
                                move(ctx, product_id, MovementType.SOLD, delta)
                            else:
                                deliver(ctx, product_id, delta, FEB + timedelta(days=n))
                        s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(d,)) for d in (-2, -2, 4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert not any(t.is_alive() for t in threads)
        assert not errors, errors

        with Session(app_engine) as check:
            assert verify_ledger(check.connection(), ids["store"]) == []
            for product_id in ids["products"]:
                assert on_hand(check, product_id) == 3
                assert 0 <= sum(remaining(check, product_id).values()) <= 3
    finally:
        purge_store(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])
