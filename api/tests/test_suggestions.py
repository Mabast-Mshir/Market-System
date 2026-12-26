"""Daily sales summed up from the ledger, and what to reorder because of them."""

import random
import time as timer
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import API_DIR, login
from factories import make_product, make_store, make_user, purge_store, system_ctx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from test_goods_in import world  # noqa: F401 - a fixture
from test_goods_in_concurrency import together
from test_import import count_statements
from test_ops_jobs import RolledBackEngine
from test_purchase_orders import (  # noqa: F401 - committed is a fixture
    act,
    beside,
    buyer_with,
    committed,
    create,
    line,
    ok,
    replace,
    send,
)
from test_schema_checks import _scratch_db
from test_suppliers import error, new_supplier, put_product
from test_supply_import import full_ctx

from supermarket.app import create_app
from supermarket.auth.permissions import Permission
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    update_checkout_settings,
)
from supermarket.core.errors import Conflict
from supermarket.ops import jobs
from supermarket.purchasing import orders, suggestions
from supermarket.purchasing.order_models import PurchaseOrder, PurchaseOrderLine
from supermarket.purchasing.reorder_rules import packs_needed, suggest
from supermarket.purchasing.suggestions import PurchaseSuggestion, SuggestedLineIn
from supermarket.stock import daily_sales
from supermarket.stock.models import DailySalesDay, ProductDailySales
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct

URL = "/api/purchase-suggestions"
TODAY = date(2026, 12, 18)  # the clock says 10:00 UTC, 13:00 in the store
CUT = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)  # 04:00 in the store, where the day begins
DAY = timedelta(days=1)


def moved(db, clock, store, product, quantity, at=None, kind=None):
    kind = kind or (MovementType.SOLD if quantity < 0 else MovementType.OPENING_BALANCE)
    record_movement(
        system_ctx(db, clock, store.id),
        product_id=product.id,
        movement_type=kind,
        quantity_delta=quantity,
        reason=None,
        occurred_at=at,
    )


def levels(db, store, product, min_level, reorder_level):
    db.merge(
        ProductStockLevel(
            store_id=store.id,
            product_id=product.id,
            min_level=min_level,
            reorder_level=reorder_level,
        )
    )
    db.flush()


def sum_up(db, clock):
    return jobs.job_daily_sales(RolledBackEngine(db.connection()), clock)


def days_done(db, store):
    return list(
        db.scalars(
            select(DailySalesDay.business_day)
            .where(DailySalesDay.store_id == store.id)
            .order_by(DailySalesDay.business_day)
        )
    )


def daily(db, product):
    """{business day: (sold, returned)}"""
    rows = db.execute(
        select(
            ProductDailySales.business_day,
            ProductDailySales.quantity_sold,
            ProductDailySales.quantity_returned,
        ).where(ProductDailySales.product_id == product.id)
    )
    return {day: (sold, returned) for day, sold, returned in rows}


def refresh(client):
    return ok(client.post(f"{URL}/refresh"))


def products(client, supplier=None, **params):
    if supplier:
        params["supplier_id"] = supplier["id"]
    return ok(client.get(f"{URL}/products", params=params))["items"]


def order(client, supplier, *lines, key=None):
    sent = {"lines": list(lines), "idempotency_key": str(key or uuid4())}
    return client.post(f"{URL}/{supplier['id']}/order", json=sent)


# ---- daily sales ------------------------------------------------------------------------------


def test_daily_sales_respects_the_cutoff_and_returns(world, db, clock):  # noqa: F811
    _, store, _, milk, rice, *_ = world
    second = timedelta(seconds=1)
    moved(db, clock, store, milk, 100, CUT - 5 * DAY)  # not a sale
    moved(db, clock, store, milk, -3, CUT - DAY)  # the first moment of the 17th
    moved(db, clock, store, milk, -4, CUT - second)  # its last
    moved(db, clock, store, milk, -50, CUT)  # the 18th, not over
    moved(db, clock, store, milk, -7, CUT - DAY - second)  # the 16th
    moved(db, clock, store, rice, -1500, CUT - DAY)
    back = MovementType.CUSTOMER_RETURN
    moved(db, clock, store, milk, 2, CUT - second, back)
    moved(db, clock, store, milk, -2, CUT - second, MovementType.DAMAGED)  # thrown away
    other = make_store(db, clock, code="OTHER")
    moved(db, clock, other, milk, -1000, CUT)  # another store, whose day is not over either
    moved(db, clock, other, milk, -1000, CUT - DAY)
    db.add(DailySalesDay(store_id=other.id, business_day=TODAY - DAY, summarised_at=clock.now()))
    db.flush()
    assert sum_up(db, clock) == {"days": 2, "product_days": 3}
    the_17th, the_16th = TODAY - DAY, TODAY - 2 * DAY
    assert daily(db, milk) == {the_16th: (7, 0), the_17th: (7, 2)}
    assert daily(db, rice) == {the_17th: (1500, 0)}
    assert days_done(db, store) == [the_16th, the_17th]


@pytest.mark.parametrize(
    ("day", "start", "end"),
    [
        # Berlin, 04:00: the clock goes forward on 29 March 2026, back on 25 October
        (date(2026, 3, 28), "2026-03-28T03:00", "2026-03-29T02:00"),  # 23 hours
        (date(2026, 3, 29), "2026-03-29T02:00", "2026-03-30T02:00"),
        (date(2026, 10, 24), "2026-10-24T02:00", "2026-10-25T03:00"),  # 25 hours
        (date(2026, 10, 25), "2026-10-25T03:00", "2026-10-26T03:00"),
    ],
)
def test_a_day_when_the_clock_changes(db, clock, day, start, end):
    store = make_store(db, clock, timezone="Europe/Berlin")
    product = make_product(db, clock, store)
    starts, ends = (datetime.fromisoformat(f"{at}+00:00") for at in (start, end))
    for quantity, at in (
        (-1, starts - timedelta(seconds=1)),
        (-10, starts),
        (-100, ends - timedelta(seconds=1)),
        (-1000, ends),
    ):
        moved(db, clock, store, product, quantity, at)
    daily_sales.summarise_day(db, store, day, clock.now())
    assert daily(db, product) == {day: (110, 0)}


def test_a_day_is_summed_up_an_hour_after_its_end(world, db, clock):  # noqa: F811
    _, store, _, milk, *_ = world
    moved(db, clock, store, milk, -3, CUT - timedelta(minutes=1))
    clock.set(CUT + timedelta(minutes=59))
    assert sum_up(db, clock)["days"] == 0
    clock.set(CUT + timedelta(minutes=60))
    assert sum_up(db, clock)["days"] == 1


def test_job_backfills_missing_days_once(world, db, clock):  # noqa: F811
    _, store, _, milk, *_ = world
    assert sum_up(db, clock) == {"days": 0, "product_days": 0}  # nothing was ever sold
    moved(db, clock, store, milk, -1, CUT - 200 * DAY)
    moved(db, clock, store, milk, -2, CUT - 90 * DAY)
    moved(db, clock, store, milk, -3, CUT - 40 * DAY)
    assert sum_up(db, clock) == {"days": 90, "product_days": 2}
    assert days_done(db, store) == [TODAY - n * DAY for n in range(90, 0, -1)]
    assert sum_up(db, clock) == {"days": 0, "product_days": 0}  # not even the empty days
    clock.advance(2 * DAY)
    assert sum_up(db, clock) == {"days": 2, "product_days": 0}


def test_the_first_sale_in_the_hour_the_clock_skips(db, clock):
    """Berlin, 29 March 2026: 02:30, the cut-off, does not exist; the 29th begins at 03:30. At
    03:10 the wall clock is past the cut-off, but the sale is still the 28th's."""
    store = make_store(db, clock, timezone="Europe/Berlin", business_day_cutoff=time(2, 30))
    product = make_product(db, clock, store)
    moved(db, clock, store, product, -5, datetime(2026, 3, 29, 1, 10, tzinfo=UTC))
    clock.set(datetime(2026, 3, 31, 10, 0, tzinfo=UTC))
    assert sum_up(db, clock) == {"days": 3, "product_days": 1}
    assert daily(db, product) == {date(2026, 3, 28): (5, 0)}


def test_a_day_that_was_left_out_is_filled(world, db, clock):  # noqa: F811
    _, store, _, milk, *_ = world
    for n in (1, 2, 3):
        moved(db, clock, store, milk, -n, CUT - n * DAY)
    day = TODAY - 2 * DAY
    daily_sales.summarise_day(db, store, TODAY - 3 * DAY, clock.now())
    daily_sales.summarise_day(db, store, TODAY - DAY, clock.now())
    assert daily_sales.missing_days(db, store, clock.now()) == [day]
    sum_up(db, clock)
    assert daily(db, milk) == {TODAY - n * DAY: (n, 0) for n in (1, 2, 3)}


def test_summing_up_again_replaces_the_day(world, db, clock):  # noqa: F811
    _, store, _, milk, rice, *_ = world
    day = TODAY - DAY
    moved(db, clock, store, milk, -3, CUT - DAY)
    db.add(DailySalesDay(store_id=store.id, business_day=day, summarised_at=clock.now()))
    db.flush()
    for product in (milk, rice):
        db.add(
            ProductDailySales(
                store_id=store.id,
                business_day=day,
                product_id=product.id,
                quantity_sold=99,
                quantity_returned=9,
            )
        )
    db.flush()
    assert daily_sales.summarise_day(db, store, day, clock.now()) == 1
    assert (daily(db, milk), daily(db, rice)) == ({day: (3, 0)}, {})


# ---- what to reorder --------------------------------------------------------------------------


def test_suggestion_keeps_its_figures(world, db, clock):  # noqa: F811
    manager, store, _, milk, *_ = world
    acme = new_supplier(manager, "SLOW", lead_time_days=3)
    ok(put_product(manager, acme, milk, pack_size=12, is_preferred=True))
    levels(db, store, milk, 20, 60)
    moved(db, clock, store, milk, 130, CUT - 10 * DAY)
    for n in range(1, 11):
        moved(db, clock, store, milk, -11, CUT - n * DAY)
        moved(db, clock, store, milk, 1, CUT - n * DAY, MovementType.CUSTOMER_RETURN)
    ordered = ok(send(manager, create(manager, acme, line(milk, 2))))
    draft = create(manager, acme, line(milk, 50))  # a draft is not on order
    sum_up(db, clock)
    answer = refresh(manager)
    assert answer == {
        "suggested_at": "2026-12-18T10:00:00Z",
        "suppliers": [
            {
                "supplier_id": acme["id"],
                "code": "SLOW",
                "name": "SLOW Ltd",
                "lead_time_days": 3,
                "products": 1,
            }
        ],
        "without_supplier": 0,
    }
    assert ok(manager.get(URL)) == answer
    # 100 in 10 days, for 10 days: 20 + 100 - (30 + 24) = 66 units, 5.5 packs
    assert products(manager, acme) == [
        {
            "product_id": str(milk.id),
            "sku": "MILK-1",
            "name": {"en": "Product MILK-1"},
            "unit_type": "each",
            "supplier_id": acme["id"],
            "pack_size": 12,
            "packs": 6,
            "capped": False,
            "lead_time_days": 3,
            "balance": 30,
            "on_order": 24,
            "in_draft": 600,
            "drafts": [{"id": draft["id"], "number": draft["number"]}],
            "min_level": 20,
            "reorder_level": 60,
            "sold": 100,
            "sales_days": 10,
            "cover_days": 7,
            "suggested_at": "2026-12-18T10:00:00Z",
        }
    ]
    assert ordered["status"] == "sent"


def test_on_order_stock_is_not_ordered_again(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    levels(db, store, milk, 10, 23)
    refresh(manager)
    assert [p["packs"] for p in products(manager, acme)] == [2]  # to 24
    first = ok(send(manager, create(manager, acme, line(milk, 1))))
    refresh(manager)
    assert [(p["on_order"], p["packs"]) for p in products(manager, acme)] == [(12, 1)]
    second = ok(send(manager, create(manager, acme, line(milk, 1))))
    assert refresh(manager)["suppliers"] == []  # 24 are coming
    ok(act(manager, second, "cancel"))
    ok(act(manager, first, "cancel"))
    refresh(manager)
    assert [p["on_order"] for p in products(manager, acme)] == [0]


def test_what_was_ordered_is_not_suggested_again(world, db, clock):  # noqa: F811
    """No sales in between: sent as suggested, stock and order are above the reorder level."""
    manager, store, *_ = world
    supplier = new_supplier(manager, "AGAIN", lead_time_days=3)
    rows = [
        # unit type, stock, minimum, reorder level, sold in the one day, pack size, packs
        ("each", 32, 60, 70, 0, 12, 4),  # 71 - 32 = 39
        ("each", 70, 60, 70, 0, 12, 1),
        ("each", -15, 0, 10, 0, 1, 26),  # below zero
        ("each", 5, 5, 30, 1, 6, 5),  # sells 10 in 3 + 7 days, but 31 - 5 = 26
        ("each", 5, 5, 30, 4, 6, 7),  # sells 40
        ("each", 0, 0, 0, 0, 1000, 1),
        ("weight", 2500, 5000, 20000, 0, 5000, 4),  # 17,501 g
        ("weight", -300, 0, 9700, 0, 10000, 2),  # 10,001 g
    ]
    items = {}
    for n, (unit, stock, minimum, reorder, sold, size, packs) in enumerate(rows):
        product = make_product(db, clock, store, sku=f"A{n}", unit_type=unit)
        ok(put_product(manager, supplier, product, pack_size=size, is_preferred=True))
        levels(db, store, product, minimum, reorder)
        if stock + sold:
            kind = MovementType.COUNT_CORRECTION
            moved(db, clock, store, product, stock + sold, CUT - 9 * DAY, kind)
        if sold:
            moved(db, clock, store, product, -sold, CUT - DAY)
        items[f"A{n}"] = (product, packs)

    def suggested_packs():
        return {p["sku"]: p["packs"] for p in products(manager, supplier)}

    refresh(manager)
    assert suggested_packs() == {sku: packs for sku, (_, packs) in items.items()}
    made = order(manager, supplier, *(line(product, packs) for product, packs in items.values()))
    assert made.status_code == 201, made.text
    ok(send(manager, made.json()))
    assert refresh(manager)["suppliers"] == []


def test_new_shop_with_three_days_of_sales(world, db, clock):  # noqa: F811
    manager, store, acme, milk, rice, *_ = world  # ACME brings goods in 1 day
    levels(db, store, milk, 0, 0)
    levels(db, store, rice, 0, 100)
    refresh(manager)
    assert [(p["sold"], p["sales_days"], p["packs"]) for p in products(manager, acme)] == [
        (0, 0, 1),
        (0, 0, 1),
    ]
    moved(db, clock, store, rice, 5000, CUT - 30 * DAY)  # stocked long before it opened
    moved(db, clock, store, rice, -5000, CUT - DAY, MovementType.DAMAGED)
    moved(db, clock, store, milk, -9, CUT - 3 * DAY)
    moved(db, clock, store, milk, 9, CUT - DAY)
    sum_up(db, clock)
    refresh(manager)
    found = {p["sku"]: p for p in products(manager, acme)}
    # 9 in 3 days, not in 28: 3 a day for 1 + 7 days is 24
    assert (found["MILK-1"]["sales_days"], found["MILK-1"]["packs"]) == (3, 2)
    assert (found["RICE-1"]["sales_days"], found["RICE-1"]["sold"]) == (3, 0)


def test_the_settings_say_which_days_count(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    levels(db, store, milk, 0, 0)
    for n, quantity in ((30, 1000), (8, 100), (7, 14), (1, 7)):
        moved(db, clock, store, milk, -quantity, CUT - n * DAY)
    moved(db, clock, store, milk, 1121, CUT)
    sum_up(db, clock)

    def figures():
        refresh(manager)
        (p,) = products(manager, acme)
        return p["sold"], p["sales_days"], p["cover_days"], p["packs"]

    assert figures() == (121, 28, 7, 3)  # 121 * 8 / 28 = 34.6
    update_checkout_settings(
        system_ctx(db, clock, store.id),
        CheckoutSettingsPatch(reorder_sales_days=7, reorder_cover_days=59),
    )
    assert figures() == (21, 7, 59, 15)  # 3 * 60 = 180


def test_more_returned_than_sold_counts_as_none(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    levels(db, store, milk, 0, 10)
    moved(db, clock, store, milk, -1, CUT - 2 * DAY)
    moved(db, clock, store, milk, 9, CUT - DAY, MovementType.CUSTOMER_RETURN)
    sum_up(db, clock)
    refresh(manager)
    assert [(p["sold"], p["packs"]) for p in products(manager, acme)] == [(0, 1)]


def test_no_supplier_listed_apart(world, db, clock):  # noqa: F811
    manager, store, acme, milk, rice, yog, eggs = world
    for product in (milk, rice, eggs):
        levels(db, store, product, 5, 10)
    moved(db, clock, store, eggs, -3, CUT - DAY)
    sum_up(db, clock)
    answer = refresh(manager)
    assert [(s["code"], s["products"]) for s in answer["suppliers"]] == [("ACME", 2)]
    assert answer["without_supplier"] == 1
    (apart,) = products(manager)
    assert (apart["sku"], apart["balance"], apart["sold"], apart["sales_days"]) == (
        "EGGS-1",
        -3,
        3,
        1,
    )
    for field in ("supplier_id", "pack_size", "packs", "lead_time_days"):
        assert apart[field] is None
    # the choice of an inactive supplier rests until it is active again
    db.get(Supplier, UUID(acme["id"])).active = False
    db.flush()
    answer = refresh(manager)
    assert (answer["suppliers"], answer["without_supplier"]) == ([], 3)
    db.get(Supplier, UUID(acme["id"])).active = True
    db.get(SupplierProduct, (UUID(acme["id"]), milk.id)).is_preferred = False
    db.flush()
    answer = refresh(manager)
    assert (answer["suppliers"][0]["products"], answer["without_supplier"]) == (1, 2)


def test_what_is_left_out(world, db, clock):  # noqa: F811
    manager, store, acme, milk, rice, yog, eggs = world  # rice and eggs have no levels
    levels(db, store, milk, 5, 10)
    levels(db, store, yog, 5, 10)
    moved(db, clock, store, yog, 11)  # above
    other = make_store(db, clock, code="OTHER")
    levels(db, other, eggs, 5, 10)
    refresh(manager)
    assert [p["sku"] for p in products(manager, acme)] == ["MILK-1"] and products(manager) == []
    milk.status = "discontinued"
    db.flush()
    assert ok(manager.get(URL))["suppliers"] == [] and products(manager, acme) == []
    refresh(manager)
    assert db.scalar(select(func.count()).select_from(PurchaseSuggestion)) == 0


def test_stores_do_not_share_suggestions(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    other = make_store(db, clock, code="OTHER")
    levels(db, store, milk, 5, 10)
    levels(db, other, milk, 5, 30)
    moved(db, clock, other, milk, 20)
    counts = jobs.job_suggestions(RolledBackEngine(db.connection()), clock)
    assert counts == {"stores": 2, "days": 0, "suggestions": 2, "without_supplier": 0}
    assert [(p["balance"], p["reorder_level"]) for p in products(manager, acme)] == [(0, 10)]
    refresh(manager)
    assert db.scalar(select(func.count()).select_from(PurchaseSuggestion)) == 2


def test_the_products_come_in_pages(world, db):  # noqa: F811
    manager, store, acme, milk, rice, yog, _ = world
    for product in (milk, rice, yog):
        levels(db, store, product, 5, 10)
    refresh(manager)
    first = ok(manager.get(f"{URL}/products", params={"supplier_id": acme["id"], "limit": 2}))
    assert [p["sku"] for p in first["items"]] == ["MILK-1", "RICE-1"]
    rest = ok(
        manager.get(
            f"{URL}/products", params={"supplier_id": acme["id"], "cursor": first["next_cursor"]}
        )
    )
    assert [p["sku"] for p in rest["items"]] == ["YOG-1"] and rest["next_cursor"] is None


def test_the_statement_says_what_the_rule_says(world, db, clock):  # noqa: F811
    _, store, acme, *_ = world
    rng = random.Random(9)
    supplier = db.get(Supplier, UUID(acme["id"]))
    supplier.lead_time_days = 11
    days = 23
    for n in range(1, days + 1):
        db.add(
            DailySalesDay(
                store_id=store.id, business_day=TODAY - n * DAY, summarised_at=clock.now()
            )
        )
    db.flush()
    expected = {}
    for n in range(150):
        product = make_product(db, clock, store, sku=f"R{n}")
        size = rng.choice([1, 6, 7, 1000, 1_000_000])
        db.add(
            SupplierProduct(
                supplier_id=supplier.id,
                product_id=product.id,
                pack_size=size,
                is_preferred=True,
                updated_at=clock.now(),
            )
        )
        minimum = rng.choice([0, rng.randrange(50), rng.randrange(10**12)])
        reorder = minimum + rng.choice([0, rng.randrange(50)])
        available = reorder + rng.choice([0, 1, -1, -rng.randrange(100), -rng.randrange(10**11)])
        sold = rng.choice([0, rng.randrange(100), rng.randrange(10**15)])
        if available:
            moved(db, clock, store, product, available, kind=MovementType.COUNT_CORRECTION)
        db.add(
            ProductDailySales(
                store_id=store.id,
                business_day=TODAY - DAY,
                product_id=product.id,
                quantity_sold=sold,
                quantity_returned=0,
            )
        )
        levels(db, store, product, minimum, reorder)
        packs = suggest(available, minimum, reorder, sold, days, 11, 7, size)
        if packs:
            needed = packs_needed(available, minimum, reorder, sold, days, 11, 7, size)
            expected[product.id] = (packs, needed > packs)
    suggestions.refresh(db, store.id, clock.now())
    row = PurchaseSuggestion
    written = db.execute(select(row.product_id, row.packs, row.capped))
    assert {product_id: (packs, capped) for product_id, packs, capped in written} == expected
    assert {capped for _, capped in expected.values()} == {True, False}
    assert 100 < len(expected) < 150


def test_refresh_sums_up_the_days_that_are_missing_first(world, db, clock):  # noqa: F811
    """The night's job did not run: what was sold until yesterday counts all the same."""
    manager, store, acme, milk, *_ = world
    put_product(manager, acme, milk, pack_size=12)
    levels(db, store, milk, 5, 10)
    moved(db, clock, store, milk, 30, CUT - 9 * DAY)
    for n in (1, 2, 5):
        moved(db, clock, store, milk, -9, CUT - n * DAY)
    assert days_done(db, store) == []
    refresh(manager)
    assert days_done(db, store) == [TODAY - n * DAY for n in (5, 4, 3, 2, 1)]
    [row] = products(manager, acme)
    assert (row["balance"], row["sold"], row["sales_days"]) == (3, 27, 5)
    moved(db, clock, store, milk, -1, CUT - DAY)  # a day that is done is not summed up again
    refresh(manager)
    assert daily(db, milk)[TODAY - DAY] == (9, 0)


def test_a_list_with_nothing_to_order_says_when(world, db, clock):  # noqa: F811
    manager, *_ = world
    assert ok(manager.get(URL))["suggested_at"] is None  # never calculated
    empty = {"suggested_at": "2026-12-18T10:00:00Z", "suppliers": [], "without_supplier": 0}
    assert refresh(manager) == empty
    clock.advance(timedelta(minutes=5))
    make_store(db, clock, code="OTHER")
    assert ok(manager.get(URL)) == empty
    assert refresh(manager)["suggested_at"] == "2026-12-18T10:05:00Z"


def test_a_suggestion_says_which_drafts_hold_its_product(world, db, clock):  # noqa: F811
    manager, store, acme, milk, rice, *_ = world
    levels(db, store, milk, 250, 500)
    levels(db, store, rice, 5, 10)
    refresh(manager)

    def held():
        """Read, never refreshed: the drafts are those of this moment."""
        found = {p["sku"]: p for p in products(manager, acme)}
        assert (found["RICE-1"]["in_draft"], found["RICE-1"]["drafts"]) == (0, [])
        milks = found["MILK-1"]
        assert (milks["packs"], milks["on_order"]) == (42, 0)  # still suggested as it was
        return milks["in_draft"], [d["number"] for d in milks["drafts"]]

    assert held() == (0, [])
    first = create(manager, acme, line(milk, 2))
    assert held() == (24, ["PO-000001"])
    clock.advance(timedelta(minutes=1))
    best = new_supplier(manager, "BEST")  # a draft with anyone counts, in packs of its own size
    second = create(manager, best, line(milk, 3, pack_size=10))
    assert held() == (54, ["PO-000002", "PO-000001"])
    first = ok(replace(manager, first, line(milk, 5)))
    assert held() == (90, ["PO-000002", "PO-000001"])
    second = ok(replace(manager, second, line(rice, 1, pack_size=10)))
    ok(act(manager, second, "cancel"))
    assert held() == (60, ["PO-000001"])
    other = make_store(db, clock, code="OTHER")
    orders.create_order(
        full_ctx(db, clock, other.id),
        UUID(acme["id"]),
        [orders.OrderLineIn(product_id=milk.id, packs=9)],
        uuid4(),
    )
    assert held() == (60, ["PO-000001"])
    third = create(manager, acme, line(milk, 1))
    ok(send(manager, first))
    assert held() == (12, [third["number"]])
    ok(act(manager, third, "cancel"))
    assert held() == (0, [])


def test_the_drafts_of_a_page_are_read_at_once(world, db, clock):  # noqa: F811
    manager, store, acme, *some, _ = world
    ctx = system_ctx(db, clock, store.id)

    def statements():
        return count_statements(
            db, lambda: suggestions.list_products(ctx, UUID(acme["id"]), cursor=None)
        )

    levels(db, store, some[0], 5, 10)
    refresh(manager)
    one, (items, _) = statements()
    assert len(items) == 1
    for product in some:
        levels(db, store, product, 5, 10)
        create(manager, acme, line(product, 1))
    refresh(manager)
    three, (items, _) = statements()
    assert len(items) == 3 and one == three == 3  # one of them for the drafts


# ---- ordering ---------------------------------------------------------------------------------


@pytest.fixture
def suggested(world, db):  # noqa: F811
    """MILK, RICE and YOG suggested from ACME."""
    manager, store, _, milk, rice, yog, _ = world
    for product in (milk, rice, yog):
        levels(db, store, product, 5, 10)
    refresh(manager)
    return world


def test_draft_from_suggestion(suggested, db):
    manager, store, acme, milk, rice, yog, _ = suggested
    key = uuid4()
    made = order(manager, acme, line(milk, 7), line(rice, 1), key=key)
    assert made.status_code == 201, made.text
    made = made.json()
    assert (made["status"], made["supplier_id"]) == ("draft", acme["id"])  # never sent by itself
    assert [
        (ln["sku"], ln["packs"], ln["pack_size"], ln["pack_cost_minor"]) for ln in made["lines"]
    ] == [
        ("MILK-1", 7, 12, 600),
        ("RICE-1", 1, 5000, None),
    ]
    assert [p["sku"] for p in products(manager, acme)] == ["YOG-1"]

    # sent again: the same order, whatever was suggested since
    refresh(manager)
    assert [p["sku"] for p in products(manager, acme)] == ["MILK-1", "RICE-1", "YOG-1"]
    again = order(manager, acme, line(milk, 7), line(rice, 1), key=key)
    assert again.status_code == 201
    assert made["replayed_at"] is None
    assert again.json() == made | {"replayed_at": made["created_at"]}
    assert len(products(manager, acme)) == 3
    error(order(manager, acme, line(milk, 8), key=key), 409, "idempotency_conflict")
    assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 1


def test_only_what_is_suggested_can_be_ordered(suggested, db):
    manager, store, acme, milk, rice, yog, eggs = suggested
    assert order(manager, acme, line(milk, 1)).status_code == 201
    refused = error(order(manager, acme, line(rice, 1), line(milk, 1)), 409, "suggestion_gone")
    assert refused["details"] == {"product_ids": [str(milk.id)]}  # another manager was first
    error(order(manager, acme, line(eggs, 1)), 409, "suggestion_gone")
    error(order(manager, acme), 422, "order_empty")
    error(order(manager, acme, line(rice, 0)), 422, "packs_invalid")
    error(order(manager, acme, line(rice, 1), line(rice, 2)), 422, "duplicate_order_line")
    error(order(manager, acme, line(rice, 1, pack_size=3)), 422, "invalid_request")
    assert [p["sku"] for p in products(manager, acme)] == ["RICE-1", "YOG-1"]


@pytest.mark.parametrize("change", ["preferred", "pack_size", "removed", "inactive"])
def test_a_supplier_that_changed_meanwhile_is_refused(suggested, db, change):
    manager, store, acme, milk, rice, *_ = suggested
    best = new_supplier(manager, "BEST")
    offer = db.get(SupplierProduct, (UUID(acme["id"]), milk.id))
    if change == "preferred":
        ok(put_product(manager, best, milk, is_preferred=True))
    elif change == "pack_size":
        ok(put_product(manager, acme, milk, pack_size=24))
    elif change == "removed":
        db.delete(offer)
    else:
        db.get(Supplier, UUID(acme["id"])).active = False
    db.flush()
    refused = error(order(manager, acme, line(milk, 1)), 409, "suggestion_outdated")
    assert refused["details"] == {"product_ids": [str(milk.id)]}
    if change == "preferred":
        error(order(manager, best, line(milk, 1)), 409, "suggestion_outdated")
        refresh(manager)
        assert order(manager, best, line(milk, 1)).status_code == 201
    if change != "inactive":
        assert order(manager, acme, line(rice, 1)).status_code == 201


def test_a_product_discontinued_meanwhile_is_refused(suggested, db):
    manager, _, acme, milk, *_ = suggested
    milk.status = "discontinued"
    db.flush()
    error(order(manager, acme, line(milk, 1)), 409, "product_discontinued")


def test_without_costs_view_no_cost_is_shown(suggested, db, clock, client_as):
    manager, store, acme, milk, *_ = suggested
    buyer = buyer_with(db, clock, store, client_as, Permission.PURCHASE_ORDERS_MANAGE)
    refresh(buyer)
    assert all("cost" not in field for field in products(buyer, acme)[0])
    made = order(buyer, acme, line(milk, 1))
    assert made.status_code == 201, made.text
    assert made.json()["lines"][0]["pack_cost_minor"] is None
    assert made.json()["total_cost_minor"] is None
    assert db.scalar(select(PurchaseOrderLine.pack_cost_minor)) == 600


def test_suggestions_need_purchase_orders_manage(suggested, client_as, client):
    _, _, acme, milk, *_ = suggested
    clerk = client_as("stock_clerk")
    for response in (
        clerk.get(URL),
        clerk.get(f"{URL}/products"),
        clerk.post(f"{URL}/refresh"),
        order(clerk, acme, line(milk, 1)),
    ):
        error(response, 403, "forbidden")


# ---- on committed data ------------------------------------------------------------------------


@pytest.fixture
def low(committed, owner_engine, clock):  # noqa: F811
    """The committed store with levels for both products, and three days of sales."""
    with Session(owner_engine) as s:
        store = s.get(Store, committed["store"])
        for product_id in committed["products"]:
            s.add(
                ProductStockLevel(
                    store_id=store.id, product_id=product_id, min_level=5, reorder_level=10
                )
            )
            for n in (1, 2, 3):
                record_movement(
                    system_ctx(s, clock, store.id),
                    product_id=product_id,
                    movement_type=MovementType.SOLD,
                    quantity_delta=-n,
                    reason=None,
                    occurred_at=CUT - n * DAY,
                )
        s.commit()
    return committed


def rebuild(clock, low):
    def act(session):
        return suggestions.refresh(session, low["store"], clock.now()).products

    return act


def buy(clock, low, *product_ids, key=None):
    def act(session):
        lines = [SuggestedLineIn(product_id=p, packs=1) for p in product_ids]
        ctx = full_ctx(session, clock, low["store"])
        return suggestions.order_suggested(ctx, low["supplier"], lines, key or uuid4())[0].number

    return act


def suggested_now(app_engine, low):
    with Session(app_engine) as s:
        return set(
            s.scalars(
                select(PurchaseSuggestion.product_id).where(
                    PurchaseSuggestion.store_id == low["store"]
                )
            )
        )


def commit(app_engine, action):
    with Session(app_engine) as s:
        result = action(s)
        s.commit()
        return result


def test_rebuilds_at_once_follow_one_another(low, app_engine, clock):
    assert together(app_engine, *[rebuild(clock, low)] * 4) == [2, 2, 2, 2]
    with Session(app_engine) as s:
        rebuild(clock, low)(s)
        assert beside(app_engine, s, rebuild(clock, low)) == [2]
    assert suggested_now(app_engine, low) == set(low["products"])


def test_a_rebuild_beside_an_order(low, app_engine, clock):
    commit(app_engine, rebuild(clock, low))
    first, second = low["products"]
    with Session(app_engine) as s:
        assert buy(clock, low, first)(s) == "PO-000001"
        assert suggested_now(app_engine, low) == {first, second}  # readers do not wait
        # only a draft so far, so it comes back
        assert beside(app_engine, s, rebuild(clock, low)) == [2]
    with Session(app_engine) as s:
        rebuild(clock, low)(s)
        assert beside(app_engine, s, buy(clock, low, first)) == ["PO-000002"]
    assert suggested_now(app_engine, low) == {second}


def test_two_managers_order_the_same_products(low, app_engine, clock):
    commit(app_engine, rebuild(clock, low))
    first, second = low["products"]
    with Session(app_engine) as s:
        buy(clock, low, first, second)(s)
        assert beside(app_engine, s, buy(clock, low, second)) == ["suggestion_gone"]


def test_one_key_at_once_orders_once(low, app_engine, clock):
    commit(app_engine, rebuild(clock, low))
    key = uuid4()
    with Session(app_engine) as s:
        buy(clock, low, low["product"], key=key)(s)
        assert beside(app_engine, s, buy(clock, low, low["product"], key=key)) == ["PO-000001"]
    with Session(app_engine) as s:
        count = select(func.count()).select_from(PurchaseOrder)
        assert s.scalar(count.where(PurchaseOrder.store_id == low["store"])) == 1


def test_a_day_summed_up_twice_at_once(low, app_engine, clock):
    def day(session):
        store = session.get(Store, low["store"])
        return daily_sales.summarise_day(session, store, TODAY - DAY, clock.now())

    with Session(app_engine) as s:
        assert day(s) == 2
        assert beside(app_engine, s, day) == [2]


def test_tills_sell_while_a_day_is_summed_up_and_a_store_rebuilt(low, app_engine, clock):
    with Session(app_engine) as s:
        store = s.get(Store, low["store"])
        daily_sales.summarise_day(s, store, TODAY - DAY, clock.now())
        rebuild(clock, low)(s)
        with Session(app_engine) as till:
            till.execute(text("set local lock_timeout = '1s'"))
            for product_id in low["products"]:
                record_movement(
                    system_ctx(till, clock, low["store"]),
                    product_id=product_id,
                    movement_type=MovementType.SOLD,
                    quantity_delta=-1,
                    reason=None,
                )
            till.commit()


def test_two_refreshes_at_once_and_a_till_that_sells(low, app_engine, clock):
    """Days are missing: both sum them up, each day in a transaction of its own, and no till
    waits for that."""
    store_id, now = low["store"], clock.now()

    def fresh(session):
        return suggestions.refresh_now(full_ctx(session, clock, store_id)).products

    with Session(app_engine) as held:
        store = held.get(Store, store_id)
        day = daily_sales.missing_days(held, store, now)[0]
        daily_sales.summarise_day(held, store, day, now)
        with Session(app_engine) as till:  # at once, whatever is held here
            till.execute(text("set local lock_timeout = '500ms'"))
            record_movement(
                system_ctx(till, clock, store_id),
                product_id=low["products"][0],
                movement_type=MovementType.SOLD,
                quantity_delta=-1,
                reason=None,
            )
            till.commit()
        [made] = beside(app_engine, held, fresh)
    assert isinstance(made, int)
    assert together(app_engine, *[fresh] * 3) == [made] * 3
    with Session(app_engine) as s:
        assert daily_sales.missing_days(s, s.get(Store, store_id), now) == []


def test_refresh_goes_on_with_the_days_there_are(low, app_engine, clock, monkeypatch):
    """As at night: a day that cannot be summed up does not stop the list."""
    monkeypatch.setattr(daily_sales, "summarise_day", failing_for(low["store"], None))
    with Session(app_engine) as s:
        assert suggestions.refresh_now(full_ctx(s, clock, low["store"])) is not None
        s.commit()


def test_days_done_stay_done_when_a_later_one_fails(
    low, app_engine, owner_engine, clock, monkeypatch
):
    real = daily_sales.summarise_day

    def fails_on_the_last(session, store, day, now):
        rows = real(session, store, day, now)
        if day == TODAY - DAY:
            raise RuntimeError("the disk is full")
        return rows

    def run():
        return jobs.run_job_detail(
            app_engine, clock, "daily_sales", lambda: jobs.job_daily_sales(app_engine, clock)
        )

    try:
        with monkeypatch.context() as patched:
            patched.setattr(daily_sales, "summarise_day", fails_on_the_last)
            ok_, detail = run()
        assert ok_ is False and "2026-12-17" in detail.pop("error")
        assert detail == {
            "days": 2,
            "product_days": 4,
            "failures": [{"store": "CONPO", "day": "2026-12-17", "error": FULL}],
        }
        with Session(app_engine) as s:
            assert len(days_done(s, s.get(Store, low["store"]))) == 2
        assert run() == (True, {"days": 1, "product_days": 2})
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text("delete from ops_job_runs where job = 'daily_sales'"))


def failing_for(store_id, real):
    """`real`, but it raises for one store."""

    def call(session, store, *args):
        if getattr(store, "id", store) == store_id:
            raise RuntimeError("the disk is full")
        return real(session, store, *args)

    return call


@pytest.fixture
def two_stores(low, owner_engine, clock):
    """A second store, whose id sorts after the first one's, selling the same product."""
    other = None
    try:
        with Session(owner_engine) as s:
            other = make_store(s, clock, code="CONPO9").id
            ctx = system_ctx(s, clock, other)
            s.add(
                ProductStockLevel(
                    store_id=other, product_id=low["product"], min_level=5, reorder_level=10
                )
            )
            record_movement(
                ctx,
                product_id=low["product"],
                movement_type=MovementType.SOLD,
                quantity_delta=-1,
                reason=None,
                occurred_at=CUT - DAY,
            )
            s.commit()
        assert low["store"] < other
        yield low | {"other": other}
    finally:
        purge_store(owner_engine, other)


FULL = "RuntimeError('the disk is full')"


def test_one_stores_sales_failing_does_not_stop_the_rest(
    two_stores, app_engine, clock, monkeypatch
):
    fails = failing_for(two_stores["store"], daily_sales.summarise_day)
    monkeypatch.setattr(daily_sales, "summarise_day", fails)
    failure = {"store": "CONPO", "day": "2026-12-15", "error": FULL}
    with pytest.raises(jobs.JobFailed, match="CONPO") as failed:
        jobs.job_daily_sales(app_engine, clock)
    assert failed.value.detail == {"days": 1, "product_days": 1, "failures": [failure]}
    # the suggestions are rebuilt all the same, for both
    with pytest.raises(jobs.JobFailed) as failed:
        jobs.job_suggestions(app_engine, clock)
    assert failed.value.detail == {
        "stores": 2,
        "days": 0,
        "suggestions": 3,
        "without_supplier": 0,
        "failures": [failure],
    }
    assert suggested_now(app_engine, two_stores) == set(two_stores["products"])


def test_one_stores_suggestions_failing_does_not_stop_the_rest(
    two_stores, app_engine, clock, monkeypatch
):
    fails = failing_for(two_stores["store"], suggestions.refresh)
    monkeypatch.setattr(suggestions, "refresh", fails)
    with pytest.raises(jobs.JobFailed) as failed:
        jobs.job_suggestions(app_engine, clock)
    assert failed.value.detail == {
        "stores": 1,
        "days": 4,
        "suggestions": 1,
        "without_supplier": 0,
        "failures": [{"store": "CONPO", "error": FULL}],
    }


@pytest.mark.parametrize("change", ["pack_size", "preferred"])
def test_a_supplier_changed_while_the_order_is_made(low, app_engine, clock, monkeypatch, change):
    """After the first look at the supplier's product and before the order reads it."""
    commit(app_engine, rebuild(clock, low))
    real = orders.create_order

    def create_after_a_change(*args, **kwargs):
        if change == "pack_size":
            values = {"pack_size": 24}
        else:
            values = {"pack_size": 6, "is_preferred": False}
        with Session(app_engine) as s:
            row = s.get(suppliers.SupplierProduct, (low["supplier"], low["product"]))
            data = suppliers.SupplierProductIn(expected_updated_at=row.updated_at, **values)
        commit(
            app_engine,
            lambda s: suppliers.put_supplier_product(
                full_ctx(s, clock, low["store"]), low["supplier"], low["product"], data
            ),
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(orders, "create_order", create_after_a_change)
    with Session(app_engine) as s, pytest.raises(Conflict) as refused:
        buy(clock, low, low["product"])(s)
    assert refused.value.code == "suggestion_outdated"
    assert low["product"] in suggested_now(app_engine, low)


def test_the_night_before_is_counted_at_five(low, app_engine, clock):
    """At 04:30 the day that ended at 04:00 is too fresh; the suggestions at 05:00 have it."""
    clock.set(CUT + timedelta(minutes=30))
    assert jobs.job_daily_sales(app_engine, clock)["days"] == 2
    clock.set(CUT + timedelta(minutes=60))
    counts = jobs.job_suggestions(app_engine, clock)
    assert counts == {"stores": 1, "days": 1, "suggestions": 2, "without_supplier": 0}
    with Session(app_engine) as s:
        assert set(s.scalars(select(PurchaseSuggestion.sales_days))) == {3}


def test_suggestions_work_on_the_apps_own_sessions(low, owner_engine, settings, clock):
    with Session(owner_engine) as s:
        username = make_user(s, clock, s.get(Store, low["store"])).username
        s.commit()
    supplier = {"id": str(low["supplier"])}
    with TestClient(create_app(settings, clock=clock)) as client:
        login(client, username)
        assert refresh(client)["suppliers"][0]["products"] == 2
        assert ok(client.get(URL))["suppliers"][0]["products"] == 2
        assert len(products(client, supplier)) == 2
        key = uuid4()
        chosen = {"product_id": str(low["product"]), "packs": 3}
        made = order(client, supplier, chosen, key=key)
        assert made.status_code == 201 and made.json()["number"] == "PO-000001"
        again = order(client, supplier, chosen, key=key).json()
        assert again == made.json() | {"replayed_at": made.json()["created_at"]}
        assert [p["product_id"] for p in products(client, supplier)] == [str(low["products"][1])]


@pytest.mark.slow
def test_refresh_with_100k_products(owner_engine, clock, capsys):
    """On a database of its own, committed and analysed, as autovacuum leaves it."""
    admin, name, url = _scratch_db(owner_engine)
    owner = create_engine(url)
    app = create_engine(make_url(url).set(username="sm_app"))
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = url
        command.upgrade(cfg, "head")
        with Session(owner) as s:
            store_id = make_store(s, clock).id
            template = make_product(s, clock, s.get(Store, store_id), sku="T").id
            s.commit()
        p = {"s": store_id, "t": template, "supplier": uuid4(), "day": TODAY, "now": clock.now()}
        for sql in (
            "insert into products (id, sku, name, unit_type, tax_class_id, search_text, "
            "created_at, updated_at) select gen_random_uuid(), 'K' || n, name, unit_type, "
            "tax_class_id, search_text, :now, :now "
            "from products, generate_series(1, 100000) n where id = :t",
            "analyze products",
            "insert into suppliers (id, code, name, active, created_at, updated_at) "
            "values (:supplier, 'BIG', 'Big', true, :now, :now)",
            "insert into supplier_products (supplier_id, product_id, pack_size, is_preferred, "
            "updated_at) select :supplier, id, 12, true, :now from products where sku like 'K%'",
            "insert into product_stock_levels "
            "select :s, id, 10, 40 from products where sku like 'K%'",
            "insert into stock_balances (store_id, product_id, quantity, updated_at) "
            "select :s, id, 20, :now from products where sku like 'K%'",
            "insert into daily_sales_days select :s, cast(:day as date) - n, :now "
            "from generate_series(1, 28) n",
            "insert into product_daily_sales select :s, cast(:day as date) - n, id, n, 0 "
            "from products, generate_series(1, 28) n where sku like 'K%' and sku < 'K2'",
            "analyze",
        ):
            with owner.begin() as conn:
                conn.execute(text(sql), p)
        times = []
        for _ in range(2):  # the second one replaces the first one's rows
            with Session(app) as s:
                started = timer.perf_counter()
                refreshed = suggestions.refresh(s, store_id, clock.now())
                s.commit()
                times.append(timer.perf_counter() - started)
            assert refreshed == suggestions.Refreshed(100_000, 0)
        with capsys.disabled():
            print("\nrefresh with 100000 products:", ", ".join(f"{t:.1f} s" for t in times))
        assert max(times) < 10
    finally:
        owner.dispose()
        app.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
