"""What is about to expire, waste by batch, and reduced stickers made from a batch."""

import dataclasses
import json
import time
from base64 import urlsafe_b64encode
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import API_DIR, login
from factories import (
    assert_replay,
    device,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    make_user,
    open_shift_api,
    set_price,
    sign_in,
    system_ctx,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from test_batches import deliver, move, on_hand, remaining, world  # noqa: F401 - a fixture
from test_delivery_corrections import correct, corrector, delivered, posted_line
from test_goods_in import world as supplied  # noqa: F401 - a fixture
from test_goods_in_concurrency import seller, shop  # noqa: F401 - shop is a fixture
from test_markdowns import clerk_ctx, make, ok_scan
from test_purchase_orders import beside, committed, ok  # noqa: F401 - committed is a fixture
from test_returns import refund, staff
from test_sales import add, cash, complete, product, setup
from test_schema_checks import _scratch_db
from test_suppliers import audits, error
from test_supply_import import full_ctx

from supermarket.app import create_app
from supermarket.catalogue.models import Category
from supermarket.checkout import sale_service
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.pricing import markdown_service as markdowns
from supermarket.pricing.markdown_models import Markdown, MarkdownLabel
from supermarket.stock import service
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import (
    StockAdjustmentKey,
    StockBalance,
    StockBatch,
    StockBatchEntry,
    StockMovement,
)
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store

URL = "/api/stock/expiring"
TODAY = date(2026, 12, 18)  # the business day of the clock fixture
SOON, LATER = TODAY + timedelta(days=2), TODAY + timedelta(days=20)


def day(offset):
    return TODAY + timedelta(days=offset)


def adjusting(client, product_id, delta, movement_type="damaged", key=None, **extra):
    sent = {
        "product_id": str(product_id),
        "movement_type": movement_type,
        "quantity_delta": delta,
        "reason": "Broken",
        "idempotency_key": str(key or uuid4()),
    }
    return client.post("/api/stock/adjustments", json=sent | extra)


def made(response):
    assert response.status_code == 201, response.text
    return response.json()


def movements(db):
    return db.scalar(select(func.count()).select_from(StockMovement))


# ---- the list -----------------------------------------------------------------------------


def test_expiring_list_order_and_window(world, db, clock):  # noqa: F811
    manager, store, first, ctx = world
    second = make_product(db, clock, store, sku="P2", unit_type="weight")
    a = deliver(ctx, first.id, 5, day(3), "A")
    b = deliver(ctx, second.id, 2500, day(-2), "B")
    c = deliver(ctx, first.id, 4, day(0))
    d = deliver(ctx, first.id, 4, day(4))
    gone = deliver(ctx, first.id, 1, day(-9))
    move(ctx, first.id, MovementType.EXPIRED, -1, batch_id=gone)
    abroad = make_store(db, clock, code="EXP2")
    deliver(system_ctx(db, clock, abroad.id), first.id, 9, day(0))

    page = ok(manager.get(URL))  # the store's setting: 3 days
    assert [(i["batch_id"], i["days_left"]) for i in page["items"]] == [
        (str(b), -2),
        (str(c), 0),
        (str(a), 3),
    ]
    assert (page["days"], page["next_cursor"]) == (3, None)
    assert page["items"][0] == {
        "batch_id": str(b),
        "product_id": str(second.id),
        "sku": "P2",
        "name": {"en": "Product P2"},
        "unit_type": "weight",
        "lot_code": "B",
        "expiry_date": day(-2).isoformat(),
        "days_left": -2,
        "quantity_remaining": 2500,
        "value_minor": None,  # its cost is unknown
    }
    wider = ok(manager.get(URL, params={"days": 4}))
    assert [i["batch_id"] for i in wider["items"]][-1] == str(d) and wider["days"] == 4
    assert len(ok(manager.get(URL, params={"days": 0}))["items"]) == 2
    for days in (-1, 61):
        assert manager.get(URL, params={"days": days}).status_code == 422


def test_expiring_pages_without_gaps(world, db, clock):  # noqa: F811
    manager, store, first, ctx = world
    second = make_product(db, clock, store, sku="P2")
    for offset in (1, 0, 1):
        for p in (first, second):
            deliver(ctx, p.id, 1, day(offset))
    whole = [i["batch_id"] for i in ok(manager.get(URL))["items"]]
    expected = db.scalars(
        select(StockBatch.id).order_by(StockBatch.expiry_date, StockBatch.product_id, StockBatch.id)
    )
    assert whole == [str(i) for i in expected] and len(whole) == 6
    seen, cursor = [], None
    while True:
        params = {"limit": 1} | ({"cursor": cursor} if cursor else {})
        page = ok(manager.get(URL, params=params))
        seen += [i["batch_id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == whole
    for bad in (
        "x",
        urlsafe_b64encode(b"[1]").decode(),
        urlsafe_b64encode(json.dumps(["2026-13-01", str(uuid4()), str(uuid4())]).encode()).decode(),
        urlsafe_b64encode(json.dumps(["2026-12-01", "x", str(uuid4())]).encode()).decode(),
    ):
        error(manager.get(URL, params={"cursor": bad}), 422, "invalid_cursor")


def test_window_uses_the_business_day(world, db, clock, client_as):  # noqa: F811
    """The store closes its day at 04:00 in Baghdad, which is 01:00 UTC."""
    _, _, p, ctx = world
    deliver(ctx, p.id, 1, day(1))
    get_checkout_settings(db, ctx.store_id).expiry_alert_days = 0
    db.flush()
    clock.set(datetime(2026, 12, 19, 0, 59, tzinfo=UTC))  # already the 19th on the calendar
    manager = client_as("manager")
    assert ok(manager.get(URL))["items"] == []
    assert ok(manager.get(f"{URL}/count")) == {"count": 0, "days": 0}
    clock.set(datetime(2026, 12, 19, 1, 0, tzinfo=UTC))
    assert [i["days_left"] for i in ok(manager.get(URL))["items"]] == [0]
    assert ok(manager.get(f"{URL}/count")) == {"count": 1, "days": 0}


def test_count_uses_the_stores_setting(world, db):  # noqa: F811
    manager, store, p, ctx = world
    for offset in (-5, 0, 3, 4, 10):
        deliver(ctx, p.id, 1, day(offset))
    assert ok(manager.get(f"{URL}/count")) == {"count": 3, "days": 3}
    get_checkout_settings(db, store.id).expiry_alert_days = 10
    db.flush()
    assert ok(manager.get(f"{URL}/count")) == {"count": 5, "days": 10}
    assert len(ok(manager.get(URL))["items"]) == 5


def test_category_filter_includes_subcategories(world, db, clock):  # noqa: F811
    manager, store, p, ctx = world
    dairy, bread = (
        Category(name={"en": name}, created_at=clock.now()) for name in ("Dairy", "Bread")
    )
    db.add_all([dairy, bread])
    db.flush()
    cheese = Category(name={"en": "Cheese"}, parent_id=dairy.id, created_at=clock.now())
    db.add(cheese)
    db.flush()
    blue = Category(name={"en": "Blue"}, parent_id=cheese.id, created_at=clock.now())
    db.add(blue)
    db.flush()
    skus = {}
    for sku, category in (("D", dairy), ("B", blue), ("R", bread)):
        made_ = make_product(db, clock, store, sku=sku)
        made_.category_id = category.id
        skus[deliver(ctx, made_.id, 1, day(0))] = sku
    deliver(ctx, p.id, 1, day(0))  # in no category

    def found(category_id):
        items = ok(manager.get(URL, params={"category_id": str(category_id)}))["items"]
        return {i["sku"] for i in items}

    assert found(dairy.id) == {"D", "B"}
    assert found(cheese.id) == {"B"} and found(bread.id) == {"R"}
    assert found(uuid4()) == set()


def test_value_hidden_without_costs_view(world, client_as):  # noqa: F811
    manager, _, p, ctx = world
    move(ctx, p.id, MovementType.RECEIVED, 4, unit_cost_micro=150_500_000)
    deliver(ctx, p.id, 3, day(0))
    assert [i["value_minor"] for i in ok(manager.get(URL))["items"]] == [452]  # 3 x 150.5
    seen = ok(client_as("stock_clerk").get(URL))["items"]
    assert [(i["quantity_remaining"], i["value_minor"]) for i in seen] == [(3, None)]


def test_expiring_needs_stock_view(world, client_as):  # noqa: F811
    cashier = client_as("cashier")
    error(cashier.get(URL), 403, "forbidden")
    error(cashier.get(f"{URL}/count"), 403, "forbidden")


def test_a_page_takes_one_query_whatever_its_length(world, db, clock):  # noqa: F811
    _, _, p, ctx = world
    store_id, product_id = ctx.store_id, p.id
    statements = []

    def seen(conn, cursor, statement, *args):
        statements.append(statement)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        for more in (1, 10):
            for _ in range(more):
                deliver(ctx, product_id, 1, day(0))
            statements.clear()
            page = service.list_expiring(db, store_id, TODAY, category_id=uuid4(), after=None)
            assert page.items == [] and len(statements) == 1
            statements.clear()
            page = service.list_expiring(db, store_id, TODAY, category_id=None, after=None)
            assert page.items and len(statements) == 1
            statements.clear()
            assert service.count_expiring(db, store_id, TODAY) == len(page.items)
            assert len(statements) == 1
    finally:
        event.remove(engine, "before_cursor_execute", seen)


# ---- goods without a known date -----------------------------------------------------------------

UNDATED = f"{URL}/undated"


def undated(client, **params):
    page = ok(client.get(UNDATED, params=params))
    return [(i["sku"], i["quantity"]) for i in page["items"]]


def test_goods_without_a_known_date(world, db, clock):  # noqa: F811
    """What the open batches do not cover, of products that track expiry: by their own setting,
    or by the nearest category that has one."""
    manager, store, p, ctx = world
    dairy, dry = (Category(name={"en": n}, created_at=clock.now()) for n in ("Dairy", "Dry"))
    dairy.track_expiry, dry.track_expiry = True, False
    db.add_all([dairy, dry])
    db.flush()
    cheese = Category(name={"en": "Cheese"}, parent_id=dairy.id, created_at=clock.now())
    db.add(cheese)
    db.flush()

    def product_in(sku, category=None, tracks=None, **extra):
        found = make_product(db, clock, store, sku=sku, **extra)
        found.category_id, found.track_expiry = category and category.id, tracks
        return found

    own = product_in("own", tracks=True)
    inherits = product_in("INHERITS", cheese, unit_type="weight")
    never, dry_goods = product_in("NEVER", cheese, tracks=False), product_in("DRY", dry)
    covered, below = product_in("COVERED", dairy), product_in("BELOW", dairy)
    for found in (own, inherits, never, dry_goods, p):
        move(ctx, found.id, MovementType.RECEIVED, 4, unit_cost_micro=2_000_000)
    deliver(ctx, own.id, 5, day(3))
    move(ctx, own.id, MovementType.CUSTOMER_RETURN, 1)
    deliver(ctx, covered.id, 3, day(3))
    move(ctx, below.id, MovementType.SOLD, -2)
    abroad = make_store(db, clock, code="EXP2")
    move(system_ctx(db, clock, abroad.id), covered.id, MovementType.RECEIVED, 9)
    db.flush()

    assert undated(manager) == [("INHERITS", 4), ("own", 5)]
    page = ok(manager.get(UNDATED, params={"limit": 1}))
    assert page["items"][0] == {
        "product_id": str(inherits.id),
        "sku": "INHERITS",
        "name": {"en": "Product INHERITS"},
        "unit_type": "weight",
        "quantity": 4,
        "being_counted": False,
        "value_minor": 8,
    }
    assert undated(manager, cursor=page["next_cursor"]) == [("own", 5)]
    assert undated(manager, category_id=str(dairy.id)) == [("INHERITS", 4)]
    # they are not in the number of the menu
    assert ok(manager.get(f"{URL}/count"))["count"] == 2
    error(manager.get(UNDATED, params={"cursor": "x"}), 422, "invalid_cursor")


def test_who_sees_how_much_has_no_date(world, db, clock, client_as):  # noqa: F811
    manager, store, p, ctx = world
    p.track_expiry = True
    move(ctx, p.id, MovementType.RECEIVED, 4, unit_cost_micro=2_000_000)
    clerk = client_as("stock_clerk")
    (seen,) = ok(clerk.get(UNDATED))["items"]
    assert (seen["quantity"], seen["being_counted"], seen["value_minor"]) == (4, False, None)
    ok(clerk.put(f"/api/stock-counts/{uuid4()}", json={"scope": "all"}))
    # Every counted product that tracks expiry, whether or not there is any without a date: being
    # on the list tells nothing. Also one that was never in stock.
    never = make_product(db, clock, store, sku="NEVER")
    dated = make_product(db, clock, store, sku="ALL-DATED")
    make_product(db, clock, store, sku="UNTRACKED")
    never.track_expiry = dated.track_expiry = True
    deliver(ctx, dated.id, 3, day(9))
    db.flush()
    page = ok(clerk.get(UNDATED, params={"limit": 2}))
    rest = ok(clerk.get(UNDATED, params={"cursor": page["next_cursor"]}))
    items = page["items"] + rest["items"]
    assert [i["sku"] for i in items] == ["ALL-DATED", "NEVER", p.sku]
    assert {(i["quantity"], i["being_counted"]) for i in items} == {(None, True)}
    hidden = items[-1]
    assert (hidden["quantity"], hidden["being_counted"], hidden["value_minor"]) == (
        None,
        True,
        None,
    )
    (known,) = ok(manager.get(UNDATED))["items"]
    assert (known["quantity"], known["being_counted"], known["value_minor"]) == (4, False, 8)
    error(client_as("cashier").get(UNDATED), 403, "forbidden")


def test_throwing_away_goods_without_a_known_date(world, db, client_as):  # noqa: F811
    """They come out of what the batches do not hold, however early the dates of those are."""
    manager, store, p, ctx = world
    p.track_expiry = True
    deliver(ctx, p.id, 5, day(-1))
    move(ctx, p.id, MovementType.CUSTOMER_RETURN, 4)
    refused = error(adjusting(manager, p.id, -5, undated=True), 409, "batch_short")
    assert refused["details"] == {"batch_id": None, "remaining": 4}
    key = uuid4()
    first = made(adjusting(manager, p.id, -3, "expired", key, undated=True))
    assert_replay(made(adjusting(manager, p.id, -3, "expired", key, undated=True)), first)
    # the same without saying so takes from the batch: it is another request
    error(adjusting(manager, p.id, -3, "expired", key), 409, "idempotency_conflict")
    assert remaining(db, p.id) == {day(-1): 5}
    assert undated(manager) == [(p.sku, 1)]
    assert verify_ledger(db.connection(), store.id) == []
    batch = db.scalar(select(StockBatch.id))
    error(
        adjusting(manager, p.id, -1, undated=True, batch_id=str(batch)), 422, "batch_not_accepted"
    )
    error(adjusting(manager, p.id, 1, "count_correction", undated=True), 422, "batch_not_accepted")
    # whoever counts is not told how much there is
    clerk = client_as("stock_clerk")
    ok(clerk.put(f"/api/stock-counts/{uuid4()}", json={"scope": "all"}))
    refused = error(adjusting(clerk, p.id, -2, undated=True), 409, "batch_short")
    assert refused["details"] == {"batch_id": None, "remaining": None}
    made(adjusting(clerk, p.id, -1, undated=True))
    assert undated(manager) == []


# ---- waste --------------------------------------------------------------------------------


def test_waste_from_a_named_batch(world, db):  # noqa: F811
    manager, store, p, ctx = world
    deliver(ctx, p.id, 5, SOON)
    late = deliver(ctx, p.id, 5, LATER, "L-9")
    made(adjusting(manager, p.id, -3, batch_id=str(late)))
    assert remaining(db, p.id) == {SOON: 5, LATER: 2}
    (entry,) = audits(db, "stock.adjusted")
    assert entry.after == {
        "product_id": str(p.id),
        "movement_type": "damaged",
        "quantity_delta": -3,
        "batch_id": str(late),
        "lot_code": "L-9",
        "expiry_date": LATER.isoformat(),
    }
    # all or nothing: the rest is not taken from another batch
    key = uuid4()
    refused = error(adjusting(manager, p.id, -3, key=key, batch_id=str(late)), 409, "batch_short")
    assert refused["details"] == {"batch_id": str(late), "remaining": 2}
    assert remaining(db, p.id) == {SOON: 5, LATER: 2} and on_hand(db, p.id) == 7
    made(adjusting(manager, p.id, -2, "count_correction", key=key, batch_id=str(late)))
    assert remaining(db, p.id) == {SOON: 5, LATER: 0}
    error(adjusting(manager, p.id, -1, batch_id=str(late)), 409, "batch_short")
    # without a batch it stays earliest expiry first, and past the batches
    made(adjusting(manager, p.id, -6, "expired"))
    assert remaining(db, p.id) == {SOON: 0, LATER: 0} and on_hand(db, p.id) == -1
    assert "batch_id" not in audits(db, "stock.adjusted")[-1].after
    assert verify_ledger(db.connection(), store.id) == []


def test_a_typed_batch_must_be_one_of_the_product(world, db, clock):  # noqa: F811
    manager, store, p, ctx = world
    own = deliver(ctx, p.id, 5, SOON)
    other = make_product(db, clock, store, sku="P2")
    abroad = make_store(db, clock, code="EXP2")
    theirs = deliver(system_ctx(db, clock, abroad.id), p.id, 5, SOON)
    before = movements(db)
    for product_id, batch in ((p.id, uuid4()), (other.id, own), (p.id, theirs)):
        refused = error(
            adjusting(manager, product_id, -1, batch_id=str(batch)), 422, "stock_batch_invalid"
        )
        assert refused["details"] == {"batch_id": str(batch)}
    up = adjusting(manager, p.id, 1, "count_correction", batch_id=str(own))
    error(up, 422, "batch_not_accepted")
    assert movements(db) == before and db.scalar(select(func.count(StockAdjustmentKey.key))) == 0


def test_adjustment_replay_is_single(world, db, clock):  # noqa: F811
    manager, _, p, ctx = world
    batch = str(deliver(ctx, p.id, 5, SOON))
    key = uuid4()
    first = made(adjusting(manager, p.id, -4, key=key, batch_id=batch, reason=" Broken "))
    # again, also when the batch no longer holds that much
    clock.advance(timedelta(minutes=5))
    assert_replay(made(adjusting(manager, p.id, -4, key=key, batch_id=batch)), first)
    assert remaining(db, p.id) == {SOON: 1} and len(audits(db, "stock.adjusted")) == 1
    other = make_product(db, clock, db.get(Store, ctx.store_id), sku="P2")
    for product_id, delta, changes in (
        (p.id, -3, {"batch_id": batch}),
        (p.id, -4, {}),
        (p.id, -4, {"batch_id": batch, "movement_type": "expired"}),
        (p.id, -4, {"batch_id": batch, "reason": "Fell"}),
        (other.id, -4, {"batch_id": batch}),
    ):
        again = adjusting(manager, product_id, delta, key=key, **changes)
        error(again, 409, "idempotency_conflict")
    assert movements(db) == 2
    no_key = {"product_id": str(p.id), "movement_type": "damaged", "quantity_delta": -1}
    assert manager.post("/api/stock/adjustments", json=no_key | {"reason": "x"}).status_code == 422


def test_a_replay_shows_costs_only_to_those_who_may_see_them(world, client_as):  # noqa: F811
    manager, _, p, ctx = world
    move(ctx, p.id, MovementType.RECEIVED, 4, unit_cost_micro=150_000_000)
    key = uuid4()
    first = made(adjusting(manager, p.id, -1, key=key))
    assert first["unit_cost_micro"] == 150_000_000
    again = made(adjusting(client_as("stock_clerk"), p.id, -1, key=key))
    assert_replay(again, first | {"unit_cost_micro": None})
    assert on_hand(ctx.session, p.id) == 3


def test_a_key_of_another_store_is_refused(world, db, clock):  # noqa: F811
    _, store, p, _ = world
    abroad = make_store(db, clock, code="EXP2")
    sent = {
        "product_id": p.id,
        "movement_type": MovementType.DAMAGED,
        "quantity_delta": -1,
        "reason": "x",
        "idempotency_key": uuid4(),
    }
    service.adjust_stock(full_ctx(db, clock, store.id), **sent)
    with pytest.raises(Conflict) as refused:
        service.adjust_stock(full_ctx(db, clock, abroad.id), **sent)
    assert refused.value.code == "idempotency_conflict"


def test_adjustment_keys_are_insert_only(world, db):  # noqa: F811
    manager, _, p, _ = world
    made(adjusting(manager, p.id, -1))
    for statement in (
        "update stock_adjustment_keys set body_hash = 'x'",
        "delete from stock_adjustment_keys",
    ):
        with pytest.raises(DBAPIError, match="permission denied"), db.begin_nested():
            db.execute(text(statement))


# ---- stickers -----------------------------------------------------------------------------


def stick(db, clock, store, p, batch, count=1, **extra):
    """Stickers from a batch, made by a stock clerk: (the markdown, their codes)."""
    ctx = clerk_ctx(db, clock, store)
    sent = {"price": "1.00", "reason": "near date"} | extra
    sent |= {"product_id": p.id, "batch_id": batch, "label_count": count}
    md, _ = markdowns.create_markdown(ctx, markdowns.MarkdownIn(**sent, idempotency_key=uuid4()))
    codes = db.scalars(
        select(MarkdownLabel.code)
        .where(MarkdownLabel.markdown_id == md.id)
        .order_by(MarkdownLabel.code)
    ).all()
    return md, list(codes)


def scan_and_pay(client, code):
    return made(complete(client, ok_scan(client, code), [cash(100)]))


@pytest.fixture
def till(client, db, clock):
    """An open till, and a product at 2.00 with 3 left until SOON and 3 until LATER."""
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "YOG", "2.00")
    ctx = system_ctx(db, clock, store.id)
    deliver(ctx, p.id, 3, SOON)
    return client, store, p, ctx, deliver(ctx, p.id, 3, LATER)


def test_sticker_sale_draws_its_batch(till, db, clock):
    client, store, p, _, late = till
    md, codes = stick(db, clock, store, p, late, 2)
    assert (md.batch_id, md.use_by) == (late, LATER)
    ok_scan(client, codes[0])
    basket = ok_scan(client, codes[1])
    made(complete(client, basket, [cash(200)]))
    assert remaining(db, p.id) == {SOON: 3, LATER: 1}
    assert verify_ledger(db.connection(), store.id) == []


def test_a_sticker_line_draws_before_a_normal_line(till, db, clock):
    """Six normal items would empty the sticker's batch, were they first."""
    client, store, p, _, late = till
    _, (code,) = stick(db, clock, store, p, late)
    add(client, p, 6)
    basket = ok_scan(client, code)
    made(complete(client, basket, [cash(1300)]))
    drawn = db.execute(
        select(StockMovement.quantity_delta, StockBatchEntry.batch_id)
        .join(StockBatchEntry, StockBatchEntry.movement_id == StockMovement.id)
        .where(StockMovement.movement_type == "sold")
        .order_by(StockMovement.id)
    ).all()
    assert drawn[0] == (-1, late) and {q for q, _ in drawn[1:]} == {-6}
    assert remaining(db, p.id) == {SOON: 0, LATER: 0} and on_hand(db, p.id) == -1


def test_a_sticker_without_goods_leaves_the_batches_of_others(till, db, clock):
    """In a basket: a sticker whose batch is empty, two of a batch that holds one of them, and
    one of the batch that expires first. The first and third must not take the last one's."""
    client, store, _, ctx, _ = till
    cheese = product(db, clock, store, "CHEESE", "20.00", unit_type="weight")
    batches = {day(o): deliver(ctx, cheese.id, 1000, day(o)) for o in (5, 6, 7)}
    codes = []
    for offset, grams, count in ((7, 100, 1), (6, 200, 2), (5, 400, 1)):
        codes += stick(db, clock, store, cheese, batches[day(offset)], count, quantity_grams=grams)[
            1
        ]
    for offset, gone in ((7, 1000), (6, 800), (5, 600)):
        move(ctx, cheese.id, MovementType.DAMAGED, -gone, batch_id=batches[day(offset)])
    for code in codes:
        basket = ok_scan(client, code)
    made(complete(client, basket, [cash(400)]))
    drawn = db.execute(
        select(StockMovement.quantity_delta, StockBatchEntry.batch_id)
        .outerjoin(StockBatchEntry, StockBatchEntry.movement_id == StockMovement.id)
        .where(StockMovement.movement_type == "sold")
    ).all()
    assert sorted(drawn, key=str) == sorted(
        [(-100, None), (-200, batches[day(6)]), (-200, None), (-400, batches[day(5)])], key=str
    )
    assert on_hand(db, cheese.id) == -300
    assert verify_ledger(db.connection(), store.id) == []


def test_a_sticker_of_an_empty_batch_still_sells(till, db, clock):
    client, store, p, ctx, late = till
    _, (code,) = stick(db, clock, store, p, late)
    move(ctx, p.id, MovementType.DAMAGED, -3, batch_id=late)
    scan_and_pay(client, code)
    assert remaining(db, p.id) == {SOON: 2, LATER: 0}


def test_a_weight_sticker_draws_its_grams(till, db, clock):
    client, store, _, ctx, _ = till
    cheese = product(db, clock, store, "CHEESE", "10.00", unit_type="weight")
    deliver(ctx, cheese.id, 1000, SOON)
    batch = deliver(ctx, cheese.id, 1000, LATER)
    _, codes = stick(db, clock, store, cheese, batch, 2, quantity_grams=400)
    with pytest.raises(Conflict) as refused:
        stick(db, clock, store, cheese, batch, 1, quantity_grams=201)
    assert refused.value.details == {
        "batch_id": str(batch),
        "remaining": 1000,
        "on_stickers": 800,
    }
    scan_and_pay(client, codes[0])
    assert remaining(db, cheese.id) == {SOON: 1000, LATER: 600}


def test_returning_a_sticker_item_fills_no_batch(till, db, clock):
    client, store, p, _, late = till
    staff(db, clock, store)
    _, (code,) = stick(db, clock, store, p, late)
    sale = scan_and_pay(client, code)
    made(refund(client, sale, [(0, 1, "sellable")]))
    assert remaining(db, p.id) == {SOON: 3, LATER: 2} and on_hand(db, p.id) == 6


def test_sticker_count_capped_by_the_batch(till, db, clock, client_as):
    client, store, p, ctx, late = till
    clerk = client_as("stock_clerk")
    sent = {"product_id": str(p.id), "price": "1.00", "reason": "r", "batch_id": str(late)}

    def post(count, **extra):
        return make(clerk, sent | {"label_count": count} | extra)

    refused = error(post(4), 409, "batch_short")
    assert refused["details"] == {"batch_id": str(late), "remaining": 3, "on_stickers": 0}
    first = made(post(2))
    assert (first["batch_id"], first["use_by"]) == (str(late), LATER.isoformat())
    (entry,) = audits(db, "markdown.create")
    assert (entry.after["batch_id"], entry.after["use_by"]) == (str(late), LATER.isoformat())
    # what is already on unsold stickers counts
    assert error(post(2), 409, "batch_short")["details"]["on_stickers"] == 2
    second = made(post(1))
    error(post(1), 409, "batch_short")
    # a voided sticker does not, and a sold one left with its item
    assert clerk.post(f"/api/markdowns/{second['id']}/cancel").json() == {"voided": 1}
    code = clerk.post(f"/api/markdowns/{first['id']}/labels").json()["labels"][0]["code"]
    scan_and_pay(client, code)
    assert remaining(db, p.id)[LATER] == 2
    made(post(1))
    error(post(1), 409, "batch_short")
    # stickers without a batch, or of another one, take nothing from it
    move(ctx, p.id, MovementType.DAMAGED, -2, batch_id=late)
    assert error(post(1), 409, "batch_short")["details"]["remaining"] == 0
    made(post(1, batch_id=None))


def test_stickers_asked_for_again_are_the_same_ones(till, db, clock, client_as):
    client, store, p, _, late = till
    clerk = client_as("stock_clerk")
    sent = {"product_id": str(p.id), "price": "1.00", "reason": "r", "batch_id": str(late)}
    sent |= {"label_count": 2, "idempotency_key": str(uuid4())}
    first = made(make(clerk, sent))
    # neither the cap, the price nor the date is judged again: it was done
    clock.set(datetime.combine(LATER + timedelta(days=3), datetime.min.time(), UTC))
    clerk = client_as("stock_clerk")  # the first one's session has ended
    again = made(make(clerk, sent))
    assert_replay(again, first)
    assert len(audits(db, "markdown.create")) == 1
    for changed in ({"label_count": 1}, {"price": "0.90"}, {"batch_id": None}):
        error(make(clerk, sent | changed), 409, "idempotency_conflict")
    unkeyed = {k: v for k, v in sent.items() if k != "idempotency_key"}
    assert clerk.post("/api/markdowns", json=unkeyed).status_code == 422
    listed = ok(clerk.get("/api/markdowns"))["items"]
    assert [m["id"] for m in listed] == [first["id"]] and "replayed_at" not in listed[0]


def test_no_stickers_of_expired_goods(till, db, clock, client_as):
    """The business day ends at 04:00 in Baghdad, which is 01:00 UTC."""
    _, store, p, ctx, _ = till
    yesterday, today = (deliver(ctx, p.id, 5, day(o)) for o in (-1, 0))
    with pytest.raises(ValidationFailed) as refused:
        stick(db, clock, store, p, yesterday)
    assert refused.value.code == "already_expired"
    assert refused.value.details == {"expiry_date": day(-1).isoformat()}
    of_today, codes = stick(db, clock, store, p, today, 2)
    undated, _ = markdowns.create_markdown(
        clerk_ctx(db, clock, store),
        markdowns.MarkdownIn(
            product_id=p.id,
            price="1.00",
            reason="r",
            label_count=1,
            use_by=day(-1),
            idempotency_key=uuid4(),
        ),
    )

    def printed(md):
        return client_as("stock_clerk").post(f"/api/markdowns/{md.id}/labels")

    clock.set(datetime(2026, 12, 19, 0, 59, tzinfo=UTC))  # still the 18th's business day
    stick(db, clock, store, p, today)
    assert {lb["code"] for lb in ok(printed(of_today))["labels"]} == set(codes)
    clock.set(datetime(2026, 12, 19, 1, 0, tzinfo=UTC))
    prints = len(audits(db, "markdown.print"))
    refused = error(printed(of_today), 422, "already_expired")
    assert refused["details"] == {"expiry_date": TODAY.isoformat()}
    assert len(audits(db, "markdown.print")) == prints
    with pytest.raises(ValidationFailed) as again:
        stick(db, clock, store, p, today)
    assert again.value.code == "already_expired"
    ok(printed(undated))  # made without a batch: its date was typed


def test_stickers_show_the_current_date_of_their_batch(supplied, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = supplied
    set_price(db, clock, store, milk, "2.00")
    mar, feb = "2027-03-10", "2027-02-10"
    receipt, row = delivered(manager, acme, milk, 5, expiry_date=mar)
    moved, _ = stick(db, clock, store, milk, UUID(row["batch_id"]), 2)
    typed, _ = markdowns.create_markdown(
        clerk_ctx(db, clock, store),
        markdowns.MarkdownIn(
            product_id=milk.id,
            price="1.00",
            reason="r",
            label_count=1,
            use_by=SOON,
            idempotency_key=uuid4(),
        ),
    )

    def shown():
        listed = {m["id"]: m["use_by"] for m in ok(manager.get("/api/markdowns"))["items"]}
        assert listed[str(typed.id)] == SOON.isoformat()
        labels = ok(manager.post(f"/api/markdowns/{moved.id}/labels"))["labels"]
        assert len(labels) == 2
        return {listed[str(moved.id)], *(lb["use_by"] for lb in labels)}

    assert shown() == {mar}
    ok(correct(manager, receipt, row, expiry_date=feb))
    assert shown() == {feb}
    ok(correct(manager, receipt, row, expiry_date=(TODAY + timedelta(days=1)).isoformat()))
    assert shown() == {(TODAY + timedelta(days=1)).isoformat()}
    ok(correct(manager, receipt, row, expiry_date=None))
    assert shown() == {None}


def test_sticker_batch_is_checked(till, db, clock):
    _, store, p, ctx, late = till
    other = product(db, clock, store, "MILK", "2.00")
    abroad = make_store(db, clock, code="EXP2")
    theirs = deliver(system_ctx(db, clock, abroad.id), p.id, 5, SOON)
    for of, batch in ((p, uuid4()), (other, late), (p, theirs)):
        with pytest.raises(ValidationFailed) as refused:
            stick(db, clock, store, of, batch)
        assert refused.value.code == "stock_batch_invalid"
    with pytest.raises(ValidationFailed) as refused:
        stick(db, clock, store, p, late, use_by=SOON)
    assert refused.value.code == "use_by_of_batch"
    md, _ = stick(db, clock, store, p, late, use_by=LATER)  # the same date is no difference
    assert md.use_by == LATER
    with pytest.raises(IntegrityError, match="markdowns_batch_dated"), db.begin_nested():
        db.execute(
            text(
                "insert into markdowns (id, store_id, product_id, unit_type, shelf_price_minor, "
                "original_minor, price_minor, reason, label_count, created_by, created_at, "
                "batch_id) select gen_random_uuid(), store_id, product_id, unit_type, "
                "shelf_price_minor, original_minor, price_minor, reason, label_count, created_by, "
                "created_at, batch_id from markdowns where id = :i"
            ),
            {"i": md.id},
        )


def test_stickers_follow_a_batch_to_its_corrected_date(
    supplied,  # noqa: F811
    client,
    db,
    clock,
):
    """Task 8 closes a batch whose date was mistyped and opens another."""
    manager, store, acme, milk, *_ = supplied
    set_price(db, clock, store, milk, "2.00")
    _, token = make_till(db, clock, store)
    make_pin_user(db, clock, store, role_code="cashier", username="amal")
    device(client, token)
    sign_in(client, "amal")
    open_shift_api(client)
    jan, feb, mar = (date(2027, m, 10) for m in (1, 2, 3))
    receipt, row = delivered(manager, acme, milk, 5, expiry_date=mar.isoformat())
    delivered(manager, acme, milk, 5, expiry_date=jan.isoformat())
    old = UUID(row["batch_id"])
    _, codes = stick(db, clock, store, milk, old, 3)
    ok(correct(manager, receipt, row, expiry_date=feb.isoformat()))
    new = db.scalar(select(StockBatch.id).where(StockBatch.expiry_date == feb))
    # they still count against the goods, wherever these are kept
    with pytest.raises(Conflict) as refused:
        stick(db, clock, store, milk, new, 3)
    assert refused.value.details["on_stickers"] == 3
    with pytest.raises(Conflict) as refused:
        stick(db, clock, store, milk, old)
    assert refused.value.details["remaining"] == 0
    scan_and_pay(client, codes[0])
    assert remaining(db, milk.id) == {jan: 5, feb: 4, mar: 0}
    # the date was taken away: the goods have no batch, so earliest expiry it is
    ok(correct(manager, receipt, row, expiry_date=None))
    scan_and_pay(client, codes[1])
    assert remaining(db, milk.id) == {jan: 4, feb: 0, mar: 0}
    assert verify_ledger(db.connection(), store.id) == []


# ---- on real connections ------------------------------------------------------------------


def wasting(clock, world, key=None, quantity=2, batch=None, product_id=None):  # noqa: F811
    def run(session):
        movement, _ = service.adjust_stock(
            full_ctx(session, clock, world["store"]),
            product_id=product_id or world["products"][0],
            movement_type=MovementType.DAMAGED,
            quantity_delta=-quantity,
            reason="Broken",
            batch_id=batch,
            idempotency_key=key or uuid4(),
        )
        return movement.id

    return run


def batch_of(app_engine, ids):
    with Session(app_engine) as s:
        return s.scalar(
            text("select batch_id from goods_receipt_lines where id = :i"), {"i": ids[1]}
        )


def test_two_identical_adjustments_at_once_are_one(committed, app_engine, clock):  # noqa: F811
    posted_line(app_engine, clock, committed, 10)
    waste = wasting(clock, committed, uuid4())
    with Session(app_engine) as s:
        first = waste(s)
        assert beside(app_engine, s, waste) == [first]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (committed["store"], committed["product"])).quantity == 8


def test_one_key_at_once_for_two_products(committed, app_engine, clock):  # noqa: F811
    key = uuid4()
    first, second = committed["products"]
    with Session(app_engine) as s:
        wasting(clock, committed, key, product_id=first)(s)
        late = wasting(clock, committed, key, product_id=second)
        assert beside(app_engine, s, late) == ["idempotency_conflict"]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (committed["store"], second)) is None


def test_waste_is_judged_after_the_till_sold_from_the_batch(shop, app_engine, clock):  # noqa: F811
    batch = batch_of(app_engine, posted_line(app_engine, clock, shop, 5, expiry_date="2027-01-10"))
    with Session(app_engine) as s:
        seller(shop, 0)(s)
        waste = wasting(clock, shop, quantity=5, batch=batch)
        assert beside(app_engine, s, waste) == ["batch_short"]


@pytest.fixture
def reducing(committed, app_engine, owner_engine, clock):  # noqa: F811
    """Asks for three stickers of a batch of five, on any session."""
    ids = posted_line(app_engine, clock, committed, 5, expiry_date="2027-01-10")
    batch = batch_of(app_engine, ids)
    with Session(owner_engine) as s:
        store = s.get(Store, committed["store"])
        for product_id in committed["products"]:
            set_price(s, clock, store, s.get(service.Product, product_id), "2.00")
        user_id = make_user(s, clock, store, role_code="stock_clerk").id
        s.commit()

    def reduce(key=None, **changes):
        sent = {"product_id": committed["product"], "batch_id": batch, "label_count": 3}
        sent |= {"price": "1.00", "reason": "r", "idempotency_key": key or uuid4()} | changes

        def run(session):
            ctx = full_ctx(session, clock, committed["store"])
            ctx = dataclasses.replace(ctx, actor=dataclasses.replace(ctx.actor, user_id=user_id))
            md, created = markdowns.create_markdown(ctx, markdowns.MarkdownIn(**sent))
            return md.id, created

        return run

    return reduce


def test_two_clerks_cannot_both_take_the_last_stickers(reducing, app_engine):
    with Session(app_engine) as s:
        assert reducing()(s)[1]
        assert beside(app_engine, s, reducing()) == ["batch_short"]


@pytest.mark.parametrize("changes", [{}, {"batch_id": None}])
def test_the_same_stickers_asked_for_twice_at_once_are_one_set(reducing, app_engine, changes):
    """Of a batch, whose stock lock makes the second wait, and without one."""
    run = reducing(uuid4(), **changes)
    with Session(app_engine) as s:
        made_id, _ = run(s)
        assert beside(app_engine, s, run) == [(made_id, False)]
    with Session(app_engine) as s:
        labels = select(func.count()).where(MarkdownLabel.markdown_id == made_id)
        assert s.scalar(labels) == 3
        assert s.scalar(select(func.count()).select_from(Markdown)) == 1


def test_one_key_at_once_for_stickers_of_two_products(reducing, committed, app_engine):  # noqa: F811
    key, other = uuid4(), committed["products"][1]
    with Session(app_engine) as s:
        reducing(key)(s)
        late = reducing(key, product_id=other, batch_id=None)
        assert beside(app_engine, s, late) == ["idempotency_conflict"]


def test_a_sticker_sold_while_its_batch_is_corrected(committed, app_engine, clock):  # noqa: F811
    """The till waits for the correction, and then finds the goods where it put them."""
    posted_line(app_engine, clock, committed, 5, expiry_date="2027-01-10")
    ids = posted_line(app_engine, clock, committed, 5, expiry_date="2027-03-10")
    sold = sale_service.Sold(committed["product"], 1, 1, batch_of(app_engine, ids))

    def sell(session):
        ctx = system_ctx(session, clock, committed["store"])
        sale_service._sell_stock(ctx, uuid4(), [sold])
        return "sold"

    with Session(app_engine) as s:
        corrector(clock, committed, ids, expiry_date="2027-02-10")(s)
        assert beside(app_engine, s, sell) == ["sold"]
    with Session(app_engine) as s:
        assert remaining(s, committed["product"]) == {
            date(2027, 1, 10): 5,
            date(2027, 2, 10): 4,
            date(2027, 3, 10): 0,
        }


def test_expiry_works_on_the_apps_own_sessions(
    committed,  # noqa: F811
    app_engine,
    owner_engine,
    settings,
    clock,
):
    """Nothing overridden: every request commits and closes its own session."""
    ids = posted_line(app_engine, clock, committed, 5, expiry_date="2026-12-20", lot_code="L")
    batch, product_id = str(batch_of(app_engine, ids)), committed["product"]
    with Session(owner_engine) as s:
        store = s.get(Store, committed["store"])
        set_price(s, clock, store, s.get(service.Product, product_id), "2.00")
        username = make_user(s, clock, store, role_code="admin").username
        s.commit()
    with TestClient(create_app(settings, clock=clock)) as client:
        login(client, username)
        assert ok(client.get(f"{URL}/count")) == {"count": 1, "days": 3}
        (item,) = ok(client.get(URL))["items"]
        assert (item["batch_id"], item["days_left"], item["lot_code"]) == (batch, 2, "L")
        key = uuid4()
        first = made(adjusting(client, product_id, -2, key=key, batch_id=batch))
        assert_replay(made(adjusting(client, product_id, -2, key=key, batch_id=batch)), first)
        error(adjusting(client, product_id, -4, batch_id=batch), 409, "batch_short")
        sent = {"product_id": str(product_id), "price": "1.00", "reason": "r", "batch_id": batch}
        assert made(make(client, sent | {"label_count": 3}))["unsold"] == 3
        error(make(client, sent | {"label_count": 1}), 409, "batch_short")
        ok(client.put("/api/settings/checkout", json={"expiry_alert_days": 1}))
        assert ok(client.get(f"{URL}/count")) == {"count": 0, "days": 1}
    with Session(owner_engine) as s:
        assert s.get(StockBatch, UUID(batch)).quantity_remaining == 3


# ---- many batches -------------------------------------------------------------------------

_MANY = """
    INSERT INTO stock_batches (id, store_id, product_id, lot_code, expiry_date, received_at,
                               quantity_received, quantity_remaining)
    SELECT gen_random_uuid(), :store, p.id, NULL,
           date '2026-12-08' + cast((n * 7 + p.i * 37) % 400 AS integer),
           timestamptz '2026-12-01', 10, CASE WHEN n % 4 = 0 THEN 0 ELSE 5 END
    FROM (SELECT id, row_number() OVER (ORDER BY sku) AS i FROM products) p,
         generate_series(1, 20) n
"""


@pytest.mark.slow
def test_expiring_among_400k_batches_uses_the_index(owner_engine, clock, capsys):
    """On a database of its own, analysed, as autovacuum leaves it."""
    admin, name, url = _scratch_db(owner_engine)
    owner = create_engine(url)
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = url
        command.upgrade(cfg, "head")
        with Session(owner) as s:
            store = make_store(s, clock)
            p = make_product(s, clock, store)
            s.execute(
                text(
                    "insert into products (id, sku, name, unit_type, tax_class_id, search_text, "
                    "created_at, updated_at) select gen_random_uuid(), 'X' || n, name, unit_type, "
                    "tax_class_id, search_text, created_at, updated_at "
                    "from products, generate_series(1, 19999) n where id = :t"
                ),
                {"t": p.id},
            )
            s.execute(text(_MANY), {"store": store.id})
            s.execute(
                text(
                    "insert into stock_balances (store_id, product_id, quantity, updated_at) "
                    "select :s, id, 100, now() from products"
                ),
                {"s": store.id},
            )
            small = Category(name={"en": "Small"}, created_at=clock.now())
            s.add(small)
            s.flush()
            s.execute(
                text("update products set category_id = :c where sku like 'X1234%'"),
                {"c": small.id},
            )
            store_id, category_id = store.id, small.id
            s.commit()
        with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("vacuum analyze"))
        plans = []

        def explain(conn, cursor, statement, parameters, context, many):
            if "stock_batches" in statement and not statement.startswith("EXPLAIN"):
                rows = conn.exec_driver_sql(
                    "EXPLAIN (ANALYZE, BUFFERS) " + statement, parameters
                ).scalars()
                plans.append("\n".join(rows))

        event.listen(owner, "before_cursor_execute", explain)
        with Session(owner) as s:
            until = TODAY + timedelta(days=3)
            page = service.list_expiring(s, store_id, until, category_id=None, after=None)
            assert len(page.items) == 50
            service.list_expiring(s, store_id, until, category_id=None, after=page.next_cursor)
            few = service.list_expiring(s, store_id, until, category_id=category_id, after=None)
            assert 0 < len(few.items) < 50
            assert service.count_expiring(s, store_id, until) > 5000
            # goods without a known date: the whole store is worked out for each page
            s.execute(text("update products set track_expiry = true"))
            s.execute(text("update stock_balances set quantity = 100000"))
            began = time.perf_counter()
            some = service.list_undated(s, store_id, category_id=None, after=None)
            took = time.perf_counter() - began
            assert len(some.items) == 50 and some.next_cursor
        first, second, of_category, count = plans[:4]
        assert all("stock_batches_expiry_idx" in plan for plan in (first, second, count))
        # a small category is found through its products
        assert "Seq Scan on stock_batches" not in of_category
        with capsys.disabled():
            print("\n\n".join(["", *plans]))
            print(f"no known date, 20,000 products and 400,000 batches: {took:.2f} s")
    finally:
        owner.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
