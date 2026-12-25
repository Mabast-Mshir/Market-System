"""Corrections of posted deliveries: stock, average cost, batches, the order and who sees what."""

import random
import re
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from conftest import login
from factories import make_user, system_ctx
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_goods_in import (  # noqa: F401 - world is a fixture
    GOODS_IN,
    MICRO,
    balance,
    difference,
    post,
    put,
    read,
    sent_order,
    started,
    world,
)
from test_goods_in_concurrency import (  # noqa: F401 - shop is a fixture
    draft,
    lines_seen,
    poster,
    seller,
    shop,
)
from test_goods_in_concurrency import sent_order as sent_on
from test_purchase_orders import (  # noqa: F401 - committed is a fixture
    act,
    beside,
    buyer_with,
    committed,
    fetch,
    line,
    ok,
)
from test_suppliers import audits, error, put_product
from test_supply_import import full_ctx

from supermarket.app import create_app
from supermarket.auth.permissions import Permission
from supermarket.purchasing import corrections, receipts, supplier_returns
from supermarket.purchasing.order_models import PurchaseOrder
from supermarket.purchasing.receipt_models import (
    GoodsReceipt,
    GoodsReceiptCorrection,
    GoodsReceiptLine,
)
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBalance, StockBatch, StockBatchEntry, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store
from supermarket.suppliers.models import SupplierProduct

JAN, FEB, MAR = "2027-01-10", "2027-02-10", "2027-03-10"


def correct(client, receipt, row, **changes):
    """`base_sequence` left out: based on the line as it is now."""
    if "base_sequence" not in changes:
        found = client.get(f"{GOODS_IN}/{receipt['id']}")
        lines = found.json()["lines"] if found.status_code == 200 else []
        now = next((ln for ln in lines if ln["id"] == str(row["id"])), None)
        changes["base_sequence"] = len(now["corrections"]) if now else 0
    sent = {"reason": "Mistyped", "idempotency_key": str(uuid4())} | changes
    return client.post(f"{GOODS_IN}/{receipt['id']}/lines/{row['id']}/correct", json=sent)


def delivered(client, supplier, product, quantity, order=None, **extra):
    """A posted delivery of one line: (the receipt, its line)."""
    receipt = started(client, supplier, order)
    ok(put(client, receipt, product, quantity, **extra))
    posted = ok(post(client, receipt))["receipt"]
    return posted, posted["lines"][0]


def sell(db, clock, store, product, quantity, movement_type=MovementType.SOLD):
    return record_movement(
        system_ctx(db, clock, store.id),
        product_id=product.id,
        movement_type=movement_type,
        quantity_delta=-quantity,
        reason=None,
    )


def held(db, product):
    """(expiry date, what is left) of the product's batches, the empty ones too."""
    rows = db.execute(
        select(StockBatch.expiry_date, StockBatch.quantity_remaining)
        .where(StockBatch.product_id == product.id)
        .order_by(StockBatch.expiry_date, StockBatch.id)
    )
    return [(d.isoformat(), q) for d, q in rows]


def moves(db, product):
    return list(
        db.scalars(
            select(StockMovement)
            .where(
                StockMovement.product_id == product.id,
                StockMovement.movement_type == "receipt_correction",
            )
            .order_by(StockMovement.id)
        )
    )


def without_ids(answer):
    """As text, without the ids: their digits could look like an amount."""
    return re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", str(answer))


def sound(db, store):
    assert verify_ledger(db.connection(), store.id) == []


# ---- quantity ---------------------------------------------------------------------------------


def test_correcting_a_mistyped_delivery_restores_stock_batch_and_cost(
    world,  # noqa: F811
    db,
    clock,
):
    manager, store, acme, _, _, yog, _ = world
    delivered(manager, acme, yog, 10, expiry_date=JAN, pack_cost_minor=500)
    receipt, row = delivered(
        manager, acme, yog, 100, expiry_date=FEB, lot_code="L", pack_cost_minor=500
    )
    sell(db, clock, store, yog, 15)
    clock.advance(timedelta(hours=1))
    answer = ok(correct(manager, receipt, row, quantity=10, reason=" Typed 100 "))
    assert balance(db, store, yog) == (5, 50 * MICRO)
    assert held(db, yog) == [(JAN, 0), (FEB, 5)]
    (moved,) = moves(db, yog)
    assert (moved.quantity_delta, moved.unit_cost_micro) == (-90, 50 * MICRO)
    assert (moved.reference_type, str(moved.reference_id)) == ("goods_receipt", receipt["id"])
    assert (moved.reason, moved.occurred_at) == ("Typed 100", clock.now())
    sound(db, store)

    shown = answer["receipt"]["lines"][0]
    assert (shown["quantity"], shown["effective"]["quantity"]) == (100, 10)  # both are shown
    (made,) = shown["corrections"]
    assert (made["quantity"], made["reason"]) == (10, "Typed 100")
    assert made["corrected_by_name"] and made["corrected_at"]
    assert (made["lot_code"], made["expiry_date"]) == ("L", FEB)
    assert difference(answer, yog) == (0, 0, 10, 0, 0, 0)
    assert read(manager, receipt) == answer["receipt"]
    (entry,) = audits(db, "goods_in.correct")
    assert (entry.before["quantity"], entry.after["quantity"]) == (100, 10)
    assert entry.reason == "Typed 100" and "minor" not in str(entry.after)


def test_the_average_ends_as_if_the_right_quantity_was_typed(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10, pack_size=1, pack_cost_minor=30)
    receipt, row = delivered(manager, acme, milk, 100, pack_size=1, pack_cost_minor=50)
    ok(correct(manager, receipt, row, quantity=10))
    assert balance(db, store, milk) == (20, 40 * MICRO)


def at(client, supplier, product, quantity, cost, **extra):
    """Delivered at `cost` a piece (None: unknown)."""
    return delivered(
        client, supplier, product, quantity, pack_size=1, pack_cost_minor=cost, **extra
    )


def test_a_wrong_cost_leaves_no_trace_in_goods_already_sold(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    at(manager, acme, milk, 100, 100)
    receipt, row = at(manager, acme, milk, 10, 10_000)
    sell(db, clock, store, milk, 10)
    assert balance(db, store, milk) == (100, 1000 * MICRO)
    answer = ok(correct(manager, receipt, row, pack_cost_minor=100))
    assert balance(db, store, milk) == (100, 100 * MICRO)
    assert answer["receipt"]["lines"][0]["corrections"][0]["average_replayed"] is True


def test_correcting_before_later_deliveries_and_going_back(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    at(manager, acme, milk, 10, 20)
    early, early_row = at(manager, acme, milk, 10, 400)  # really 40
    sell(db, clock, store, milk, 10)
    late, late_row = at(manager, acme, milk, 300, 60)  # really 30
    sell(db, clock, store, milk, 5)
    ok(correct(manager, early, early_row, pack_cost_minor=40))
    # 10 at 0.30, then 300 at 0.60
    assert balance(db, store, milk) == (305, 59_032_258)
    ok(correct(manager, late, late_row, quantity=30))
    assert balance(db, store, milk) == (35, 52_500_000)  # it starts from the right average
    ok(correct(manager, early, early_row, pack_cost_minor=60))
    assert balance(db, store, milk) == (35, 55 * MICRO)  # and keeps its own correction
    ok(correct(manager, late, late_row, quantity=0))
    assert balance(db, store, milk) == (5, 40 * MICRO)
    sound(db, store)


def test_the_average_starts_again_below_zero(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    receipt, row = at(manager, acme, milk, 10, 50)
    sell(db, clock, store, milk, 12)
    at(manager, acme, milk, 6, 80)
    assert balance(db, store, milk) == (4, 80 * MICRO)
    ok(correct(manager, receipt, row, quantity=16))  # it was never below zero: 4 left at 0.50
    assert balance(db, store, milk) == (10, 68 * MICRO)
    ok(correct(manager, receipt, row, quantity=1))
    assert balance(db, store, milk) == (-5, 80 * MICRO)


def test_two_lines_of_one_product_in_one_delivery(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    receipt = started(manager, acme)
    ok(put(manager, receipt, milk, 10, pack_size=1, pack_cost_minor=900))
    ok(put(manager, receipt, milk, 0, damaged_quantity=4, pack_size=1, pack_cost_minor=20))
    ok(put(manager, receipt, milk, 10, pack_size=1, pack_cost_minor=30))
    first, damaged, last = ok(post(manager, receipt))["receipt"]["lines"]
    ok(correct(manager, receipt, last, pack_cost_minor=50))
    ok(correct(manager, receipt, first, pack_cost_minor=90))
    assert balance(db, store, milk) == (20, 70 * MICRO)
    ok(correct(manager, receipt, damaged, quantity=20))  # they were good after all
    assert balance(db, store, milk) == (40, 45 * MICRO)


def test_unknown_costs_in_the_history(world, db):  # noqa: F811
    manager, store, acme, *_, eggs = world
    first, first_row = at(manager, acme, eggs, 10, None)
    second, second_row = at(manager, acme, eggs, 10, 60)
    assert balance(db, store, eggs) == (20, 60 * MICRO)
    ok(correct(manager, first, first_row, pack_size=1, pack_cost_minor=20))
    assert balance(db, store, eggs) == (20, 40 * MICRO)
    ok(correct(manager, second, second_row, pack_cost_minor=None))
    assert balance(db, store, eggs) == (20, 20 * MICRO)
    ok(correct(manager, first, first_row, pack_cost_minor=None))
    assert balance(db, store, eggs) == (20, None)  # as if none had ever been typed


def test_the_history_follows_the_stock_not_the_clock(world, db, clock):  # noqa: F811
    """A till reads the time, then waits for the delivery that holds the product, or the other
    way round: what counts is who moved the stock first."""
    manager, store, acme, milk, *_ = world
    ctx = system_ctx(db, clock, store.id)

    def sold(quantity, minutes):
        record_movement(
            ctx,
            product_id=milk.id,
            movement_type=MovementType.SOLD,
            quantity_delta=-quantity,
            reason=None,
            occurred_at=clock.now() + timedelta(minutes=minutes),
        )

    at(manager, acme, milk, 20, 20)
    sold(10, minutes=1)
    receipt, row = at(manager, acme, milk, 10, 400)
    at(manager, acme, milk, 10, 90)
    sold(5, minutes=-1)
    answer = ok(correct(manager, receipt, row, pack_cost_minor=40))
    assert answer["receipt"]["lines"][0]["corrections"][0]["average_replayed"] is True
    assert balance(db, store, milk) == (25, 50 * MICRO)


def test_a_history_that_does_not_add_up_leaves_the_average(world, db, caplog):  # noqa: F811
    manager, store, acme, milk, *_ = world
    at(manager, acme, milk, 10, 20)
    receipt, row = at(manager, acme, milk, 10, 400)
    db.execute(
        text("update goods_receipt_lines set balance_before = 9 where id = :i"), {"i": row["id"]}
    )
    answer = ok(correct(manager, receipt, row, quantity=20, pack_cost_minor=40))
    assert balance(db, store, milk) == (30, 210 * MICRO)  # stock is right, the average as it was
    assert answer["receipt"]["lines"][0]["corrections"][0]["average_replayed"] is False
    assert audits(db, "goods_in.correct")[0].after["average_replayed"] is False
    assert "leads to 29 units, not 30" in caplog.text
    ok(correct(manager, receipt, row, expiry_date=FEB))
    assert db.scalars(
        select(GoodsReceiptCorrection.average_replayed).order_by(GoodsReceiptCorrection.sequence)
    ).all() == [False, None]


def replayed(answer):
    return answer["receipt"]["lines"][0]["corrections"][-1]["average_replayed"]


def found(db, row):
    """The stock and the average a posted line keeps as what it found."""
    return db.execute(
        select(GoodsReceiptLine.balance_before, GoodsReceiptLine.average_before_micro).where(
            GoodsReceiptLine.id == UUID(row["id"])
        )
    ).one()


def sold_with_a_late_id(db, clock, store, product, quantity, monkeypatch):
    """A sale whose movement sorts after everything that follows it."""
    with monkeypatch.context() as patched:
        late = UUID("ffffffff-ffff-7fff-bfff-ffffffffffff")
        patched.setattr("supermarket.stock.service.uuid7", lambda: late)
        sell(db, clock, store, product, quantity)


def test_ids_out_of_order_around_a_later_delivery_are_noticed(
    world,  # noqa: F811
    db,
    clock,
    monkeypatch,
):
    """The end adds up all the same: only what the later delivery found tells."""
    manager, store, acme, milk, *_ = world
    early, early_row = at(manager, acme, milk, 10, 90)  # really 100
    sold_with_a_late_id(db, clock, store, milk, 8, monkeypatch)
    late, late_row = at(manager, acme, milk, 10, 200)
    before = balance(db, store, milk)
    assert found(db, late_row) == (2, 90 * MICRO)
    assert replayed(ok(correct(manager, early, early_row, pack_cost_minor=100))) is False
    assert balance(db, store, milk) == before  # not 150
    # what the later one found came from the wrong cost: correcting it cannot start there
    assert found(db, late_row) == (None, None)
    assert replayed(ok(correct(manager, late, late_row, pack_cost_minor=220))) is False
    assert balance(db, store, milk) == before
    sound(db, store)


def test_a_quantity_corrected_before_a_later_delivery_with_ids_out_of_order(
    world,  # noqa: F811
    db,
    clock,
    monkeypatch,
):
    manager, store, acme, milk, *_ = world
    early, early_row = at(manager, acme, milk, 12, 100)
    sold_with_a_late_id(db, clock, store, milk, 8, monkeypatch)
    _, late_row = at(manager, acme, milk, 10, 200)
    average = balance(db, store, milk)[1]
    assert replayed(ok(correct(manager, early, early_row, quantity=10))) is False
    assert balance(db, store, milk) == (12, average)
    assert found(db, late_row) == (None, None)


def test_a_cost_that_could_not_be_replayed_clears_what_later_lines_found(
    world,  # noqa: F811
    db,
):
    manager, store, acme, milk, *_ = world
    at(manager, acme, milk, 10, 20)
    first, first_row = at(manager, acme, milk, 10, 400)
    second, second_row = at(manager, acme, milk, 10, 60)
    _, eggs_row = at(manager, acme, world[-1], 10, 60)
    db.execute(
        text("update goods_receipt_lines set balance_before = 9 where id = :i"),
        {"i": first_row["id"]},
    )
    assert replayed(ok(correct(manager, first, first_row, pack_cost_minor=40))) is False
    assert found(db, first_row) == (9, 20 * MICRO)  # its own stay: nothing before it changed
    assert found(db, second_row) == (None, None)
    assert found(db, eggs_row) == (0, None)  # another product's
    average = balance(db, store, milk)[1]
    # the quantities alone would have added up, from an average holding the wrong 400
    assert replayed(ok(correct(manager, second, second_row, pack_cost_minor=70))) is False
    assert balance(db, store, milk) == (30, average)
    # a delivery after that has a known start again
    third, third_row = at(manager, acme, milk, 10, 80)
    assert replayed(ok(correct(manager, third, third_row, pack_cost_minor=90))) is True


def test_correct_after_most_was_sold(world, db, clock):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 100, expiry_date=FEB)
    sell(db, clock, store, yog, 95)
    ok(correct(manager, receipt, row, quantity=10))
    assert balance(db, store, yog) == (-85, 50 * MICRO)
    assert held(db, yog) == [(FEB, 0)]
    # up again, from below zero: what was sold short is not on the shelf
    ok(correct(manager, receipt, row, quantity=90))
    assert balance(db, store, yog)[0] == -5
    assert held(db, yog) == [(FEB, 0)]
    ok(correct(manager, receipt, row, quantity=98))
    assert balance(db, store, yog)[0] == 3
    assert held(db, yog) == [(FEB, 3)]
    assert [m.quantity_delta for m in moves(db, yog)] == [-90, 80, 8]
    sound(db, store)


def test_other_batches_give_only_what_the_stock_no_longer_covers(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    undated, row = delivered(manager, acme, milk, 20)
    delivered(manager, acme, milk, 4, expiry_date=JAN)
    delivered(manager, acme, milk, 6, expiry_date=FEB)
    ok(correct(manager, undated, row, quantity=5))
    assert held(db, milk) == [(JAN, 4), (FEB, 6)]  # 15 in stock: nobody else gives anything
    sell(db, clock, store, milk, 3)
    ok(correct(manager, undated, row, quantity=0))
    assert balance(db, store, milk)[0] == 7
    assert held(db, milk) == [(JAN, 1), (FEB, 6)]
    ok(correct(manager, undated, row, quantity=2))
    assert held(db, milk) == [(JAN, 1), (FEB, 6)]  # undated goods open no batch
    sell(db, clock, store, milk, 9)
    short, row = delivered(manager, acme, milk, 5)
    sell(db, clock, store, milk, 5)
    delivered(manager, acme, milk, 2, expiry_date=JAN, lot_code="B")
    delivered(manager, acme, milk, 4, expiry_date=MAR)
    ok(correct(manager, short, row, quantity=2))  # of 6 in batches, 3 were never there
    assert balance(db, store, milk)[0] == 3
    assert [b for b in held(db, milk) if b[1]] == [(MAR, 3)]
    sound(db, store)


def test_goods_that_never_came_and_then_did(world, db):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 10, expiry_date=FEB)
    zero = ok(correct(manager, receipt, row, quantity=0))
    assert balance(db, store, yog)[0] == 0 and held(db, yog) == [(FEB, 0)]
    assert zero["receipt"]["lines"][0]["effective"]["quantity"] == 0
    ok(correct(manager, receipt, row, quantity=12))
    assert balance(db, store, yog) == (12, 50 * MICRO)
    assert held(db, yog) == [(FEB, 12)]  # the same batch
    sound(db, store)


def test_a_line_that_was_all_damaged_can_get_good_goods(world, db):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 0, damaged_quantity=5, expiry_date="2026-12-01")
    error(correct(manager, receipt, row, quantity=3), 422, "already_expired")
    error(correct(manager, receipt, row, quantity=3, expiry_date=None), 422, "expiry_required")
    answer = ok(correct(manager, receipt, row, quantity=3, expiry_date=MAR))
    assert balance(db, store, yog) == (3, 50 * MICRO) and held(db, yog) == [(MAR, 3)]
    assert answer["receipt"]["lines"][0]["effective"]["batch_id"] is not None
    sound(db, store)


# ---- cost -------------------------------------------------------------------------------------


def test_correct_cost_only(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)  # 50 each
    receipt, row = delivered(manager, acme, milk, 12, pack_cost_minor=6000)
    supplier = (UUID(acme["id"]), milk.id)
    assert balance(db, store, milk) == (24, 275 * MICRO)
    answer = ok(correct(manager, receipt, row, pack_cost_minor=840))
    assert balance(db, store, milk) == (24, 60 * MICRO)
    assert moves(db, milk) == []  # nothing moved
    made = db.scalars(select(GoodsReceiptCorrection)).one()
    assert made.movement_id is None
    assert (made.average_before_micro, made.average_after_micro) == (275 * MICRO, 60 * MICRO)
    db.expire_all()
    assert db.get(SupplierProduct, supplier).pack_cost_minor == 840  # typed here, same pack
    shown = answer["receipt"]["lines"][0]
    assert (shown["pack_cost_minor"], shown["effective"]["pack_cost_minor"]) == (6000, 840)
    # another pack size than the supplier's: not what the supplier's pack costs
    ok(correct(manager, receipt, row, pack_size=6))
    assert balance(db, store, milk) == (24, 95 * MICRO)  # 840 for 6
    ok(correct(manager, receipt, row, pack_cost_minor=None))
    assert balance(db, store, milk) == (24, 50 * MICRO)  # unknown: as the goods it joins
    db.expire_all()
    assert db.get(SupplierProduct, supplier).pack_cost_minor == 840
    sound(db, store)


def test_a_newer_price_survives_the_correction_of_an_older_delivery(world, db):  # noqa: F811
    manager, _, acme, milk, *_ = world
    old, old_row = delivered(manager, acme, milk, 12, pack_cost_minor=620)
    new, new_row = delivered(manager, acme, milk, 12, pack_cost_minor=700)

    def now():
        db.expire_all()
        return db.get(SupplierProduct, (UUID(acme["id"]), milk.id)).pack_cost_minor

    ok(correct(manager, old, old_row, pack_cost_minor=630))
    assert now() == 700
    ok(correct(manager, new, new_row, pack_cost_minor=710))
    assert now() == 710  # it was this line's price
    ok(correct(manager, new, new_row, pack_cost_minor=720))
    assert now() == 720


def test_a_quantity_only_correction_leaves_the_suppliers_cost(world, db):  # noqa: F811
    manager, _, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 12, pack_cost_minor=620)
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=700)
    ok(correct(manager, receipt, row, quantity=24, pack_cost_minor=620))  # sent as it is
    db.expire_all()
    assert db.get(SupplierProduct, (UUID(acme["id"]), milk.id)).pack_cost_minor == 700


def test_a_corrected_cost_needs_a_pack_size_somebody_named(world, db):  # noqa: F811
    manager, store, acme, *_, eggs = world
    receipt, row = delivered(manager, acme, eggs, 30)
    error(correct(manager, receipt, row, pack_cost_minor=450), 422, "pack_size_required")
    ok(correct(manager, receipt, row, pack_size=30, pack_cost_minor=450))
    assert balance(db, store, eggs) == (30, 15 * MICRO)
    ok(correct(manager, receipt, row, pack_cost_minor=600))
    assert balance(db, store, eggs) == (30, 20 * MICRO)


def test_corrections_follow_the_latest_values(world, db, clock):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 100, expiry_date=JAN)
    ok(correct(manager, receipt, row, quantity=10))
    sell(db, clock, store, yog, 2)
    ok(correct(manager, receipt, row, expiry_date=FEB))
    ok(correct(manager, receipt, row, quantity=12, pack_cost_minor=600))
    answer = ok(correct(manager, receipt, row, quantity=11, lot_code="B"))
    assert balance(db, store, yog) == (9, 60 * MICRO)
    assert held(db, yog) == [(JAN, 0), (FEB, 0), (FEB, 9)]
    shown = answer["receipt"]["lines"][0]
    assert [c["quantity"] for c in shown["corrections"]] == [10, 10, 12, 11]
    effective = shown["effective"]
    assert (effective["quantity"], effective["pack_cost_minor"]) == (11, 600)
    assert (effective["lot_code"], effective["expiry_date"]) == ("B", FEB)
    assert (shown["quantity"], shown["expiry_date"]) == (100, JAN)
    sound(db, store)


# ---- expiry -----------------------------------------------------------------------------------


def test_correct_expiry_date_moves_the_batch(world, db, clock):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    delivered(manager, acme, yog, 5, expiry_date=FEB)
    receipt, row = delivered(manager, acme, yog, 10, expiry_date=JAN, lot_code="A")
    sell(db, clock, store, yog, 4)
    clock.advance(timedelta(hours=1))
    answer = ok(correct(manager, receipt, row, expiry_date=MAR))
    assert balance(db, store, yog) == (11, 50 * MICRO)
    assert held(db, yog) == [(JAN, 0), (FEB, 5), (MAR, 6)]
    assert moves(db, yog) == []
    batch = db.scalars(select(StockBatch).where(StockBatch.expiry_date == date(2027, 3, 10))).one()
    effective = answer["receipt"]["lines"][0]["effective"]
    assert effective["batch_id"] == str(batch.id) != row["batch_id"]
    assert (batch.lot_code, batch.quantity_received) == ("A", 10)
    assert batch.received_at == clock.now() - timedelta(hours=1)  # when the goods came
    made = db.scalars(select(GoodsReceiptCorrection)).one()
    entries = db.scalars(
        select(StockBatchEntry).where(StockBatchEntry.correction_id == made.id)
    ).all()
    assert sorted(e.quantity_delta for e in entries) == [-6, 6]
    assert all(e.movement_id is None for e in entries)
    sell(db, clock, store, yog, 6)  # the February batch goes first now
    assert held(db, yog) == [(JAN, 0), (FEB, 0), (MAR, 5)]
    sound(db, store)


def test_date_and_quantity_together(world, db, clock):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 100, expiry_date=JAN)
    sell(db, clock, store, yog, 4)
    ok(correct(manager, receipt, row, quantity=10, expiry_date=FEB))
    assert balance(db, store, yog)[0] == 6 and held(db, yog) == [(JAN, 0), (FEB, 6)]
    ok(correct(manager, receipt, row, quantity=20, expiry_date=MAR))
    assert balance(db, store, yog)[0] == 16
    assert held(db, yog) == [(JAN, 0), (FEB, 0), (MAR, 16)]
    # nothing is left to move, but goods that turn up later belong to the right date
    sell(db, clock, store, yog, 16)
    ok(correct(manager, receipt, row, expiry_date=FEB, lot_code="Z"))
    ok(correct(manager, receipt, row, quantity=21))
    assert held(db, yog) == [(JAN, 0), (FEB, 0), (FEB, 1), (MAR, 0)]
    sound(db, store)


def test_a_date_added_or_taken_away(world, db, clock, client_as):  # noqa: F811
    manager, store, acme, milk, _, yog, _ = world
    receipt, row = delivered(manager, acme, milk, 10)
    delivered(manager, acme, milk, 5, expiry_date=FEB)
    sell(db, clock, store, milk, 8)  # 5 of February, 3 undated
    ok(correct(manager, receipt, row, expiry_date=JAN))
    assert held(db, milk) == [(JAN, 7), (FEB, 0)]
    answer = ok(correct(manager, receipt, row, expiry_date=None))
    assert held(db, milk) == [(JAN, 0), (FEB, 0)]
    assert answer["receipt"]["lines"][0]["effective"]["batch_id"] is None
    assert balance(db, store, milk)[0] == 7

    receipt, row = delivered(manager, acme, yog, 5, expiry_date=JAN, lot_code="A")
    error(correct(manager, receipt, row, expiry_date=None), 422, "lot_needs_expiry")
    cleared = correct(manager, receipt, row, expiry_date=None, lot_code=None)
    assert error(cleared, 422, "expiry_required")["details"] == {"line_ids": [row["id"]]}
    error(correct(manager, receipt, row, expiry_date="2026-12-17"), 422, "already_expired")
    clock.advance(timedelta(days=10))
    manager = client_as("manager")
    ok(correct(manager, receipt, row, expiry_date="2026-12-20"))  # passed since, but true
    assert held(db, yog) == [("2026-12-20", 5), (JAN, 0)]
    sound(db, store)


# ---- the order --------------------------------------------------------------------------------


def test_correction_reopens_the_order(world, db):  # noqa: F811
    manager, _, acme, milk, rice, *_ = world
    order = sent_order(manager, acme, line(milk, 3))
    receipt, row = delivered(manager, acme, milk, 36, order)
    done = fetch(manager, order)
    assert done["status"] == "received" and done["closed_at"]
    answer = ok(correct(manager, receipt, row, quantity=30))
    assert difference(answer, milk) == (36, 0, 30, 0, 6, 0)
    listed = ok(manager.get(f"{GOODS_IN}/{receipt['id']}/differences"))
    assert listed["items"] == answer["differences"]
    assert ok(post(manager, receipt)) | {"replayed_at": None} == answer
    again = fetch(manager, order)
    assert (again["status"], again["closed_at"]) == ("partly_received", None)
    assert again["lines"][0]["quantity_received"] == 30
    ok(correct(manager, receipt, row, quantity=0))
    assert fetch(manager, order)["status"] == "sent"
    answer = ok(correct(manager, receipt, row, quantity=40))
    assert difference(answer, milk) == (36, 0, 40, 0, 0, 4)
    assert fetch(manager, order)["status"] == "received"


def test_a_closed_short_order_stays_closed(world):  # noqa: F811
    manager, _, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk, 3))
    receipt, row = delivered(manager, acme, milk, 24, order)
    ok(act(manager, order, "close-short"))
    ok(correct(manager, receipt, row, quantity=12))
    after = fetch(manager, order)
    assert (after["status"], after["closed_short"]) == ("received", True)
    assert after["lines"][0]["quantity_received"] == 12


# ---- requests ---------------------------------------------------------------------------------


def test_correction_replay_is_single(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100)
    other, other_row = delivered(manager, acme, milk, 7)
    key = str(uuid4())
    first = ok(correct(manager, receipt, row, quantity=10, idempotency_key=key))
    assert first["replayed_at"] is None
    again = ok(correct(manager, receipt, row, quantity=10, idempotency_key=key))
    made_at = first["receipt"]["lines"][0]["corrections"][0]["corrected_at"]
    assert again == first | {"replayed_at": made_at}
    assert balance(db, store, milk)[0] == 17
    for late in (
        correct(manager, receipt, row, quantity=11, idempotency_key=key),
        correct(manager, receipt, row, quantity=10, reason="Other", idempotency_key=key),
        correct(manager, other, other_row, quantity=10, idempotency_key=key),
    ):
        error(late, 409, "idempotency_conflict")
    error(correct(manager, receipt, row, quantity=10), 409, "nothing_to_correct")
    assert db.scalar(select(func.count()).select_from(GoodsReceiptCorrection)) == 1


def test_a_correction_names_the_one_it_was_based_on(world, db, clock, client_as):  # noqa: F811
    manager, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100)
    key = str(uuid4())
    ok(correct(manager, receipt, row, quantity=10, base_sequence=0, idempotency_key=key))
    stale = correct(manager, receipt, row, quantity=12, pack_cost_minor=700, base_sequence=0)
    now = error(stale, 409, "line_corrected")["details"]["line"]
    assert now == read(manager, receipt)["lines"][0]
    assert (now["effective"]["quantity"], len(now["corrections"])) == (10, 1)
    error(correct(manager, receipt, row, quantity=12, base_sequence=2), 409, "line_corrected")
    # also when it would change nothing: the values shown were others
    error(correct(manager, receipt, row, quantity=10, base_sequence=0), 409, "line_corrected")
    assert balance(db, store, milk)[0] == 10
    # a repeat finds the first correction, whatever came since
    ok(correct(manager, receipt, row, quantity=12, base_sequence=1))
    again = correct(manager, receipt, row, quantity=10, base_sequence=0, idempotency_key=key)
    assert ok(again)["replayed_at"] and balance(db, store, milk)[0] == 12
    # without costs.view the line of the refusal holds none
    blind = buyer_with(
        db, clock, store, client_as, Permission.GOODS_IN_CORRECT, Permission.GOODS_IN_RECEIVE
    )
    seen_by = error(
        correct(blind, receipt, row, quantity=9, base_sequence=0), 409, "line_corrected"
    )
    line = seen_by["details"]["line"]
    assert line["pack_cost_minor"] is None and line["effective"]["pack_cost_minor"] is None
    assert line["corrections"][0]["pack_cost_minor"] is None and line["cost_missing"] is None
    path = f"{GOODS_IN}/{receipt['id']}/lines/{row['id']}/correct"
    body = {"quantity": 9, "reason": "r", "idempotency_key": str(uuid4())}
    assert manager.post(path, json=body).status_code == 422  # it has to be named


def test_only_lines_of_posted_deliveries(world):  # noqa: F811
    manager, _, acme, milk, *_ = world
    draft = started(manager, acme)
    row = ok(put(manager, draft, milk, 5))
    error(correct(manager, draft, row, quantity=4), 409, "receipt_not_posted")
    ok(manager.post(f"{GOODS_IN}/{draft['id']}/cancel"))
    error(correct(manager, draft, row, quantity=4), 409, "receipt_cancelled")
    receipt, _ = delivered(manager, acme, milk, 5)
    refused = error(correct(manager, receipt, row, quantity=4), 404, "receipt_line_not_found")
    assert "another delivery" in refused["message"]
    error(correct(manager, {"id": uuid4()}, row, quantity=4), 404, "not_found")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"quantity": -1}, "quantity_invalid"),
        ({"quantity": 10**12 + 1}, "quantity_invalid"),
        ({"pack_size": 0}, "pack_size_invalid"),
        ({"pack_cost_minor": 10**12 + 1}, "pack_cost_invalid"),
        ({"lot_code": "A"}, "lot_needs_expiry"),
        ({"lot_code": "x" * 61, "expiry_date": JAN}, "receipt_text_too_long"),
        ({"lot_code": "4111111111111111", "expiry_date": JAN}, "card_number"),
        ({"quantity": 4, "reason": " "}, "reason_required"),
        ({"quantity": 4, "reason": "x" * 501}, "invalid_reason"),
        ({"quantity": 4, "reason": "card 4111111111111111"}, "card_number"),
        ({"quantity": 1.5}, "invalid_request"),
        ({"quantity": 4, "product_id": str(uuid4())}, "invalid_request"),
    ],
)
def test_correction_input_is_checked(world, change, code):  # noqa: F811
    manager, _, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 5)
    error(correct(manager, receipt, row, **change), 422, code)


def test_who_may_correct_and_see_costs(world, db, clock, client_as):  # noqa: F811
    manager, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 12, pack_cost_minor=7776)
    clerk = client_as("stock_clerk")
    error(correct(clerk, receipt, row, quantity=4), 403, "forbidden")
    ok(correct(manager, receipt, row, pack_cost_minor=8880))
    corrector = buyer_with(
        db, clock, store, client_as, Permission.GOODS_IN_CORRECT, Permission.GOODS_IN_RECEIVE
    )
    for change in ({"pack_cost_minor": 1}, {"pack_cost_minor": None}, {"pack_size": 6}):
        error(correct(corrector, receipt, row, **change), 403, "forbidden")
    answer = ok(correct(corrector, receipt, row, quantity=6, pack_size=12))
    for shown in (answer, read(corrector, receipt)):
        assert "7776" not in without_ids(shown) and "8880" not in without_ids(shown)
    shown = answer["receipt"]["lines"][0]
    for part in (shown, shown["effective"], *shown["corrections"]):
        assert part["pack_cost_minor"] is None and part["cost_missing"] is None
    assert balance(db, store, milk) == (6, 740 * MICRO)


def test_corrections_are_insert_only(world, db):  # noqa: F811
    manager, _, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 12)
    ok(correct(manager, receipt, row, quantity=4))
    for statement in (
        "update goods_receipt_corrections set quantity = 5",
        "delete from goods_receipt_corrections",
    ):
        with pytest.raises(DBAPIError, match="permission denied"), db.begin_nested():
            db.execute(text(statement))


# ---- everything at random ---------------------------------------------------------------------


def test_books_stay_sound_whatever_happens(world, db, clock):  # noqa: F811
    """Deliveries, sales, corrections, returns to the supplier and voids in any order: the ledger
    adds up and the batches never hold more than the stock."""
    _, store, acme, milk, *_ = world
    ctx = full_ctx(db, clock, store.id)
    supplier = UUID(acme["id"])
    rng = random.Random(8)
    lines: list[tuple[UUID, UUID]] = []
    open_returns: list[UUID] = []
    seen: dict[str, int] = {}
    expected = 0
    effective: dict[UUID, int] = {}

    def some_date():
        return rng.choice([None, *(date(2027, 1, d) for d in range(1, 6))])

    def deliver():
        receipt_id, line_id, quantity = uuid4(), uuid4(), rng.randint(1, 65)
        receipts.start_receipt(ctx, receipt_id, supplier, None)
        data = receipts.GoodsReceiptLineIn(
            product_id=milk.id,
            quantity=quantity,
            version=0,
            pack_size=12,
            pack_cost_minor=rng.choice([None, rng.randint(0, 2000)]),
            expiry_date=some_date(),
        )
        receipts.put_line(ctx, receipt_id, line_id, data)
        receipts.post_receipt(ctx, receipt_id, lines_seen(ctx.session, receipt_id))
        lines.append((receipt_id, line_id))
        effective[line_id] = quantity
        return quantity

    def sell_some():
        quantity = rng.randint(1, 25)
        sell(db, clock, store, milk, quantity)
        return -quantity

    def correct_one():
        receipt_id, line_id = rng.choice(lines)
        changes = {
            "quantity": rng.choice([0, rng.randint(1, 40)]),
            "pack_cost_minor": rng.choice([None, rng.randint(0, 2000)]),
            "expiry_date": some_date(),
        }
        sent = {k: v for k, v in changes.items() if rng.random() < 0.6} or {"quantity": 41}
        if sent.get("quantity", 0) == effective[line_id] and len(sent) == 1:
            return 0
        data = corrections.ReceiptCorrectionIn(
            reason="r",
            idempotency_key=uuid4(),
            base_sequence=based_on(ctx.session, line_id),
            **sent,
        )
        try:
            corrections.correct_line(ctx, receipt_id, line_id, data)
        except corrections.Conflict as exc:
            assert exc.code == "nothing_to_correct"
            return 0
        change = sent.get("quantity", effective[line_id]) - effective[line_id]
        effective[line_id] += change
        return change

    def send_back():
        batches = db.execute(
            select(StockBatch.id, StockBatch.quantity_remaining).where(
                StockBatch.product_id == milk.id, StockBatch.quantity_remaining > 0
            )
        ).all()
        batch, most = rng.choice(batches) if batches and rng.random() < 0.6 else (None, 15)
        quantity = rng.randint(1, most)
        made, _ = supplier_returns.create_supplier_return(
            ctx,
            supplier_returns.SupplierReturnIn(
                supplier_id=supplier,
                lines=[
                    supplier_returns.SupplierReturnLineIn(
                        product_id=milk.id, quantity=quantity, batch_id=batch, reason="r"
                    )
                ],
                allow_negative=True,
                idempotency_key=uuid4(),
            ),
        )
        open_returns.append(made.id)
        return -quantity

    def void_one():
        if not open_returns:
            return 0
        return_id = open_returns.pop(rng.randrange(len(open_returns)))
        before = db.get(StockBalance, (store.id, milk.id), populate_existing=True).avg_cost_micro
        supplier_returns.void_supplier_return(ctx, return_id, "r")
        after = db.get(StockBalance, (store.id, milk.id), populate_existing=True).avg_cost_micro
        assert after == before
        return sum(ln.quantity for ln in supplier_returns.lines_of(db, return_id))

    expected += deliver()
    for step in range(400):
        clock.advance(timedelta(minutes=1))
        action = rng.choices(
            [deliver, sell_some, correct_one, send_back, void_one], [2, 3, 4, 2, 2]
        )[0]
        expected += action()
        quantity, average = balance(db, store, milk)
        below = "below zero" if quantity < 0 else "in stock"
        seen[f"{action.__name__} {below}"] = seen.get(f"{action.__name__} {below}", 0) + 1
        assert quantity == expected, step
        assert average is None or average >= 0, step
        assert verify_ledger(db.connection(), store.id) == [], (step, action.__name__)
    assert len(seen) == 10 and min(seen.values()) >= 3, seen


@pytest.mark.parametrize("seed", range(4))
def test_corrected_mistakes_end_as_a_history_typed_right(world, db, clock, seed):  # noqa: F811
    """MILK is typed with mistakes that are corrected in any order, also to another wrong value
    first; EGGS lives through the same with everything typed right. Same stock, same average."""
    _, store, acme, milk, *_, eggs = world
    ctx = full_ctx(db, clock, store.id)
    supplier = UUID(acme["id"])
    rng = random.Random(seed)
    wrong: dict[tuple[UUID, UUID], dict] = {}  # the lines to correct, and what is right
    open_returns: list[tuple[UUID, UUID]] = []
    compared = 0

    def values():
        return {
            "quantity": rng.choice([0, *[rng.randint(1, 60)] * 5]),
            "pack_size": rng.choice([1, 6, 12]),
            "pack_cost_minor": rng.choice([None, *[rng.randint(0, 9000)] * 5]),
        }

    def deliver():
        right = [values() for _ in range(rng.choice([1, 1, 2]))]
        typed = [values() if rng.random() < 0.5 else v for v in right]
        for product, lines in ((eggs, right), (milk, typed)):
            receipt_id = uuid4()
            receipts.start_receipt(ctx, receipt_id, supplier, None)
            for line_values, true in zip(lines, right, strict=True):
                line_id = uuid4()
                data = receipts.GoodsReceiptLineIn(
                    product_id=product.id,
                    version=0,
                    damaged_quantity=0 if line_values["quantity"] else 1,
                    **line_values,
                )
                receipts.put_line(ctx, receipt_id, line_id, data)
                if line_values != true:
                    wrong[receipt_id, line_id] = true
            receipts.post_receipt(ctx, receipt_id, lines_seen(ctx.session, receipt_id))

    def both(movement_type, quantity):
        for product in (milk, eggs):
            sell(db, clock, store, product, quantity, movement_type)

    def send_back():
        quantity, made = rng.randint(1, 20), []
        for product in (milk, eggs):
            data = supplier_returns.SupplierReturnIn(
                supplier_id=supplier,
                lines=[
                    supplier_returns.SupplierReturnLineIn(
                        product_id=product.id, quantity=quantity, reason="r"
                    )
                ],
                allow_negative=True,
                idempotency_key=uuid4(),
            )
            made.append(supplier_returns.create_supplier_return(ctx, data)[0].id)
        open_returns.append((made[0], made[1]))

    def void():
        if open_returns:
            for return_id in open_returns.pop(rng.randrange(len(open_returns))):
                supplier_returns.void_supplier_return(ctx, return_id, "r")

    def fix(finally_right=False):
        if not wrong:
            return
        ids = rng.choice(sorted(wrong))
        if finally_right or rng.random() < 0.7:
            to = wrong.pop(ids)
        else:
            to = values()
        data = corrections.ReceiptCorrectionIn(
            reason="r",
            idempotency_key=uuid4(),
            base_sequence=based_on(ctx.session, ids[1]),
            **to,
        )
        try:
            made, _ = corrections.correct_line(ctx, *ids, data)
            assert made.average_replayed is not False
        except corrections.Conflict as exc:
            assert exc.code == "nothing_to_correct"

    actions = [
        deliver,
        lambda: both(MovementType.SOLD, rng.randint(1, 40)),
        lambda: both(MovementType.CUSTOMER_RETURN, -rng.randint(1, 5)),
        send_back,
        void,
        fix,
    ]
    for step in range(120):
        clock.advance(timedelta(seconds=rng.choice([0, 1])))
        rng.choices(actions, [4, 4, 1, 1, 1, 5])[0]()
        while step % 10 == 9 and wrong:
            fix(finally_right=True)
        if not wrong:
            assert balance(db, store, milk) == balance(db, store, eggs), step
            compared += 1
    assert compared >= 12
    sound(db, store)


# ---- on real connections ----------------------------------------------------------------------


def posted_line(app_engine, clock, world, quantity, **extra):  # noqa: F811
    receipt_id, line_id = uuid4(), uuid4()
    product = world["products"][0]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, world["store"])
        receipts.start_receipt(ctx, receipt_id, world["supplier"], None)
        data = receipts.GoodsReceiptLineIn(
            product_id=product, quantity=quantity, version=0, **extra
        )
        receipts.put_line(ctx, receipt_id, line_id, data)
        receipts.post_receipt(ctx, receipt_id, lines_seen(ctx.session, receipt_id))
        s.commit()
    return receipt_id, line_id


def based_on(session, line_id):
    """The number of the line's last correction, as this connection reads it."""
    found = select(func.coalesce(func.max(GoodsReceiptCorrection.sequence), 0))
    return session.scalar(found.where(GoodsReceiptCorrection.line_id == line_id))


def corrector(clock, world, ids, key=None, **changes):  # noqa: F811
    key = key or uuid4()

    def run(session):
        ctx = full_ctx(session, clock, world["store"])
        data = corrections.ReceiptCorrectionIn(
            reason="r", idempotency_key=key, base_sequence=based_on(session, ids[1]), **changes
        )
        return corrections.correct_line(ctx, *ids, data)[0].id

    return run


def test_one_key_at_once_corrects_once(committed, app_engine, clock):  # noqa: F811
    ids = posted_line(app_engine, clock, committed, 100)
    other = posted_line(app_engine, clock, committed, 50)
    key = uuid4()
    with Session(app_engine) as s:
        made = corrector(clock, committed, ids, key, quantity=10)(s)
        twin = corrector(clock, committed, ids, key, quantity=10)
        assert beside(app_engine, s, twin) == [made]
    key = uuid4()
    with Session(app_engine) as s:
        corrector(clock, committed, ids, key, quantity=20)(s)
        elsewhere = corrector(clock, committed, other, key, quantity=20)
        assert beside(app_engine, s, elsewhere) == ["idempotency_conflict"]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (committed["store"], committed["product"])).quantity == 70


def test_two_corrections_of_a_line_at_once(committed, app_engine, clock):  # noqa: F811
    """The second did not know of the first: it is refused, and adds up once it does."""
    ids = posted_line(app_engine, clock, committed, 100, expiry_date=date(2027, 1, 10))
    second = corrector(clock, committed, ids, expiry_date=date(2027, 2, 10))
    with Session(app_engine) as s:
        corrector(clock, committed, ids, quantity=10)(s)
        assert beside(app_engine, s, second) == ["line_corrected"]
    with Session(app_engine) as s:
        assert isinstance(second(s), UUID)
        s.commit()
    with Session(app_engine) as s:
        found = s.scalars(
            select(GoodsReceiptCorrection).order_by(GoodsReceiptCorrection.sequence)
        ).all()
        assert [(c.sequence, c.quantity) for c in found] == [(1, 10), (2, 10)]
        # each finds what it caused: a movement by its key, or the entries by its id
        assert s.get(StockMovement, (found[0].movement_id, found[0].corrected_at)) is not None
        assert (
            s.scalar(select(func.count()).where(StockBatchEntry.correction_id == found[1].id)) == 2
        )
        assert verify_ledger(s.connection(), committed["store"]) == []


def test_corrections_of_two_deliveries_of_a_product_at_once(
    committed,  # noqa: F811
    app_engine,
    clock,
):
    """The second one waits, and starts from what the first one left."""

    early = posted_line(app_engine, clock, committed, 100, pack_size=1, pack_cost_minor=30)
    late = posted_line(app_engine, clock, committed, 10, pack_size=1, pack_cost_minor=50)
    with Session(app_engine) as s:
        corrector(clock, committed, early, quantity=10)(s)
        second = corrector(clock, committed, late, quantity=30)
        assert isinstance(beside(app_engine, s, second)[0], UUID)
    with Session(app_engine) as s:
        found = s.get(StockBalance, (committed["store"], committed["product"]))
        assert (found.quantity, found.avg_cost_micro) == (40, 45 * MICRO)


@pytest.mark.parametrize("correct_first", [True, False])
def test_correcting_beside_another_delivery_of_the_order(
    committed,  # noqa: F811
    app_engine,
    clock,
    correct_first,
):
    order_id = sent_on(app_engine, clock, committed, 6)  # 36 pieces
    product = committed["product"]
    first = draft(app_engine, clock, committed, (product, 36, {}), order_id=order_id)
    second = draft(app_engine, clock, committed, (product, 12, {}), order_id=order_id)
    with Session(app_engine) as s:
        poster(clock, committed, first)(s)
        s.commit()
        line_id = s.scalar(select(GoodsReceiptLine.id).where(GoodsReceiptLine.receipt_id == first))
    with Session(app_engine) as s:
        correction = corrector(clock, committed, (first, line_id), quantity=12)
        post_second = poster(clock, committed, second)
        if correct_first:
            correction(s)
            ((_, (told,)),) = beside(app_engine, s, post_second)
            assert (told["received_before"], told["short"]) == (12, 12)
        else:
            post_second(s)
            assert isinstance(beside(app_engine, s, correction)[0], UUID)
    with Session(app_engine) as s:
        order = s.get(PurchaseOrder, order_id)
        assert (order.status, order.lines[0].quantity_received) == ("partly_received", 24)


def test_correcting_while_a_till_sells(shop, app_engine, clock):  # noqa: F811
    """The till waits for the correction and draws from the batch as it left it."""
    ids = posted_line(app_engine, clock, shop, 5, expiry_date=date(2027, 1, 10))
    with Session(app_engine) as s:
        corrector(clock, shop, ids, quantity=3, expiry_date=date(2027, 2, 10))(s)
        assert beside(app_engine, s, seller(shop, 0)) == ["sold"]
    with Session(app_engine) as s:
        seller(shop, 1)(s)
        third = corrector(clock, shop, ids, quantity=2)
        assert isinstance(beside(app_engine, s, third)[0], UUID)
    with Session(app_engine) as s:
        left = s.execute(
            select(StockBatch.expiry_date, StockBatch.quantity_remaining)
            .where(StockBatch.store_id == shop["store"])
            .order_by(StockBatch.expiry_date)
        ).all()
        assert [tuple(r) for r in left] == [(date(2027, 1, 10), 0), (date(2027, 2, 10), 0)]
        assert s.get(StockBalance, (shop["store"], shop["products"][0])).quantity == 0
        assert verify_ledger(s.connection(), shop["store"]) == []


def test_correcting_and_returning_on_the_apps_own_sessions(
    committed,  # noqa: F811
    owner_engine,
    app_engine,
    settings,
    clock,
):
    """Nothing overridden: every request commits and closes its own session."""
    with Session(owner_engine) as s:
        manager = make_user(s, clock, s.get(Store, committed["store"])).username
        s.commit()
    receipt_id, line_id = posted_line(
        app_engine, clock, committed, 10, expiry_date=date(2027, 1, 10)
    )
    receipt, row = {"id": str(receipt_id)}, {"id": str(line_id)}
    with TestClient(create_app(settings, clock=clock)) as boss:
        login(boss, manager)
        key = str(uuid4())
        dated = ok(correct(boss, receipt, row, expiry_date=FEB, idempotency_key=key))
        again = ok(correct(boss, receipt, row, expiry_date=FEB, idempotency_key=key))
        assert again.pop("replayed_at") and dated.pop("replayed_at") is None and again == dated
        ok(correct(boss, receipt, row, quantity=8, pack_cost_minor=300))
        batch = read(boss, receipt)["lines"][0]["effective"]["batch_id"]
        body = {
            "supplier_id": str(committed["supplier"]),
            "lines": [
                {
                    "product_id": str(committed["product"]),
                    "quantity": 3,
                    "batch_id": batch,
                    "reason": "Leaking",
                }
            ],
            "idempotency_key": str(uuid4()),
        }
        over = body | {"lines": [body["lines"][0] | {"quantity": 9, "batch_id": None}]}
        error(boss.post("/api/supplier-returns", json=over), 409, "supplier_return_over_stock")
        # the refusal used up neither the key nor the number
        made = boss.post("/api/supplier-returns", json=body)
        assert made.status_code == 201, made.text
        again = boss.post("/api/supplier-returns", json=body)
        first = made.json()
        assert again.json() == first | {"replayed_at": first["posted_at"]}
        assert first["number"] == "SR-000001" and first.pop("replayed_at") is None
        path = f"/api/supplier-returns/{first['id']}"
        assert ok(boss.get(path)) == first
        voided = ok(boss.post(f"{path}/void", json={"reason": "Kept"}))
        assert voided["status"] == "voided"
        assert ok(boss.get("/api/supplier-returns"))["items"][0]["status"] == "voided"
    with Session(owner_engine) as s:
        found = s.get(StockBalance, (committed["store"], committed["product"]))
        assert (found.quantity, found.avg_cost_micro) == (8, 50 * MICRO)
        assert s.get(StockBatch, UUID(batch)).quantity_remaining == 8
        assert s.get(GoodsReceiptLine, line_id).quantity == 10  # as it was posted
        assert s.get(GoodsReceipt, receipt_id).status == "posted"
        assert verify_ledger(s.connection(), committed["store"]) == []
