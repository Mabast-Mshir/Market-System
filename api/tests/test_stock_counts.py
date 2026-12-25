"""Stock counts: entries from phones, recounts, the review, posting, and who sees what."""

import random
import threading
import time as timer
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import API_DIR, login
from factories import make_product, make_store, make_user, system_ctx, without_ids
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from test_delivery_corrections import based_on, correct, delivered, held, sound
from test_goods_in_concurrency import (  # noqa: F401 - shop is a fixture
    draft,
    lines_seen,
    seller,
    shop,
    together,
)
from test_purchase_orders import beside, buyer_with, committed, ok  # noqa: F401 - a fixture
from test_schema_checks import _scratch_db
from test_suppliers import audits, error, new_supplier, put_product
from test_supply_import import full_ctx

from supermarket.app import create_app
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.core.errors import Conflict
from supermarket.ops import jobs
from supermarket.purchasing import corrections, receipts, supplier_returns
from supermarket.stock import counts, service
from supermarket.stock.batches import NewBatch
from supermarket.stock.count_models import (
    StockCount,
    StockCountClaim,
    StockCountEntry,
    StockCountOffset,
    StockCountResult,
)
from supermarket.stock.count_rules import CountEntry, correction, expected
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBalance, StockBatch, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store
from supermarket.stores.service import lock_counter
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import SupplierProduct

URL = "/api/stock-counts"
MICRO = 1_000_000


@pytest.fixture
def world(db, clock, client_as):
    """A manager and a clerk; MILK (ACME, 12 for 6.00), RICE by weight, EGGS without a supplier."""
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    milk = make_product(db, clock, store, sku="MILK-1")
    rice = make_product(db, clock, store, sku="RICE-1", unit_type="weight")
    eggs = make_product(db, clock, store, sku="EGGS-1")
    acme = new_supplier(manager)
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=600)
    return manager, client_as("stock_clerk"), store, acme, milk, rice, eggs


def move(db, clock, store, product, quantity, kind=None, **extra):
    kind = kind or (MovementType.SOLD if quantity < 0 else MovementType.RECEIVED)
    return record_movement(
        system_ctx(db, clock, store.id),
        product_id=getattr(product, "id", product),
        movement_type=kind,
        quantity_delta=quantity,
        reason=None,
        **extra,
    )


def start(client, scope="scanned", **extra):
    return ok(client.put(f"{URL}/{uuid4()}", json={"scope": scope} | extra))


def enter(client, count, product, quantity, area="shelf", entry_id=None, at=None, **more):
    """`at`: what moment() said when it was counted; None: just now."""
    sent = {"product_id": str(product.id), "area": area, "quantity": quantity}
    if at is not None:
        sent["age_seconds"] = timer.time() - at
    sent |= {key: [str(entry) for entry in ids] for key, ids in more.items()}
    return client.put(f"{URL}/{count['id']}/entries/{entry_id or uuid4()}", json=sent)


def moment(travel=0.15):
    """Now, with a pause before and after it. An entry counted at this moment is taken to be
    younger by as long as its request travels, so what happens next has to be later than that."""
    timer.sleep(0.003)
    now = timer.time()
    timer.sleep(travel)
    return now


def redo(client, count, product, *entries):
    sent = {"product_id": str(product.id), "entry_ids": [str(e) for e in entries]}
    return client.post(f"{URL}/{count['id']}/recount", json=sent)


def act(client, count, action):
    """Set to zero as whoever sees the count now."""
    path = f"{URL}/{count['id']}"
    sent = {"json": {"version": version_of(client, count)}} if action == "set-to-zero" else {}
    return client.post(f"{path}/{action}", **sent)


def version_of(client, count):
    return ok(client.get(f"{URL}/{count['id']}"))["version"]


def reviewed(client, count):
    return ok(act(client, count, "to-review"))


def post(client, count, version=None):
    version = version or version_of(client, count)
    return client.post(f"{URL}/{count['id']}/post", json={"version": version})


def review(client, count, **params):
    return ok(client.get(f"{URL}/{count['id']}/review", params=params))


def lines(client, count, **params):
    return {
        r["sku"]: (r["counted"], r["expected"], r["difference"])
        for r in review(client, count, **params)["items"]
    }


def uncounted(client, count, **params):
    return ok(client.get(f"{URL}/{count['id']}/uncounted", params=params))


def aside(client, count, **params):
    """(SKU, why, the other count) of what is to be counted by hand."""
    page = ok(client.get(f"{URL}/{count['id']}/set-aside", params=params))
    return [(r["sku"], r["why"], r["other_count"]) for r in page["items"]]


def stock(db, store, product):
    row = db.get(StockBalance, (store.id, product.id), populate_existing=True)
    return (row.quantity, row.avg_cost_micro) if row else (0, None)


def last_move(db, product):
    return db.scalars(
        select(StockMovement)
        .where(StockMovement.product_id == product.id)
        .order_by(StockMovement.id.desc())
        .limit(1)
    ).one()


# ---- counting and posting -----------------------------------------------------------------------


def test_sales_after_the_count_entry_are_kept(world, db, clock):
    """The till sells after the entry, during the review and before posting."""
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10, unit_cost_micro=50 * MICRO)
    count = start(clerk)
    assert (count["number"], count["status"]) == ("SC-000001", "open")
    ok(enter(clerk, count, milk, 7))  # 3 are missing
    move(db, clock, store, milk, -2)
    reviewed(clerk, count)
    move(db, clock, store, milk, -1)
    assert lines(manager, count) == {"MILK-1": (7, 10, -3)}
    posted = ok(post(manager, count))
    assert (posted["status"], posted["progress"]) == (
        "posted",
        {"done": 1, "total": 1, "failed": 0},
    )
    assert stock(db, store, milk) == (4, 50 * MICRO)
    moved = last_move(db, milk)
    assert (moved.movement_type, moved.quantity_delta) == ("count_correction", -3)
    assert (moved.reference_type, str(moved.reference_id)) == ("stock_count", count["id"])
    assert moved.unit_cost_micro == 50 * MICRO
    assert ok(post(manager, count)) == posted  # sent again
    assert stock(db, store, milk)[0] == 4
    (entry,) = audits(db, "stock_count.post")
    assert entry.after == {
        "number": "SC-000001",
        "products": 1,
        "not_found": 0,
        "up": 0,
        "down": 1,
        "failed": 0,
    }
    sound(db, store)


@pytest.mark.parametrize("order", [("shelf", "stockroom"), ("stockroom", "shelf")])
@pytest.mark.parametrize(
    "between", ["sale", "delivery", "corrected", "new corrected", "return", "voided", "waste"]
)
def test_what_moves_between_the_two_areas(world, db, clock, order, between):
    """The shelf holds 6 and the stockroom 12, the system says 20: 2 are missing, whatever
    happens between the two entries."""
    manager, _, store, acme, milk, *_ = world
    there = {"shelf": 6, "stockroom": 12}
    receipt, row = delivered(manager, acme, milk, 20)
    if between == "corrected":
        ok(correct(manager, receipt, row, quantity=110))  # it is corrected back below
    if between == "voided":
        gone = send_back(manager, acme, milk, 5)
    count = start(manager)
    ok(enter(manager, count, milk, there[order[0]], order[0]))
    if between == "sale":
        move(db, clock, store, milk, -1)
        there["shelf"] -= 1
    elif between == "waste":
        move(db, clock, store, milk, -1, MovementType.DAMAGED)
        there["shelf"] -= 1
    elif between == "delivery":
        delivered(manager, acme, milk, 10)
        there["stockroom"] += 10
    elif between == "corrected":
        ok(correct(manager, receipt, row, quantity=20))
    elif between == "new corrected":
        second, its_row = delivered(manager, acme, milk, 100)
        ok(correct(manager, second, its_row, quantity=10))
        there["stockroom"] += 10
    elif between == "return":
        send_back(manager, acme, milk, 3)
        there["stockroom"] -= 3
    else:
        ok(manager.post(f"/api/supplier-returns/{gone}/void", json={"reason": "Never left"}))
    ok(enter(manager, count, milk, there[order[1]], order[1]))
    move(db, clock, store, milk, -1)
    reviewed(manager, count)
    assert lines(manager, count)["MILK-1"][2] == -2
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == sum(there.values()) - 1
    sound(db, store)


def send_back(client, supplier, product, quantity, **extra):
    sent = {
        "supplier_id": supplier["id"],
        "lines": [
            {"product_id": str(product.id), "quantity": quantity, "reason": "damaged"} | extra
        ],
        "idempotency_key": str(uuid4()),
    }
    response = client.post("/api/supplier-returns", json=sent)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_first_count_gives_opening_stock_and_cost(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    count = start(clerk, "all")
    ok(enter(clerk, count, milk, 24))
    ok(enter(clerk, count, milk, 12, "stockroom"))
    ok(enter(clerk, count, rice, 5_400))  # grams
    ok(enter(clerk, count, eggs, 0))
    reviewed(clerk, count)
    (first, *rest) = review(manager, count)["items"]
    assert (first["sku"], first["unit_cost_micro"], first["value_minor"]) == (
        "MILK-1",
        50 * MICRO,
        1800,
    )
    assert [r["sku"] for r in rest] == ["RICE-1", "EGGS-1"]
    ok(post(manager, count))
    assert stock(db, store, milk) == (36, 50 * MICRO)
    assert stock(db, store, rice) == (5_400, None)
    for product, cost in ((milk, 50 * MICRO), (rice, None)):
        moved = last_move(db, product)
        assert (moved.movement_type, moved.unit_cost_micro) == ("opening_balance", cost)
    assert db.scalar(select(func.count()).where(StockMovement.product_id == eggs.id)) == 0
    # the next count of the same product is no opening balance, and the average stays
    db.execute(update(SupplierProduct).values(pack_cost_minor=1200))
    again = start(clerk)
    ok(enter(clerk, again, milk, 40))
    reviewed(clerk, again)
    ok(post(manager, again))
    assert last_move(db, milk).movement_type == "count_correction"
    assert stock(db, store, milk) == (40, 50 * MICRO)


def test_a_product_that_moved_before_has_no_opening_balance(world, db, clock):
    manager, _, store, _, milk, *_ = world
    move(db, clock, store, milk, 3)  # at an unknown cost
    move(db, clock, store, milk, -3)
    count = start(manager)
    ok(enter(manager, count, milk, 5))
    reviewed(manager, count)
    ok(post(manager, count))
    moved = last_move(db, milk)
    assert (moved.movement_type, moved.unit_cost_micro) == ("count_correction", 50 * MICRO)
    assert stock(db, store, milk) == (5, 50 * MICRO)


def test_correction_down_draws_batches(world, db, clock):
    manager, _, store, _, milk, _, eggs = world
    today = clock.now().date()
    for days, quantity in ((40, 6), (10, 4)):
        batch = NewBatch(None, today + timedelta(days=days))
        move(db, clock, store, milk, quantity, new_batch=batch)
        move(db, clock, store, eggs, quantity, new_batch=NewBatch(None, batch.expiry_date))
    count = start(manager)
    ok(enter(manager, count, milk, 5))
    ok(enter(manager, count, eggs, 13))
    reviewed(manager, count)
    ok(post(manager, count))
    assert [q for _, q in held(db, milk)] == [0, 5]  # the earliest first
    assert [q for _, q in held(db, eggs)] == [4, 6]  # the 3 found have no known batch
    sound(db, store)


# ---- entries from a phone -----------------------------------------------------------------------


def test_resending_a_line_does_not_double_it(world, db):
    _, clerk, _, _, milk, _, eggs = world
    count, other = start(clerk), start(clerk)
    entry_id = uuid4()
    first = ok(enter(clerk, count, milk, 5, entry_id=entry_id))
    assert ok(enter(clerk, count, milk, 5, entry_id=entry_id)) == first
    assert db.scalar(select(func.count()).select_from(StockCountEntry)) == 1
    for sent in (
        enter(clerk, count, milk, 6, entry_id=entry_id),
        enter(clerk, count, milk, 5, "stockroom", entry_id=entry_id),
        enter(clerk, count, eggs, 5, entry_id=entry_id),
        enter(clerk, other, milk, 5, entry_id=entry_id),
        redo(clerk, other, milk, entry_id),
        redo(clerk, count, eggs, entry_id),
    ):
        error(sent, 409, "idempotency_conflict")
    # also when counting is over
    reviewed(clerk, count)
    assert ok(enter(clerk, count, milk, 5, entry_id=entry_id)) == first


def test_a_count_sent_twice_is_one(world, db, clock):
    _, clerk, *_ = world
    count_id = uuid4()
    first = ok(clerk.put(f"{URL}/{count_id}", json={"scope": "all"}))
    assert ok(clerk.put(f"{URL}/{count_id}", json={"scope": "all"})) == first
    sent = clerk.put(f"{URL}/{count_id}", json={"scope": "negative"})
    error(sent, 409, "idempotency_conflict")
    assert start(clerk)["number"] == "SC-000002"
    assert len(audits(db, "stock_count.create")) == 2
    other = counts.create_count(
        system_ctx(db, clock, make_store(db, clock, code="OTHER").id), uuid4(), "all"
    )
    assert other.number == "SC-000001"
    error(clerk.get(f"{URL}/{other.id}"), 404, "not_found")
    error(clerk.put(f"{URL}/{other.id}", json={"scope": "all"}), 409, "idempotency_conflict")


def test_a_recount_replaces_and_nothing_comes_back(world, db, clock):
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(clerk)
    old = uuid4()
    ok(enter(clerk, count, milk, 5, entry_id=old))
    lost, late = uuid4(), uuid4()  # sent, but no answer: one arrived, one has not yet
    ok(enter(clerk, count, milk, 1, "stockroom", entry_id=lost))
    error(redo(clerk, count, milk, old), 409, "entries_changed")
    assert redo(clerk, count, milk, old, lost, late).status_code == 204
    # it is still counted here, not in another count
    error(enter(clerk, start(clerk), milk, 1), 409, "in_other_count")

    new = uuid4()
    ok(enter(clerk, count, milk, 8, entry_id=new))
    # everything that was on its way arrives late
    assert ok(enter(clerk, count, milk, 5, entry_id=old))["replaced_at"] is not None
    error(enter(clerk, count, milk, 2, entry_id=late), 409, "entry_replaced")
    assert redo(clerk, count, milk, old, lost, late).status_code == 204
    listed = ok(clerk.get(f"{URL}/{count['id']}/entries", params={"product_id": str(milk.id)}))
    assert [(e["id"], e["quantity"]) for e in listed["items"]] == [(str(new), 8)]
    reviewed(clerk, count)
    assert lines(manager, count) == {"MILK-1": (8, 10, -2)}
    # a recount that comes late does not disturb the review, a new one is refused
    assert redo(clerk, count, milk, old).status_code == 204
    error(redo(clerk, count, milk, new), 409, "count_not_open")


def test_a_recount_without_entries(world):
    _, clerk, _, _, milk, *_ = world
    count = start(clerk)
    assert redo(clerk, count, milk).status_code == 204
    ok(enter(clerk, count, milk, 1))
    error(redo(clerk, count, milk), 409, "entries_changed")


def send_to_recount(client, count, version, *products):
    sent = {"version": version, "product_ids": [str(p.id) for p in products]}
    return client.post(f"{URL}/{count['id']}/send-back", json=sent)


def test_the_reviewer_sends_products_back_in_one_step(world, db, clock):
    """The count opens and they are to be counted again: all of it, or nothing."""
    manager, clerk, store, _, milk, rice, eggs = world
    for product in (milk, rice):
        move(db, clock, store, product, 10)
    count = start(clerk, "all")
    for product in (milk, eggs):
        ok(enter(clerk, count, product, 3))
        ok(enter(manager, count, product, 4, "stockroom"))
    error(send_to_recount(manager, count, 1, milk), 409, "count_not_in_review")
    old = reviewed(clerk, count)["version"]
    ok(act(manager, count, "set-to-zero"))
    error(send_to_recount(manager, count, old, milk), 409, "count_changed")
    seen = version_of(manager, count)
    error(send_to_recount(clerk, count, seen, milk), 403, "forbidden")
    nothing = make_product(db, clock, store, sku="NOTHING")
    error(send_to_recount(manager, count, seen, milk, nothing), 409, "product_not_in_count")
    assert len(ok(manager.get(f"{URL}/{count['id']}/entries"))["items"]) == 5
    assert send_to_recount(manager, count, seen).status_code == 422
    now = ok(send_to_recount(manager, count, seen, milk, rice, milk))
    assert (now["status"], now["version"]) == ("open", seen + 1)
    error(send_to_recount(manager, count, seen, milk), 409, "count_not_in_review")  # sent again
    left = ok(manager.get(f"{URL}/{count['id']}/entries"))["items"]
    assert {e["sku"] for e in left} == {"EGGS-1"} and len(left) == 2
    products = ok(clerk.get(f"{URL}/{count['id']}/products"))["items"]
    assert [(p["sku"], p["again"]) for p in products] == [("MILK-1", True), ("RICE-1", True)]
    (audited,) = audits(db, "stock_count.send_back")
    assert audited.after["product_ids"] == sorted([str(milk.id), str(rice.id)])


def take_out(client, count, product, *entries):
    sent = {"product_id": str(product.id), "entry_ids": [str(e) for e in entries]}
    return client.post(f"{URL}/{count['id']}/take-out", json=sent)


def test_a_product_is_taken_out_of_a_count(world, db, clock):
    """Its entries and its claim go: another count can have it, and nothing late brings it back."""
    manager, clerk, store, _, milk, rice, _ = world
    move(db, clock, store, milk, 10)
    count, other = start(clerk), start(clerk)
    ok(enter(clerk, count, rice, 100))
    old, late = uuid4(), uuid4()
    ok(enter(clerk, count, milk, 5, entry_id=old))
    error(take_out(clerk, count, milk), 409, "entries_changed")
    error(take_out(clerk, count, rice, old), 409, "idempotency_conflict")
    assert take_out(clerk, count, milk, old, late).status_code == 204
    assert ok(enter(clerk, count, milk, 5, entry_id=old))["replaced_at"] is not None
    error(enter(clerk, count, milk, 2, entry_id=late), 409, "entry_replaced")
    ok(enter(clerk, other, milk, 7))
    error(enter(clerk, count, milk, 1), 409, "in_other_count")
    assert take_out(clerk, count, milk, old, late).status_code == 204  # sent again
    error(enter(clerk, count, milk, 1), 409, "in_other_count")
    assert [e["sku"] for e in ok(clerk.get(f"{URL}/{count['id']}/entries"))["items"]] == ["RICE-1"]
    reviewed(clerk, count)
    assert lines(manager, count) == {"RICE-1": (100, 0, 100)}
    (audited,) = audits(db, "stock_count.take_out")
    assert audited.after == {
        "number": "SC-000001",
        "product_id": str(milk.id),
        "entries": 1,
        "counted": 5,
    }
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 10


def test_who_takes_a_product_out_and_when(world, db, clock, client_as):
    """Who counts, while it is open; the reviewer too, who may not count; nobody once it is being
    posted. What was reviewed before is then no longer what would be posted."""
    manager, clerk, store, _, milk, rice, eggs = world
    count = start(clerk)
    entries = {p.id: ok(enter(clerk, count, p, 3))["id"] for p in (milk, rice, eggs)}
    seen = reviewed(clerk, count)["version"]
    error(take_out(clerk, count, rice, entries[rice.id]), 409, "count_not_open")
    reviewer = buyer_with(db, clock, store, client_as, Permission.STOCK_COUNTS_POST)
    assert take_out(reviewer, count, rice, entries[rice.id]).status_code == 204
    error(post(manager, count, seen), 409, "count_changed")
    ok(act(manager, count, "reopen"))
    assert take_out(reviewer, count, milk, entries[milk.id]).status_code == 204
    reviewed(manager, count)
    assert lines(manager, count) == {"EGGS-1": (3, 0, 3)}
    ok(post(manager, count))
    for entry in (entries[eggs.id], uuid4()):
        error(take_out(manager, count, eggs, entry), 409, "count_posted")
    assert take_out(manager, count, milk, entries[milk.id]).status_code == 204  # late
    assert stock(db, store, eggs)[0] == 3
    outsider = buyer_with(db, clock, store, client_as, Permission.STOCK_VIEW)
    error(take_out(outsider, count, eggs, entries[eggs.id]), 403, "forbidden")


def test_a_product_to_be_counted_again_is_taken_out(world, db, clock):
    """It has a claim and no entry. One that the review set to zero goes with its zero."""
    manager, clerk, store, _, milk, rice, _ = world
    for product in (milk, rice):
        move(db, clock, store, product, 10)
    count = start(clerk, "all")
    old = ok(enter(clerk, count, milk, 5))["id"]
    assert redo(clerk, count, milk, old).status_code == 204
    reviewed(clerk, count)
    ok(act(manager, count, "set-to-zero"))
    for product in (milk, rice):
        assert take_out(manager, count, product).status_code == 204
    assert db.scalar(select(func.count()).select_from(StockCountClaim)) == 0
    assert uncounted(manager, count)["count"] == 2


def test_an_entry_replaces_those_of_its_area(world, db, clock):
    """ "Replace": one step, so that the old figure never goes without the new one. What was
    counted in the other area stays as it was counted then."""
    manager, clerk, store, _, milk, rice, _ = world
    move(db, clock, store, milk, 30)
    count = start(clerk)
    back = ok(enter(clerk, count, milk, 20, "stockroom"))["id"]
    first, lost = ok(enter(clerk, count, milk, 12))["id"], uuid4()
    foreign = ok(enter(clerk, count, rice, 1))["id"]

    def instead(quantity, *replaces, entry_id=None, area="shelf"):
        sent = {"product_id": str(milk.id), "area": area, "quantity": quantity}
        sent["replaces"] = [str(e) for e in replaces]
        return clerk.put(f"{URL}/{count['id']}/entries/{entry_id or uuid4()}", json=sent)

    for wrong in (back, foreign):
        error(instead(8, first, wrong), 409, "idempotency_conflict")
    other = ok(enter(manager, count, milk, 1))["id"]
    error(instead(8, first, lost), 409, "entries_changed")
    new = uuid4()
    move(db, clock, store, milk, -2)
    for _ in range(2):  # sent again, it changes nothing
        assert ok(instead(7, first, lost, other, entry_id=new))["replaced_at"] is None
    error(enter(clerk, count, milk, 2, entry_id=lost), 409, "entry_replaced")
    listed = ok(clerk.get(f"{URL}/{count['id']}/entries", params={"product_id": str(milk.id)}))
    assert [(e["area"], e["quantity"]) for e in listed["items"]] == [
        ("shelf", 7),
        ("stockroom", 20),
    ]
    reviewed(clerk, count)
    assert lines(manager, count)["MILK-1"] == (27, 28, -1)


def test_entries_are_checked(world):
    _, clerk, _, _, milk, *_ = world
    count = start(clerk)
    for quantity in (-1, 10**12 + 1):
        error(enter(clerk, count, milk, quantity), 422, "quantity_invalid")
    assert enter(clerk, count, milk, 1.5).status_code == 422
    assert enter(clerk, count, milk, 1, "cellar").status_code == 422
    sent = {"product_id": str(uuid4()), "area": "shelf", "quantity": 1}
    error(clerk.put(f"{URL}/{count['id']}/entries/{uuid4()}", json=sent), 404, "not_found")


def test_entries_page_the_latest_first(world):
    _, clerk, _, _, milk, *_ = world
    count = start(clerk)
    for quantity in range(1, 6):
        ok(enter(clerk, count, milk, quantity))
    path, seen, cursor = f"{URL}/{count['id']}/entries", [], None
    while True:
        page = ok(clerk.get(path, params={"limit": 2} | ({"cursor": cursor} if cursor else {})))
        seen += [e["quantity"] for e in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [5, 4, 3, 2, 1]
    error(clerk.get(path, params={"cursor": "x"}), 422, "invalid_cursor")


# ---- status -------------------------------------------------------------------------------------


def test_the_life_of_a_count(world, db, clock):
    manager, clerk, store, _, milk, *_ = world
    count = start(clerk)
    error(post(manager, count), 409, "count_not_in_review")
    error(act(manager, count, "set-to-zero"), 409, "count_not_in_review")
    ok(enter(clerk, count, milk, 1))
    before = reviewed(clerk, count)
    assert reviewed(clerk, count) == before  # sent again
    error(enter(clerk, count, milk, 1), 409, "count_not_open")
    assert ok(act(clerk, count, "reopen"))["status"] == "open"
    assert ok(act(clerk, count, "reopen"))["status"] == "open"
    ok(enter(clerk, count, milk, 1))
    reviewed(clerk, count)
    error(post(manager, count, before["version"]), 409, "count_changed")  # not what was seen
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 2
    for sent in (
        enter(clerk, count, milk, 1),
        redo(clerk, count, milk, uuid4()),
        *(act(manager, count, a) for a in ("to-review", "reopen", "cancel", "set-to-zero")),
        manager.get(f"{URL}/{count['id']}/uncounted"),
    ):
        error(sent, 409, "count_posted")
    assert lines(manager, count) == {"MILK-1": (2, 0, 2)}  # still to be read


def test_a_cancelled_count_lets_its_products_go(world, db, clock):
    manager, clerk, store, _, milk, *_ = world
    count, other = start(clerk), start(clerk)
    ok(enter(clerk, count, milk, 1))
    found = error(enter(clerk, other, milk, 1), 409, "in_other_count")
    assert found["details"] == {"number": "SC-000001"}
    reviewed(clerk, count)
    assert ok(act(clerk, count, "cancel"))["status"] == "cancelled"
    assert ok(act(clerk, count, "cancel"))["status"] == "cancelled"
    ok(enter(clerk, other, milk, 1))
    for sent in (
        enter(clerk, count, milk, 1),
        *(act(manager, count, a) for a in ("to-review", "reopen", "set-to-zero")),
        post(manager, count),
    ):
        error(sent, 409, "count_cancelled")
    assert stock(db, store, milk)[0] == 0


def test_counts_are_listed(world, clock):
    _, clerk, *_ = world
    made = []
    for _ in range(3):
        made.append(start(clerk)["number"])
        clock.set(clock.now() + timedelta(minutes=1))
    first = ok(clerk.get(URL, params={"limit": 2}))
    rest = ok(clerk.get(URL, params={"cursor": first["next_cursor"]}))
    assert [c["number"] for c in first["items"] + rest["items"]] == made[::-1]
    act(clerk, first["items"][0], "cancel")
    listed = ok(clerk.get(URL, params={"status": "open"}))["items"]
    assert [c["number"] for c in listed] == made[1::-1]


# ---- scope, and what was not counted ------------------------------------------------------------


def test_uncounted_products_untouched_by_default(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    move(db, clock, store, milk, 10)
    move(db, clock, store, rice, 900)
    move(db, clock, store, eggs, 2)
    move(db, clock, store, eggs, -2)  # none left, and none counted: not worth listing
    count = start(clerk, "all")
    ok(enter(clerk, count, milk, 9))
    listed = uncounted(manager, count)
    assert listed["count"] == 1
    assert [(r["sku"], r["quantity"]) for r in listed["items"]] == [("RICE-1", 900)]
    reviewed(clerk, count)
    ok(post(manager, count))
    assert (stock(db, store, milk)[0], stock(db, store, rice)[0]) == (9, 900)


def test_not_found_sets_zero(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    move(db, clock, store, milk, 10)
    move(db, clock, store, rice, 900)
    move(db, clock, store, eggs, -4)
    catalogue.update_product(
        system_ctx(db, clock, store.id), rice.id, catalogue.ProductPatch(status="discontinued")
    )
    other = start(clerk)
    ok(enter(clerk, other, eggs, 0))
    count = start(clerk, "all")
    ok(enter(clerk, count, milk, 9))
    before = reviewed(clerk, count)
    listed = uncounted(manager, count)
    assert (listed["count"], listed["set_aside"]) == (1, 1)
    assert (listed["pieces"], listed["grams"]) == (0, 900)
    assert [(r["sku"], r["status"]) for r in listed["items"]] == [("RICE-1", "discontinued")]
    assert aside(manager, count) == [("EGGS-1", "counted", "SC-000001")]
    error(act(clerk, count, "set-to-zero"), 403, "forbidden")
    done = ok(act(manager, count, "set-to-zero"))
    assert (done["products"], done["set_aside"]) == (1, 1)
    assert done["count"]["version"] == before["version"] + 1
    again = ok(act(manager, count, "set-to-zero"))
    assert (again["products"], again["count"]) == (0, done["count"])
    (entry,) = db.scalars(select(StockCountEntry).where(StockCountEntry.not_found))
    assert (entry.product_id, entry.quantity, entry.balance_at_entry) == (rice.id, 0, 900)
    assert db.get(StockCount, UUID(count["id"])).created_by != entry.counted_by is not None
    (audited,) = audits(db, "stock_count.set_to_zero")
    assert audited.actor_user_id == entry.counted_by
    assert audited.after == {"number": "SC-000002", "products": 1, "set_aside": 1}
    move(db, clock, store, rice, -100)  # it was there after all: the sale is kept
    ok(post(manager, count))
    assert stock(db, store, rice)[0] == -100
    assert stock(db, store, eggs)[0] == -4


def test_what_arrived_or_was_counted_since_is_not_set_to_zero(world, db, clock):
    """The count begins; then a delivery, a return at the till, another count that is posted, and
    a delivery line first said to be all damaged. Only what nothing happened to is set to zero."""
    manager, _, store, acme, milk, rice, eggs = world
    names = ("BACK", "GONE", "LATE", "SOLD", "TYPED", "LESS")
    more = {n: make_product(db, clock, store, sku=n) for n in names}
    for product in (milk, rice, eggs, *more.values()):
        move(db, clock, store, product, 10)
    count = start(manager, "all")
    delivered(manager, acme, milk, 5)
    count_all(manager, rice, 8)
    move(db, clock, store, more["BACK"], 1, MovementType.CUSTOMER_RETURN)
    receipt, row = delivered(manager, acme, more["LATE"], 0, damaged_quantity=2)
    ok(correct(manager, receipt, row, quantity=2))
    live = start(manager)
    ok(enter(manager, live, eggs, 10))
    move(db, clock, store, more["SOLD"], -1)
    adjust(manager, more["TYPED"], 4)
    adjust(manager, more["LESS"], -4)
    reviewed(manager, count)
    assert [r["sku"] for r in uncounted(manager, count)["items"]] == ["GONE", "LESS", "SOLD"]
    expected_aside = [
        ("BACK", "arrived", None),
        ("EGGS-1", "counted", "SC-000003"),
        ("LATE", "arrived", None),
        ("MILK-1", "arrived", None),
        ("RICE-1", "counted", "SC-000002"),
        ("TYPED", "arrived", None),
    ]
    assert aside(manager, count) == expected_aside
    first = ok(manager.get(f"{URL}/{count['id']}/set-aside", params={"limit": 2}))
    assert first["count"] == 6
    assert aside(manager, count, cursor=first["next_cursor"]) == expected_aside[2:]
    done = ok(act(manager, count, "set-to-zero"))
    assert (done["products"], done["set_aside"]) == (3, 6)
    ok(post(manager, count))
    left = [stock(db, store, p)[0] for p in (milk, rice, eggs, *more.values())]
    assert left == [15, 8, 10, 11, 0, 12, 0, 14, 0]


def test_a_product_recounted_but_not_counted_again(world, db, clock):
    """It is not counted: it can be set to zero, unless goods of it arrived."""
    manager, _, store, acme, milk, rice, eggs = world
    for product in (milk, rice):
        move(db, clock, store, product, 10)
    count = start(manager, "all")
    for product in (milk, rice):
        entry = ok(enter(manager, count, product, 4))
        assert redo(manager, count, product, entry["id"]).status_code == 204
    delivered(manager, acme, rice, 5)
    later = start(manager, "all")
    assert [sku for sku, *_ in aside(manager, later)] == ["MILK-1", "RICE-1"]
    reviewed(manager, count)
    assert [r["sku"] for r in uncounted(manager, count)["items"]] == ["MILK-1"]
    done = ok(act(manager, count, "set-to-zero"))
    assert (done["products"], done["set_aside"]) == (1, 1)
    ok(post(manager, count))
    assert (stock(db, store, milk)[0], stock(db, store, rice)[0]) == (0, 15)
    assert audits(db, "stock_count.post")[-1].after["products"] == 1


def test_a_count_posted_before_this_one_began_does_not_matter(world, db, clock):
    manager, _, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count_all(manager, milk, 9)
    count = start(manager, "all")
    assert aside(manager, count) == []
    assert uncounted(manager, count)["count"] == 1


def test_what_came_into_the_category_since_is_not_set_to_zero(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    ctx = system_ctx(db, clock, store.id)
    food = catalogue.create_category(ctx, parent_id=None, name={"en": "Food"})
    fresh = catalogue.create_category(ctx, parent_id=food.id, name={"en": "Fresh"})
    other = catalogue.create_category(ctx, parent_id=None, name={"en": "Other"})
    milk.category_id = rice.category_id = food.id
    eggs.category_id = other.id
    db.flush()
    for product in (milk, rice, eggs):
        move(db, clock, store, product, 10)
    count = start(clerk, "category", category_id=str(food.id))
    ok(enter(clerk, count, rice, 4))
    eggs.category_id, milk.category_id, rice.category_id = fresh.id, fresh.id, other.id
    db.flush()
    entry_id = uuid4()  # counted here already: it stays in it
    ok(enter(clerk, count, rice, 6, "stockroom", entry_id=entry_id))
    error(redo(clerk, count, rice, entry_id), 409, "entries_changed")
    known = ok(clerk.get(f"{URL}/{count['id']}/entries"))["items"]
    assert redo(clerk, count, rice, *(e["id"] for e in known)).status_code == 204
    ok(enter(clerk, count, rice, 9))  # also after a recount
    reviewed(clerk, count)
    assert aside(manager, count) == [("EGGS-1", "category", None)]
    assert ok(act(manager, count, "set-to-zero"))["products"] == 1
    ok(post(manager, count))
    assert [stock(db, store, p)[0] for p in (milk, rice, eggs)] == [0, 9, 10]
    assert ok(clerk.get(f"{URL}/{count['id']}/products"))["items"] == []


def test_a_product_to_be_counted_again_is_never_dropped(world, db, clock):
    """It left the category, or the count is only of what is scanned, or none is in stock: nothing
    sets it to zero, and the reviewer sees that it was not counted."""
    manager, clerk, store, _, milk, rice, eggs = world
    ctx = system_ctx(db, clock, store.id)
    food = catalogue.create_category(ctx, parent_id=None, name={"en": "Food"})
    milk.category_id = eggs.category_id = food.id
    db.flush()
    for product in (milk, rice):
        move(db, clock, store, product, 10)
    category = start(clerk, "category", category_id=str(food.id))
    scanned = start(clerk)
    for count, product in ((category, milk), (category, eggs), (scanned, rice)):
        entry = ok(enter(clerk, count, product, 4))
        assert redo(clerk, count, product, entry["id"]).status_code == 204
    milk.category_id = None
    db.flush()
    again = {
        count["id"]: [
            (p["sku"], p["counted"], p["again"])
            for p in ok(clerk.get(f"{URL}/{count['id']}/products"))["items"]
        ]
        for count in (category, scanned)
    }
    assert again == {
        category["id"]: [("EGGS-1", False, True), ("MILK-1", False, True)],
        scanned["id"]: [("RICE-1", False, True)],
    }
    reviewed(clerk, category)
    assert uncounted(manager, category)["set_aside"] == 2
    assert aside(manager, category) == [("EGGS-1", "recount", None), ("MILK-1", "recount", None)]
    done = ok(act(manager, category, "set-to-zero"))
    assert (done["products"], done["set_aside"]) == (0, 2)
    assert aside(manager, scanned) == [("RICE-1", "recount", None)]
    ok(enter(clerk, scanned, rice, 9))
    assert aside(manager, scanned) == []
    assert ok(clerk.get(f"{URL}/{scanned['id']}/products"))["items"] == []


def test_a_zero_of_the_review_is_not_told_as_counted(world, db, clock):
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, -2)
    count = start(clerk, "negative")
    reviewed(clerk, count)
    ok(act(manager, count, "set-to-zero"))
    ok(act(clerk, count, "reopen"))
    (product,) = ok(clerk.get(f"{URL}/{count['id']}/products"))["items"]
    assert (product["counted"], product["again"]) == (False, False)


def test_set_to_zero_is_for_what_was_reviewed(world, db, clock):
    manager, _, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(manager, "all")
    seen = reviewed(manager, count)["version"]
    ok(act(manager, count, "reopen"))
    reviewed(manager, count)
    path = f"{URL}/{count['id']}/set-to-zero"
    error(manager.post(path, json={"version": seen}), 409, "count_changed")
    assert manager.post(path).status_code == 422
    assert db.scalar(select(func.count()).select_from(StockCountEntry)) == 0


def test_a_clerk_recounts_a_product_that_was_set_to_zero(world, db, clock):
    """They are not told of the zero, and it is not in their way."""
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(clerk, "all")
    reviewed(clerk, count)
    ok(act(manager, count, "set-to-zero"))
    ok(act(clerk, count, "reopen"))
    assert ok(clerk.get(f"{URL}/{count['id']}/entries"))["items"] == []
    assert len(ok(manager.get(f"{URL}/{count['id']}/entries"))["items"]) == 1
    assert redo(clerk, count, milk).status_code == 204
    ok(enter(clerk, count, milk, 9))
    reviewed(clerk, count)
    assert lines(manager, count) == {"MILK-1": (9, 10, -1)}
    (live,) = ok(manager.get(f"{URL}/{count['id']}/entries"))["items"]
    assert live["not_found"] is False


def test_a_product_set_to_zero_is_found_after_all(world, db, clock):
    """Reopened: 700 g were in the stockroom, 100 g of them delivered since."""
    manager, clerk, store, acme, _, rice, _ = world
    move(db, clock, store, rice, 900)
    count = start(clerk, "all")
    reviewed(clerk, count)
    ok(act(manager, count, "set-to-zero"))
    ok(act(clerk, count, "reopen"))
    delivered(manager, acme, rice, 100)
    ok(enter(clerk, count, rice, 700, "stockroom"))
    reviewed(clerk, count)
    assert lines(manager, count) == {"RICE-1": (700, 1000, -300)}


def test_a_category_includes_those_below_it(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    ctx = system_ctx(db, clock, store.id)
    food = catalogue.create_category(ctx, parent_id=None, name={"en": "Food"})
    fresh = catalogue.create_category(ctx, parent_id=food.id, name={"en": "Fresh"})
    milk.category_id, rice.category_id = fresh.id, food.id
    db.flush()
    for product in (milk, rice, eggs):
        move(db, clock, store, product, 10)
    count = start(clerk, "category", category_id=str(food.id))
    assert count["category_name"] == {"en": "Food"}
    assert [r["sku"] for r in uncounted(manager, count)["items"]] == ["MILK-1", "RICE-1"]
    ok(enter(clerk, count, milk, 10))
    error(enter(clerk, count, eggs, 10), 409, "product_not_in_count")
    reviewed(clerk, count)
    assert ok(act(manager, count, "set-to-zero"))["products"] == 1
    for sent in (
        {"scope": "category"},
        {"scope": "all", "category_id": str(food.id)},
    ):
        error(clerk.put(f"{URL}/{uuid4()}", json=sent), 422, "count_category_invalid")
    missing = {"scope": "category", "category_id": str(uuid4())}
    error(clerk.put(f"{URL}/{uuid4()}", json=missing), 404, "not_found")


def test_a_count_of_negative_stock_keeps_its_products(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    move(db, clock, store, milk, -2)
    move(db, clock, store, eggs, -1)
    count = start(clerk, "negative")
    move(db, clock, store, rice, -5)  # later: not in this count
    move(db, clock, store, eggs, 3)
    path = f"{URL}/{count['id']}/products"
    ok(enter(clerk, count, milk, 4))
    page = ok(clerk.get(path, params={"limit": 1}))
    rest = ok(clerk.get(path, params={"cursor": page["next_cursor"]}))
    listed = page["items"] + rest["items"]
    assert [(p["sku"], p["counted"]) for p in listed] == [("EGGS-1", False), ("MILK-1", True)]
    assert "quantity" not in listed[0]
    error(enter(clerk, count, rice, 1), 409, "product_not_in_count")
    assert uncounted(manager, count)["items"] == []
    assert aside(manager, count) == [("EGGS-1", "arrived", None)]
    reviewed(clerk, count)
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 4


def test_a_scanned_count_lists_nothing_as_uncounted(world, db, clock):
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(clerk)
    assert uncounted(manager, count) == {
        "count": 0,
        "pieces": 0,
        "grams": 0,
        "set_aside": 0,
        "items": [],
        "next_cursor": None,
    }


def test_uncounted_products_page_by_sku(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    for product, quantity in ((milk, 20), (rice, 10), (eggs, -4)):
        move(db, clock, store, product, quantity)
    count = start(clerk, "all")
    first = uncounted(manager, count, limit=2)
    rest = uncounted(manager, count, cursor=first["next_cursor"])
    assert (first["count"], rest["count"], rest["next_cursor"]) == (3, 3, None)
    # what setting them to zero takes away, or adds to stock below zero, on all pages
    assert (first["pieces"], first["grams"]) == (rest["pieces"], rest["grams"]) == (24, 10)
    skus = [r["sku"] for r in first["items"] + rest["items"]]
    assert skus == ["EGGS-1", "MILK-1", "RICE-1"]
    assert [r["value_minor"] for r in first["items"]] == [None, 1000]  # at what ACME asks


# ---- entries that arrive late -------------------------------------------------------------------


def entry_of(db, **where):
    return db.scalars(
        select(StockCountEntry).filter_by(**where).execution_options(populate_existing=True)
    ).one()


def test_a_late_entry_is_judged_when_it_was_counted(world, db, clock):
    """7 of 10 are there. Before that arrives, 2 are sold, 5 delivered, 1 sent back, 1 thrown
    away and 1 brought back: they are neither missing nor extra."""
    manager, clerk, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10)
    count = start(clerk)
    at = moment()
    move(db, clock, store, milk, -2)
    delivered(manager, acme, milk, 5)
    send_back(manager, acme, milk, 1)
    move(db, clock, store, milk, -1, MovementType.DAMAGED)
    move(db, clock, store, milk, 1, MovementType.CUSTOMER_RETURN)
    entry_id = uuid4()
    first = ok(enter(clerk, count, milk, 7, entry_id=entry_id, at=at))
    kept = entry_of(db, id=entry_id)
    assert (kept.balance_at_entry, kept.received_at_entry) == (10, 10)
    # sent again it is older, and still the same entry, judged as at first
    assert ok(enter(clerk, count, milk, 7, entry_id=entry_id, at=at - 600)) == first
    assert ok(enter(clerk, count, milk, 7, entry_id=entry_id)) == first
    assert entry_of(db, id=entry_id).ledger_position == kept.ledger_position
    reviewed(clerk, count)
    assert lines(manager, count) == {"MILK-1": (7, 10, -3)}
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 7 - 2 + 5 - 1 - 1 + 1
    sound(db, store)


def test_how_late_an_entry_came(world, db, clock):
    """Told to the reviewer. It says when it was counted, and was not before the count began."""
    manager, clerk, store, _, milk, rice, eggs = world
    count = start(clerk)
    ok(enter(clerk, count, milk, 1))
    ok(enter(clerk, count, milk, 1, "stockroom", at=timer.time() - 1500))
    late = ok(enter(clerk, count, rice, 1, at=timer.time() - 12 * 3600 + 60))
    assert late["counted_at"] == ok(clerk.get(f"{URL}/{count['id']}"))["created_at"]
    ok(enter(clerk, count, eggs, 1))
    rows = {r["sku"]: r["late_seconds"] for r in review(manager, count)["items"]}
    assert rows == {"MILK-1": 1500, "RICE-1": 12 * 3600 - 60, "EGGS-1": 0}
    place = db.get(StockCount, UUID(count["id"])).start_position
    assert entry_of(db, id=UUID(late["id"])).ledger_position > place


def test_an_entry_that_is_too_old_is_counted_again(world):
    _, clerk, _, _, milk, *_ = world
    count = start(clerk)
    entry_id = uuid4()
    error(
        enter(clerk, count, milk, 1, entry_id=entry_id, at=timer.time() - 43_260),
        422,
        "entry_too_old",
    )
    ok(enter(clerk, count, milk, 1, entry_id=entry_id))  # nothing was recorded under it
    for age in (-1, "NaN", "Infinity"):
        sent = {"product_id": str(milk.id), "area": "shelf", "quantity": 1, "age_seconds": age}
        assert clerk.put(f"{URL}/{count['id']}/entries/{uuid4()}", json=sent).status_code == 422


@pytest.mark.parametrize(
    "arrival", [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)]
)
@pytest.mark.parametrize(
    "order",
    [
        ("stockroom", "shelf", "shelf"),
        ("shelf", "stockroom", "shelf"),
        ("stockroom", "stockroom", "shelf"),
    ],
)
def test_entries_out_of_order_give_the_same_result(world, db, clock, order, arrival):
    """12 and 6 are there, the system says 20 too many of an old delivery. Between counting the
    parts that is corrected, more is delivered, and some sold. Whichever part arrives first,
    what is stored of each, and what comes of it, is the same as if each had come at once."""
    manager, _, store, acme, milk, _, eggs = world
    put_product(manager, acme, eggs, pack_size=12, pack_cost_minor=600)
    found = []
    counts_ = [start(manager), start(manager)]
    documents = [delivered(manager, acme, product, 40) for product in (milk, eggs)]
    parts = []
    for n, area in enumerate(order):
        ok(enter(manager, counts_[1], eggs, n + 5, area))  # the twin's come at once
        parts.append((area, n + 5, moment()))
        for product, (receipt, row) in zip((milk, eggs), documents, strict=True):
            if n < 2:
                ok(correct(manager, receipt, row, quantity=30 - 10 * n))
                delivered(manager, acme, product, 3)
            move(db, clock, store, product, -1)
    for n in arrival:
        area, quantity, at = parts[n]
        ok(enter(manager, counts_[0], milk, quantity, area, at=at))
    for count, product in zip(counts_, (milk, eggs), strict=True):
        rows = db.execute(
            select(
                StockCountEntry.quantity,
                StockCountEntry.balance_at_entry,
                StockCountEntry.received_at_entry,
                StockCountEntry.corrected_at_entry,
            )
            .where(StockCountEntry.product_id == product.id)
            .order_by(StockCountEntry.ledger_position)
        ).all()
        reviewed(manager, count)
        line = only_line(manager, count)
        ok(post(manager, count))
        found.append((rows, line["expected"], line["difference"], stock(db, store, product)[0]))
    assert found[0] == found[1]
    assert any(row.corrected_at_entry for row in found[0][0])
    sound(db, store)


def test_a_late_entry_after_another_count_corrected_the_product(world, db, clock):
    """The system says 100 and 90 are there. Another count finds that, then this one without a
    connection. The other one corrects it, and 4 are sold. The 10 are not corrected twice, also if
    the delivery behind them is corrected in between."""
    manager, _, store, acme, milk, _, eggs = world
    for product, mended in ((milk, False), (eggs, True)):
        receipt, row = delivered(manager, acme, product, 100)
        count, other = start(manager), start(manager)
        ok(enter(manager, other, product, 90))
        at = moment()
        reviewed(manager, other)
        ok(post(manager, other))
        if mended:
            ok(correct(manager, receipt, row, quantity=90))
        move(db, clock, store, product, -4)
        ok(enter(manager, count, product, 90, at=at))
        reviewed(manager, count)
        assert only_line(manager, count)["difference"] == 0
        ok(post(manager, count))
        assert stock(db, store, product)[0] == 86
    sound(db, store)


@pytest.mark.parametrize("what", ["recount", "taken_out", "replaced", "sent_back"])
def test_an_entry_from_before_a_recount_is_not_used(world, db, clock, what):
    """5 were counted without a connection. Before they arrive the product was counted again:
    they are refused, with why and when, and not added on top."""
    manager, clerk, store, _, milk, rice, _ = world
    move(db, clock, store, milk, 10)
    count = start(clerk)
    ok(enter(clerk, count, rice, 1))
    known = ok(enter(clerk, count, milk, 4))["id"]
    at, entry_id = moment(), uuid4()
    if what == "recount":
        assert redo(clerk, count, milk, known).status_code == 204
    elif what == "taken_out":
        assert take_out(clerk, count, milk, known).status_code == 204
    elif what == "sent_back":
        seen = reviewed(clerk, count)["version"]
        ok(send_to_recount(manager, count, seen, milk))
    else:
        ok(enter(clerk, count, milk, 9, replaces=[known]))
    timer.sleep(0.15)
    details = error(enter(clerk, count, milk, 5, entry_id=entry_id, at=at), 409, "entry_replaced")[
        "details"
    ]
    reason = "recount" if what == "sent_back" else what
    assert (details["reason"], details["at"][:10]) == (reason, "2026-12-18")
    # what was counted after it is used
    ok(enter(clerk, count, milk, 2, entry_id=entry_id, at=timer.time() - 0.05))
    live = ok(clerk.get(f"{URL}/{count['id']}/entries", params={"product_id": str(milk.id)}))
    assert sum(e["quantity"] for e in live["items"]) == (11 if what == "replaced" else 2)


def test_only_the_area_that_was_replaced_refuses_what_is_older(world, db, clock):
    _, clerk, store, _, milk, *_ = world
    count = start(clerk)
    known = ok(enter(clerk, count, milk, 4))["id"]
    at = moment()
    ok(enter(clerk, count, milk, 9, replaces=[known]))
    ok(enter(clerk, count, milk, 20, "stockroom", at=at))
    error(enter(clerk, count, milk, 5, at=at), 409, "entry_replaced")


def test_a_named_entry_that_never_arrived_says_when_it_was_replaced(world):
    _, clerk, _, _, milk, *_ = world
    count, late = start(clerk), uuid4()
    assert redo(clerk, count, milk, late).status_code == 204
    details = error(enter(clerk, count, milk, 5, entry_id=late), 409, "entry_replaced")["details"]
    assert (details["reason"], details["at"][:10]) == ("recount", "2026-12-18")


def test_an_entry_from_before_another_count_is_not_used(world, db, clock):
    """Another count has counted the product since, and is posted by now."""
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(clerk)
    at = moment()
    other = count_all(manager, milk, 9)
    details = error(enter(clerk, count, milk, 5, at=at), 409, "entry_replaced")["details"]
    assert (details["reason"], details["number"]) == ("other_count", other["number"])
    ok(enter(clerk, count, milk, 9))  # counted after that


def test_a_late_replacement_and_what_was_counted_after_it(world, db, clock):
    """5 are replaced by 7, and a colleague adds 2 more. The 7 arrive last. They do not know of
    the 2, and need not: those were counted later. What was counted before them, and is not
    named, still refuses them."""
    manager, clerk, store, _, milk, *_ = world
    count = start(clerk)
    known = ok(enter(clerk, count, milk, 5))["id"]
    at = moment()
    ok(enter(manager, count, milk, 2))
    ok(enter(clerk, count, milk, 7, replaces=[known], at=at))
    before = moment()
    ok(enter(manager, count, milk, 1, at=at + 0.05))
    error(enter(clerk, count, milk, 6, replaces=[known], at=before), 409, "entries_changed")
    reviewed(clerk, count)
    assert lines(manager, count)["MILK-1"][0] == 10


@pytest.mark.parametrize("replacement_first", [True, False])
def test_entries_a_phone_knows_the_order_of(world, db, replacement_first):
    """5 were replaced by 7, then 2 were added, all without an answer. How long each request
    travels blurs which came first; `after` tells."""
    manager, clerk, _, _, milk, *_ = world
    count = start(clerk)
    db.execute(  # begun a minute ago
        update(StockCount).values(
            start_position=text("uuidv7(interval '-1 minute')"),
            created_at=StockCount.created_at - timedelta(minutes=1),
        )
    )
    db.expire_all()
    known = ok(enter(clerk, count, milk, 5))["id"]
    replacing, now = uuid4(), timer.time()

    def replace():
        ok(enter(clerk, count, milk, 7, entry_id=replacing, replaces=[known], at=now - 1))

    def add():  # said to be older
        ok(enter(clerk, count, milk, 2, after=[replacing], at=now - 3))

    if replacement_first:
        replace()
        error(enter(clerk, count, milk, 2, at=now - 3), 409, "entry_replaced")  # without it
        add()
    else:
        add()
        replace()
    reviewed(clerk, count)
    assert lines(manager, count)["MILK-1"][0] == 9


def test_a_late_entry_takes_the_place_of_the_reviews_zero(world, db, clock):
    """Counted before the review set the product to zero, it says that it was found."""
    manager, clerk, store, _, milk, *_ = world
    move(db, clock, store, milk, 10)
    count = start(clerk, "all")
    at = moment()
    move(db, clock, store, milk, -1)
    reviewed(clerk, count)
    ok(act(manager, count, "set-to-zero"))
    ok(act(clerk, count, "reopen"))
    ok(enter(clerk, count, milk, 10, at=at))
    reviewed(clerk, count)
    assert lines(manager, count) == {"MILK-1": (10, 10, 0)}


@pytest.mark.slow
def test_a_late_entry_of_a_product_that_moves_a_lot(world, db, clock, capsys):
    """200,000 movements, half of them within the 12 hours that an entry may be late."""
    manager, _, store, _, milk, *_ = world
    move(db, clock, store, milk, 1)
    count = start(manager)
    db.execute(
        text(
            """
            INSERT INTO stock_movements
                (id, occurred_at, store_id, product_id, movement_type, quantity_delta)
            SELECT uuidv7(-back), CAST(:now AS timestamptz) - back, :store, :product, 'sold', -1
            FROM (
                SELECT CASE WHEN n % 2 = 0 THEN n * interval '43200 seconds' / 200000
                            ELSE n * interval '60 days' / 200000 END AS back
                FROM generate_series(1, 200000) n
            ) moves
            """
        ),
        {"now": clock.now(), "store": store.id, "product": milk.id},
    )
    db.execute(update(StockBalance).values(quantity=100_000))
    db.execute(text("ANALYZE stock_movements"))
    # the count began long ago, on the phone's clock and in the ledger
    db.execute(
        text(
            "UPDATE stock_counts SET start_position = uuidv7(interval '-1 day'), "
            "created_at = created_at - interval '1 day'"
        )
    )
    db.expire_all()
    ctx, seen = full_ctx(db, clock, store.id), []
    for age in (0, 60, 600, 6 * 3600, 12 * 3600):
        took = []
        for _ in range(7):
            began = timer.perf_counter()
            entry = counts.add_entry(
                ctx,
                UUID(count["id"]),
                uuid4(),
                product_id=milk.id,
                area="shelf",
                quantity=1,
                age_seconds=age,
            )
            took.append((timer.perf_counter() - began) * 1000)
        seen.append(entry.balance_at_entry)
        with capsys.disabled():
            print(f"\nan entry {age} s late: median {sorted(took)[3]:.1f} ms", end="")
    plan = "\n".join(
        db.scalars(
            text(f"EXPLAIN {counts._SINCE.text}"),
            {
                "store_id": store.id,
                "product_id": milk.id,
                "moment": clock.now() - timedelta(minutes=70),
                "place": uuid4(),
            },
        )
    )
    assert "store_id_product_id_occurred_at_idx" in plan and "Seq Scan on stock_mov" not in plan
    assert seen[0] == 100_000
    # 100,000 of the half in 12 hours, and what the other half has in them
    assert 200_000 <= seen[-1] <= 201_000 and seen == sorted(seen)


# ---- records mended after the count -------------------------------------------------------------


def adjust(client, product, quantity, kind="count_correction"):
    sent = {
        "product_id": str(product.id),
        "movement_type": kind,
        "quantity_delta": quantity,
        "reason": "By hand",
        "idempotency_key": str(uuid4()),
    }
    response = client.post("/api/stock/adjustments", json=sent)
    assert response.status_code == 201, response.text


def only_line(client, count):
    (line,) = review(client, count)["items"]
    return line


@pytest.mark.parametrize("moment", ["while counting", "while reviewing"])
def test_a_delivery_corrected_after_the_count_is_not_corrected_twice(world, db, moment):
    """10 came, were typed as 100, and 10 are counted. The manager mends the delivery."""
    manager, clerk, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100)
    count = start(clerk)
    ok(enter(clerk, count, milk, 10))
    if moment == "while reviewing":
        reviewed(clerk, count)
        line = only_line(manager, count)
        assert (line["expected"], line["records_changed"], line["difference"]) == (100, 0, -90)
    ok(correct(manager, receipt, row, quantity=10))
    seen = reviewed(clerk, count)
    line = only_line(manager, count)
    assert (line["expected"], line["records_changed"], line["difference"]) == (10, -90, 0)
    assert review(manager, count)["totals"]["different"] == 0
    before = last_move(db, milk).id
    posted = ok(post(manager, count, seen["version"]))
    assert posted["progress"] == {"done": 1, "total": 1, "failed": 0}
    assert stock(db, store, milk)[0] == 10
    assert last_move(db, milk).id == before  # nothing to correct, no movement
    result = db.scalars(select(StockCountResult)).one()
    kept = (result.counted, result.expected, result.records_changed, result.correction)
    assert (kept, result.movement_id) == ((10, 100, -90, 0), None)
    # what is mended after posting does not change what the count shows
    ok(correct(manager, receipt, row, quantity=12))
    assert only_line(manager, count) == line | {"result": "posted"}
    (entry,) = audits(db, "stock_count.post")
    assert (entry.after["up"], entry.after["down"]) == (0, 0)
    sound(db, store)


def test_goods_that_came_after_the_count_are_theirs_whatever_was_typed(world, db):
    """8 of 10 are there. 5 more come after the count, typed as 50 and corrected; 3 more on a
    line first said to be all damaged."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10)
    count = start(manager)
    ok(enter(manager, count, milk, 8))
    receipt, row = delivered(manager, acme, milk, 50)
    ok(correct(manager, receipt, row, quantity=5))
    receipt, row = delivered(manager, acme, milk, 0, damaged_quantity=3)
    ok(correct(manager, receipt, row, quantity=3))
    reviewed(manager, count)
    line = only_line(manager, count)
    assert (line["records_changed"], line["difference"]) == (0, -2)
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 16


@pytest.mark.parametrize("kind", ["count_correction", "opening_balance", "unknown_loss"])
def test_an_adjustment_by_hand_after_the_count(world, db, kind):
    """The system says 10 and 13 are there, or 7. Someone mends it by hand; a loss is goods
    that went after the count."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10)
    count = start(manager)
    there, change = (7, -3) if kind == "unknown_loss" else (13, 3)
    ok(enter(manager, count, milk, there))
    adjust(manager, milk, change, kind)
    reviewed(manager, count)
    line = only_line(manager, count)
    assert line["records_changed"] == (0 if kind == "unknown_loss" else 3)
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == (4 if kind == "unknown_loss" else 13)


@pytest.mark.parametrize("order", [("shelf", "stockroom"), ("stockroom", "shelf")])
@pytest.mark.parametrize(
    "mend", ["delivery", "delivery between", "void", "by hand", "hand between"]
)
def test_records_mended_after_both_areas(world, db, order, mend):
    """6 on the shelf and 12 in the stockroom; what is wrong in the records is mended while the
    count is reviewed, or, by hand, between the two entries."""
    manager, clerk, store, acme, milk, *_ = world
    there = {"shelf": 6, "stockroom": 12}
    receipt, row = delivered(manager, acme, milk, 108 if mend == "delivery" else 18)
    if mend == "void":
        gone = send_back(manager, acme, milk, 5)
    count = start(clerk)
    ok(enter(clerk, count, milk, there[order[0]], order[0]))
    if mend == "delivery between":
        receipt, row = delivered(manager, acme, milk, 50)  # 4 came
        there["stockroom"] += 4
    if mend == "hand between":
        adjust(manager, milk, 7)
        adjust(manager, milk, -7)
        adjust(manager, milk, 2)
    ok(enter(clerk, count, milk, there[order[1]], order[1]))
    reviewed(clerk, count)
    if mend == "delivery":
        ok(correct(manager, receipt, row, quantity=18))
    elif mend == "delivery between":
        ok(correct(manager, receipt, row, quantity=4))
    elif mend == "void":
        ok(manager.post(f"/api/supplier-returns/{gone}/void", json={"reason": "Never left"}))
    elif mend == "by hand":
        adjust(manager, milk, 5)
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == sum(there.values())
    sound(db, store)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("seed", range(100))
def test_the_stock_is_right_whenever_the_records_are_mended(world, db, clock, seed, late):
    """The simulated shops of test_count_rules, on the real documents: the database works the
    mends out as the rules do. `late`: the entries arrive after more has happened, and in any
    order."""
    manager, _, store, acme, milk, *_ = world
    rng, ctx = random.Random(seed), full_ctx(db, clock, store.id)
    there = {"shelf": rng.randint(200, 300), "stockroom": rng.randint(200, 300)}
    move(db, clock, store, milk, sum(there.values()) + rng.randint(-5, 5))
    wrong = []  # (by how much it is over, whether the stockroom was still to be counted, the mend)
    stockroom_counted = False

    def deliver():
        came, over = rng.randint(1, 9), rng.choice([0, 20, -1])
        receipt = receipts.start_receipt(ctx, uuid4(), UUID(acme["id"]), None)
        sent = {"product_id": milk.id, "version": 0, "damaged_quantity": 1}
        data = receipts.GoodsReceiptLineIn(quantity=came + over, **sent)
        _, line = receipts.put_line(ctx, receipt.id, uuid4(), data)
        receipts.post_receipt(ctx, receipt.id, lines_seen(ctx.session, receipt.id))
        there["stockroom"] += came

        def fix():
            data = {"quantity": came, "reason": "Mistyped", "idempotency_key": uuid4()}
            data["base_sequence"] = based_on(ctx.session, line.id)
            corrections.correct_line(
                ctx, receipt.id, line.id, corrections.ReceiptCorrectionIn(**data)
            )

        if over:
            wrong.append((over, not stockroom_counted, fix))

    def send():
        n, never_left = rng.randint(1, 9), rng.random() < 0.5
        line = {"product_id": milk.id, "quantity": n, "reason": "damaged"}
        data = {"supplier_id": acme["id"], "lines": [line], "idempotency_key": uuid4()}
        made, _ = supplier_returns.create_supplier_return(
            ctx, supplier_returns.SupplierReturnIn.model_validate(data)
        )
        if never_left:
            void = supplier_returns.void_supplier_return
            wrong.append((-n, not stockroom_counted, lambda: void(ctx, made.id, "Never left")))
        else:
            there["stockroom"] -= n

    def happen():
        kinds = ["sale", "delivery", "return", "fix", "fix", "by hand"]
        kind = rng.choice([*kinds, "till return"] if late else kinds)
        if kind == "sale":
            there["shelf"] -= 1
            move(db, clock, store, milk, -1, rng.choice([MovementType.SOLD, MovementType.DAMAGED]))
        elif kind == "till return":
            there["shelf"] += 1
            move(db, clock, store, milk, 1, MovementType.CUSTOMER_RETURN)
        elif kind == "delivery":
            deliver()
        elif kind == "return":
            send()
        elif kind == "by hand":
            service.adjust_stock(
                ctx,
                product_id=milk.id,
                movement_type=MovementType.COUNT_CORRECTION,
                quantity_delta=rng.choice([-3, 4]),
                reason="By hand",
                idempotency_key=uuid4(),
            )
        elif wrong:
            wrong.pop(rng.randrange(len(wrong)))[2]()

    waiting = []

    def arrive():
        area, quantity, at = waiting.pop(rng.randrange(len(waiting)))
        age = timer.time() - at if at else 0
        counts.add_entry(
            ctx,
            count.id,
            uuid4(),
            product_id=milk.id,
            area=area,
            quantity=quantity,
            age_seconds=age,
        )

    count = counts.create_count(ctx, uuid4(), "scanned")
    for area in rng.choice([["shelf", "stockroom"], ["stockroom", "shelf"]]):
        for _ in range(rng.randint(0, 4)):
            happen()
        part = rng.randint(0, there[area]) if late and rng.random() < 0.5 else 0
        for quantity in (part, there[area] - part) if part else (there[area],):
            waiting.append((area, quantity, moment(0.004) if late else None))
            if not late:
                arrive()
        stockroom_counted = stockroom_counted or area == "stockroom"
        while waiting and rng.random() < 0.3:
            arrive()
    for _ in range(rng.randint(0, 3)):
        happen()
    while waiting:
        arrive()
    version = counts.to_review(ctx, count.id).version
    for _ in range(rng.randint(0, 3)):
        happen()
    ((line,), _), before = counts.review_lines(ctx, count.id, cursor=None), stock(db, store, milk)
    counts.post_count(ctx, count.id, version)
    # what came after the stockroom was counted is wrong until it is mended
    still = sum(over for over, counted, _ in wrong if not counted)
    assert stock(db, store, milk)[0] == sum(there.values()) + still
    assert stock(db, store, milk)[0] == before[0] + line.difference
    for _, counted, fix in wrong:
        if not counted:
            fix()
    assert stock(db, store, milk)[0] == sum(there.values())


# ---- documents corrected after a count was posted ----------------------------------------------


def count_all(client, product, quantity, area="shelf"):
    """A posted count of one product, in one area."""
    count = start(client)
    ok(enter(client, count, product, quantity, area))
    reviewed(client, count)
    return ok(post(client, count))


def by_counts(db, product):
    return db.scalar(
        select(func.sum(StockMovement.quantity_delta)).where(
            StockMovement.product_id == product.id,
            StockMovement.movement_type == "count_correction",
        )
    )


def last_correction(answer):
    return answer["receipt"]["lines"][0]["corrections"][-1]


JAN, FEB, MAR = "2027-01-10", "2027-02-10", "2027-03-10"


def test_a_delivery_corrected_after_the_count_was_posted(world, db):
    """10 came, typed as 100; 10 counted and posted; the next day the delivery is corrected."""
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100, expiry_date=JAN)
    count = count_all(manager, milk, 10)
    assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 10)])
    sent = {"quantity": 10, "idempotency_key": str(uuid4())}
    answer = ok(correct(manager, receipt, row, **sent))
    assert last_correction(answer)["counted_since"] == {"number": count["number"]}
    again = ok(correct(manager, receipt, row, **sent))
    assert again.pop("replayed_at") and answer.pop("replayed_at") is None and again == answer
    assert stock(db, store, milk) == (10, 50 * MICRO)
    assert held(db, milk) == [(JAN, 10)]
    assert by_counts(db, milk) == 0  # nothing was lost
    offset, corrected = db.scalars(
        select(StockMovement).where(StockMovement.product_id == milk.id).order_by(StockMovement.id)
    ).all()[-2:]
    assert (offset.movement_type, offset.quantity_delta) == ("count_correction", 90)
    assert (offset.reference_type, str(offset.reference_id)) == ("stock_count", count["id"])
    listed = ok(manager.get(f"/api/stock/{milk.id}/movements"))["items"]
    assert [(m["movement_type"], m["offsets_count"]) for m in listed] == [
        ("receipt_correction", False),
        ("count_correction", True),
        ("count_correction", False),
        ("received", False),
    ]
    assert (corrected.movement_type, corrected.quantity_delta) == ("receipt_correction", -90)
    assert audits(db, "goods_in.correct")[-1].after["counted_since"] == count["number"]
    assert only_line(manager, count)["difference"] == -90  # the count shows what it did then
    sound(db, store)


def test_a_delivery_corrected_upwards_after_the_count(world, db):
    """10 came, typed as 1."""
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 1, expiry_date=JAN)
    count_all(manager, milk, 10)
    assert held(db, milk) == [(JAN, 1)]
    ok(correct(manager, receipt, row, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 10)])
    assert by_counts(db, milk) == 0
    sound(db, store)


def test_a_delivery_corrected_twice_and_two_counts_since(world, db):
    """100 typed, 10 came, 8 counted: 2 are lost. A second count agrees."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 5, expiry_date=JAN)
    receipt, row = delivered(manager, acme, milk, 100, expiry_date=FEB)
    count_all(manager, milk, 13)
    second = count_all(manager, milk, 13)
    for quantity, lost in ((40, -32), (10, -2)):
        answer = ok(correct(manager, receipt, row, quantity=quantity))
        assert last_correction(answer)["counted_since"] == {"number": second["number"]}
        assert stock(db, store, milk)[0] == 13
        assert by_counts(db, milk) == lost
        sound(db, store)
    assert held(db, milk) == [(JAN, 3), (FEB, 10)]  # what was lost is the first to expire


def test_a_sale_between_the_count_and_the_correction(world, db, clock):
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100, expiry_date=JAN)
    count_all(manager, milk, 10)
    move(db, clock, store, milk, -4)
    ok(correct(manager, receipt, row, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (6, [(JAN, 6)])
    move(db, clock, store, milk, -8)  # more than there are
    ok(correct(manager, receipt, row, quantity=9))
    assert stock(db, store, milk)[0] == -2
    sound(db, store)


@pytest.mark.parametrize("together", [True, False])
def test_a_date_deleted_after_the_count(world, db, together):
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100, expiry_date=JAN)
    count_all(manager, milk, 10)
    if together:
        ok(correct(manager, receipt, row, quantity=10, expiry_date=None))
    else:
        answer = ok(correct(manager, receipt, row, expiry_date=None))
        assert last_correction(answer)["counted_since"] is None  # no stock to keep
        ok(correct(manager, receipt, row, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 0)])
    sound(db, store)


def test_a_date_changed_after_the_count(world, db):
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100, expiry_date=JAN)
    count_all(manager, milk, 10)
    ok(correct(manager, receipt, row, expiry_date=FEB))
    ok(correct(manager, receipt, row, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 0), (FEB, 10)])
    sound(db, store)


def test_a_return_voided_after_the_count(world, db):
    """5 of 10 were sent back on paper only; the count finds all 10."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10, expiry_date=JAN)
    gone = send_back(manager, acme, milk, 5)
    count = count_all(manager, milk, 10)
    answer = ok(manager.post(f"/api/supplier-returns/{gone}/void", json={"reason": "Never left"}))
    assert answer["lines"][0]["counted_since"] == {"number": count["number"]}
    assert answer.pop("replayed_at") is None
    assert ok(manager.get(f"/api/supplier-returns/{gone}")) == answer
    assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 10)])
    assert by_counts(db, milk) == 0
    (entry,) = audits(db, "supplier_return.void")
    assert entry.after["counted_since"] == [{"product_id": str(milk.id), "number": count["number"]}]
    sound(db, store)


def test_two_counts_and_two_corrected_deliveries_keep_their_batches(world, db):
    """MAR: 10 typed as 100, and a count. FEB: 10 typed as 100, JAN: 5, and another count, which
    finds 3 missing. Whichever is corrected first, each batch ends with what is there."""
    manager, _, store, acme, milk, _, eggs = world
    for product, first_mended in ((milk, 0), (eggs, 1)):
        documents = [delivered(manager, acme, product, 100, expiry_date=MAR)]
        count_all(manager, product, 10)
        documents.append(delivered(manager, acme, product, 100, expiry_date=FEB))
        delivered(manager, acme, product, 5, expiry_date=JAN)
        count_all(manager, product, 22)
        for which in (first_mended, 1 - first_mended):
            ok(correct(manager, *documents[which], quantity=10))
        assert stock(db, store, product)[0] == 22
        assert held(db, product) == [(JAN, 2), (FEB, 10), (MAR, 10)]
        assert by_counts(db, product) == -3
    sound(db, store)


def test_a_delivery_corrected_too_far_and_back(world, db):
    """1 typed, 10 there; corrected to 15, then to 10: the batch has them all."""
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 1, expiry_date=JAN)
    count_all(manager, milk, 10)
    for quantity in (15, 10):
        ok(correct(manager, receipt, row, quantity=quantity))
        assert (stock(db, store, milk)[0], held(db, milk)) == (10, [(JAN, 10)])
    sound(db, store)


def test_an_undated_delivery_gives_the_dated_batch_its_goods_back(world, db):
    """100 typed without a date, 10 came; 10 more with one. The count finds 2 missing."""
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 100)
    delivered(manager, acme, milk, 10, expiry_date=JAN)
    count_all(manager, milk, 18)
    assert held(db, milk) == [(JAN, 0)]  # batches are drawn first
    ok(correct(manager, receipt, row, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (18, [(JAN, 8)])
    sound(db, store)


def test_each_count_gives_back_what_it_drew_itself(world, db):
    """Two deliveries without a date, each typed as 100 where 10 came, and a count after each.
    The first count found 2 missing of the dated goods, the second none. What the second one
    gives back does not make up for the 2."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 10, expiry_date=JAN)
    before = delivered(manager, acme, milk, 100)
    count_all(manager, milk, 18)
    after = delivered(manager, acme, milk, 100)
    count_all(manager, milk, 28)
    for document in (after, before):
        ok(correct(manager, *document, quantity=10))
    assert (stock(db, store, milk)[0], held(db, milk)) == (28, [(JAN, 8)])
    sound(db, store)


def test_what_a_count_takes_back_has_the_cost_it_was_lost_at(world, db):
    """90 are lost at 1.00 on paper; the average is 2.00 when the delivery is corrected."""
    manager, _, store, acme, milk, *_ = world
    cost = {"pack_size": 1}
    receipt, row = delivered(manager, acme, milk, 100, pack_cost_minor=100, **cost)
    count_all(manager, milk, 10)
    delivered(manager, acme, milk, 10, pack_cost_minor=300, **cost)
    assert stock(db, store, milk)[1] == 200 * MICRO
    ok(correct(manager, receipt, row, quantity=10))
    counted = db.execute(
        select(StockMovement.quantity_delta, StockMovement.unit_cost_micro)
        .where(
            StockMovement.product_id == milk.id,
            StockMovement.movement_type == "count_correction",
        )
        .order_by(StockMovement.id)
    ).all()
    assert [tuple(r) for r in counted] == [(-90, 100 * MICRO), (90, 100 * MICRO)]


@pytest.mark.parametrize("void_first", [True, False])
def test_a_return_on_paper_and_a_mistyped_delivery(world, db, void_first):
    """10 came, typed as 100, and 3 were sent back on paper only; 10 are counted."""
    manager, _, store, acme, milk, *_ = world
    document = delivered(manager, acme, milk, 100, expiry_date=JAN)
    gone = send_back(manager, acme, milk, 3)
    count_all(manager, milk, 10)

    def void():
        ok(manager.post(f"/api/supplier-returns/{gone}/void", json={"reason": "Never left"}))

    def mend():
        ok(correct(manager, *document, quantity=10))

    for step in (void, mend) if void_first else (mend, void):
        step()
        assert stock(db, store, milk)[0] == 10
        sound(db, store)
    assert held(db, milk) == [(JAN, 10)]


@pytest.mark.parametrize("void_first", [True, False])
def test_a_named_return_on_paper_and_a_small_correction(world, db, void_first):
    """5 with an early date; 12 came later, typed as 13, 3 of which were sent back on paper only.
    15 are counted: 2 are missing, taken to be of the early ones."""
    manager, _, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 5, expiry_date=JAN)
    receipt, row = delivered(manager, acme, milk, 13, expiry_date=FEB)
    gone = send_back(manager, acme, milk, 3, batch_id=row["batch_id"])
    count_all(manager, milk, 15)

    def void():
        ok(manager.post(f"/api/supplier-returns/{gone}/void", json={"reason": "Never left"}))

    def mend():
        ok(correct(manager, receipt, row, quantity=12))

    for step in (void, mend) if void_first else (mend, void):
        step()
        assert stock(db, store, milk)[0] == 15
        sound(db, store)
    assert held(db, milk) == [(JAN, 3), (FEB, 12)]


def test_what_left_a_batch_before_its_date_was_changed(world, db):
    """12 came, typed as 13 with a wrong date, and 6 of them were sent back; then the date is
    changed. 5 more have an early date. The count finds 8: 3 of the early ones are missing. Of the
    12 only 6 are left, so the rest of what the count drew goes back to the others."""
    manager, _, store, acme, milk, *_ = world
    receipt, row = delivered(manager, acme, milk, 13, expiry_date=FEB)
    send_back(manager, acme, milk, 6, batch_id=row["batch_id"])
    delivered(manager, acme, milk, 5, expiry_date=JAN)
    ok(correct(manager, receipt, row, expiry_date=MAR))
    count_all(manager, milk, 8)
    ok(correct(manager, receipt, row, quantity=12))
    assert stock(db, store, milk)[0] == 8
    assert held(db, milk) == [(JAN, 2), (FEB, 0), (MAR, 6)]
    sound(db, store)


def test_what_a_count_did_not_see_is_corrected_as_before(world, db):
    """A delivery that came after the entry, one between stockroom and shelf, and a product
    whose count was cancelled."""
    manager, _, store, acme, milk, *_ = world
    count = start(manager)
    ok(enter(manager, count, milk, 0, "stockroom"))
    between = delivered(manager, acme, milk, 100)
    ok(enter(manager, count, milk, 0))
    after = delivered(manager, acme, milk, 100)
    reviewed(manager, count)
    ok(post(manager, count))
    cancelled = start(manager)
    ok(enter(manager, cancelled, milk, 1))
    ok(act(manager, cancelled, "cancel"))
    for receipt, row in (between, after):
        answer = ok(correct(manager, receipt, row, quantity=10))
        assert last_correction(answer)["counted_since"] is None
    assert stock(db, store, milk)[0] == 20


def test_the_average_after_a_count_is_as_if_typed_right(world, db):
    """10 at 1.00 typed as 100, 10 counted, then 10 at 3.00: the average is 2.00, although the
    history without the count would have been far below zero in between."""
    manager, _, store, acme, milk, *_ = world
    cost = {"pack_size": 1}
    receipt, row = delivered(manager, acme, milk, 100, pack_cost_minor=100, **cost)
    count_all(manager, milk, 10)
    later, its_row = delivered(manager, acme, milk, 10, pack_cost_minor=300, **cost)
    count_all(manager, milk, 20)
    ok(correct(manager, receipt, row, quantity=10))
    assert stock(db, store, milk) == (20, 200 * MICRO)
    ok(correct(manager, later, its_row, pack_cost_minor=500))  # over what it found
    assert stock(db, store, milk) == (20, 300 * MICRO)
    ok(correct(manager, receipt, row, pack_cost_minor=200))
    assert stock(db, store, milk) == (20, 350 * MICRO)


@pytest.mark.parametrize("order", [("shelf", "stockroom"), ("stockroom", "shelf"), ("shelf",)])
def test_a_document_of_a_posted_count_corrected_during_the_next(world, db, order):
    """The stock did not move, so the next count, which is under way, must not see a change."""
    manager, _, store, acme, milk, *_ = world
    there = {"shelf": 10, "stockroom": 0}
    receipt, row = delivered(manager, acme, milk, 100)
    count_all(manager, milk, 10)
    count = start(manager)
    ok(enter(manager, count, milk, there[order[0]], order[0]))
    ok(correct(manager, receipt, row, quantity=60))
    if len(order) == 2:
        ok(enter(manager, count, milk, there[order[1]], order[1]))
    ok(correct(manager, receipt, row, quantity=10))
    reviewed(manager, count)
    line = only_line(manager, count)
    assert (line["records_changed"], line["difference"]) == (0, 0)
    ok(post(manager, count))
    assert stock(db, store, milk)[0] == 10


# In shop 1592 it matters what had left a batch before its date was changed.
# `late`: the entries arrive after more has happened, and in any order.
@pytest.mark.parametrize(
    ("seed", "late"), [(n, False) for n in (*range(150), 1592)] + [(n, True) for n in range(90)]
)
def test_the_stock_is_what_is_there_whenever_a_document_is_corrected(world, db, clock, seed, late):
    """Up to three counts, and documents corrected at any moment, also long after them. After
    each step the stock is what is there, but for what is still wrong on documents that no
    posted count has seen. A second product lives through the same with every delivery typed
    right, its date too, and without returns that were on paper only: in the end, unless something
    was corrected by hand, both have the same goods left of each date, and, if nothing was voided,
    which is history of its own, the same average cost."""
    manager, _, store, acme, milk, _, eggs = world
    put_product(manager, acme, eggs, pack_size=12, pack_cost_minor=600)
    rng, ctx = random.Random(seed), full_ctx(db, clock, store.id)
    plain = seed % 3 > 0
    batches_too = seed % 3 == 2
    there = {"shelf": 40, "stockroom": 60}
    # [over, step, how to mend it, whether its date is wrong] of the documents that are wrong
    wrong, step, seen, by_hand = [], 0, 0, 0
    # Whether goods went while a document was wrong: they took what the batches held then, which
    # may be other goods than had it been right, and nobody can tell afterwards.
    astray = False
    on_paper: list[list] = []  # those returns, also once voided
    batches: list[tuple[UUID | None, UUID | None]] = []  # of each delivery, for both products
    for product in (milk, eggs):
        move(db, clock, store, product, 100, unit_cost_micro=40 * MICRO)

    def receive(product, quantity, cost, expiry):
        receipt = receipts.start_receipt(ctx, uuid4(), UUID(acme["id"]), None)
        data = receipts.GoodsReceiptLineIn(
            product_id=product.id,
            version=0,
            quantity=quantity,
            damaged_quantity=1,
            pack_size=1,
            pack_cost_minor=cost,
            expiry_date=expiry,
        )
        _, line = receipts.put_line(ctx, receipt.id, uuid4(), data)
        receipts.post_receipt(ctx, receipt.id, lines_seen(ctx.session, receipt.id))
        return receipt.id, line.id, line.batch_id

    def deliver():
        came, over = rng.randint(1, 30), rng.choice([0, 90, 90, -1])
        cost, expiry = rng.randint(10, 90), rng.choice([None, JAN, FEB])
        there["stockroom"] += came
        typed = expiry
        if batches_too and expiry is not None and rng.random() < 0.5:
            typed = rng.choice([d for d in (JAN, FEB, MAR) if d != expiry])
        *_, twin = receive(eggs, came, cost, expiry)
        receipt_id, line_id, batch = receive(milk, came + over, cost, typed)
        batches.append((batch, twin))

        def fix():
            """Its quantity, in one step or two, and its date: both at once, or in any order."""
            first = document[0] == over
            data = {"reason": "Mistyped", "idempotency_key": uuid4()}
            parts = [n for n, off in (("quantity", document[0]), ("date", document[3])) if off]
            chosen = rng.choice([[part] for part in parts] + [parts])
            if "quantity" in chosen:
                left = came + (over // 3 if first and over > 0 and rng.random() < 0.5 else 0)
                data["quantity"], document[0] = left, left - came
            if "date" in chosen:
                data["expiry_date"], document[3] = expiry, False
            data["base_sequence"] = based_on(ctx.session, line_id)
            corrections.correct_line(
                ctx, receipt_id, line_id, corrections.ReceiptCorrectionIn(**data)
            )

        document = [over, step, fix, typed != expiry]
        if over or typed != expiry:
            wrong.append(document)

    def give_back(products):
        """3 pieces, from a batch that is named if it can be; the twin's is the same delivery."""
        named = [
            pair
            for pair in batches
            if all(b and db.get(StockBatch, b).quantity_remaining >= 3 for b in pair)
        ]
        chosen = rng.choice([None, *named]) or (None, None)
        lines = [
            {
                "product_id": product.id,
                "quantity": 3,
                "reason": "damaged",
                "batch_id": chosen[0 if product is milk else 1],
            }
            for product in products
        ]
        data = {
            "supplier_id": acme["id"],
            "lines": lines,
            "allow_negative": True,
            "idempotency_key": uuid4(),
        }
        made = supplier_returns.SupplierReturnIn.model_validate(data)
        return supplier_returns.create_supplier_return(ctx, made)[0].id, chosen[0]

    def goods_go():
        nonlocal astray
        astray = astray or bool(wrong)

    def happen():
        nonlocal step, by_hand
        step += 1
        kinds = ["sale", "delivery", "fix", "fix"]
        kind = rng.choice(kinds if plain else [*kinds, "return", "by hand"])
        if batches_too and kind in ("sale", "delivery") and rng.random() < 0.4:
            kind = rng.choice(["return", "really sent back"])
        if kind == "sale":
            goods_go()
            n = rng.randint(1, 25)
            there["shelf"] -= n
            for product in (milk, eggs):
                move(db, clock, store, product, -n)
        elif kind == "delivery":
            deliver()
        elif kind == "return":
            return_id, _ = give_back([milk])

            def void():
                supplier_returns.void_supplier_return(ctx, return_id, "Never left")
                paper[0] = 0

            paper = [-3, step, void, False]
            on_paper.append(paper)
            wrong.append(on_paper[-1])
        elif kind == "really sent back":
            there["stockroom"] -= 3
            if give_back([milk, eggs])[1] is None:
                goods_go()
        elif kind == "by hand":
            by_hand += 4
            service.adjust_stock(
                ctx,
                product_id=milk.id,
                movement_type=MovementType.COUNT_CORRECTION,
                quantity_delta=4,
                reason="By hand",
                idempotency_key=uuid4(),
            )
        elif wrong:
            mend(rng.choice(wrong))

    def held_by_date(product):
        total: dict[str, int] = {}
        for expiry, quantity in held(db, product):
            total[expiry] = total.get(expiry, 0) + quantity
        return {expiry: quantity for expiry, quantity in total.items() if quantity}

    def mend(document):
        document[2]()
        if document[0] == 0 and not document[3]:
            wrong.remove(document)

    def check():
        still = sum(over for over, at, *_ in wrong if at > seen)
        assert stock(db, store, milk)[0] == sum(there.values()) + still + by_hand
        assert stock(db, store, eggs)[0] == sum(there.values())
        assert verify_ledger(db.connection(), store.id) == []

    waiting: list[tuple[dict, float]] = []
    for _ in range(rng.randint(1, 3)):
        for _ in range(rng.randint(0, 4)):
            happen()
            check()
        count = counts.create_count(ctx, uuid4(), "scanned")
        areas = rng.choice([["shelf", "stockroom"], ["stockroom", "shelf"]])
        there["stockroom"] += min(there["shelf"], 0)  # the shelf was filled in time
        there["shelf"] = max(there["shelf"], 0)
        if min(there.values()) < 0:
            counts.cancel(ctx, count.id)
            break
        for area in areas:
            step += 1
            for product in (milk, eggs):
                counted = {"product_id": product.id, "area": area, "quantity": there[area]}
                if late and product is milk:
                    waiting.append((counted, moment(0.004)))
                else:
                    counts.add_entry(ctx, count.id, uuid4(), **counted)
            if area == "stockroom":
                now_seen = step
            if area != areas[-1] and rng.random() < 0.7:
                deliver_or_mend = rng.choice([deliver, lambda: wrong and mend(rng.choice(wrong))])
                step += 1
                deliver_or_mend()
        for _ in range(rng.randint(0, 3) if late else 0):
            happen()
        rng.shuffle(waiting)
        while waiting:
            counted, at = waiting.pop()
            age = timer.time() - at
            counts.add_entry(ctx, count.id, uuid4(), age_seconds=age, **counted)
        version = counts.to_review(ctx, count.id).version
        for _ in range(rng.randint(0, 2)):
            happen()
        counts.post_count(ctx, count.id, version)
        seen, by_hand = now_seen, 0
        check()
    for _ in range(rng.randint(0, 4)):
        happen()
        check()
    while wrong:
        mend(wrong[0])
        check()
    if plain:
        assert stock(db, store, milk)[0] == stock(db, store, eggs)[0]
        if not on_paper:
            assert stock(db, store, milk)[1] == stock(db, store, eggs)[1]
        if not astray:
            assert held_by_date(milk) == held_by_date(eggs)


# ---- the review ---------------------------------------------------------------------------------


def test_the_review_shows_the_largest_value_first(world, db, clock):
    manager, clerk, store, _, milk, rice, eggs = world
    more = [make_product(db, clock, store, sku=f"X-{n}") for n in range(4)]
    for product, cost in ((milk, 3), (eggs, 100), (more[0], 7)):
        move(db, clock, store, product, 50, unit_cost_micro=cost * MICRO)
    move(db, clock, store, rice, 50)  # no cost known, like the other X
    count = start(clerk)
    found = [(milk, 10), (eggs, 47), (more[0], 50), (rice, 45), (more[1], 9), (more[2], 0)]
    for product, quantity in found:
        ok(enter(clerk, count, product, quantity))
    page, seen, cursor = None, [], None
    while page is None or cursor:
        page = review(manager, count, limit=2, **({"cursor": cursor} if cursor else {}))
        assert (page["totals"] is None) == (cursor is not None)
        seen += [(r["sku"], r["difference"], r["value_minor"]) for r in page["items"]]
        cursor = page["next_cursor"]
    assert seen[:4] == [
        ("EGGS-1", -3, -300),
        ("MILK-1", -40, -120),
        ("X-1", 9, None),
        ("RICE-1", -5, None),
    ]
    assert {s[:2] for s in seen[4:]} == {("X-0", 0), ("X-2", 0)}
    assert review(manager, count)["totals"] == {
        "products": 6,
        "different": 4,
        "without_cost": 2,
        "surplus_minor": 0,
        "missing_minor": -420,
    }
    for bad in ("x", "WzBd", "WzAsICIxIiwgMV0", "WzUsICIxIiwgIngiXQ"):
        sent = manager.get(f"{URL}/{count['id']}/review", params={"cursor": bad})
        error(sent, 422, "invalid_cursor")


def test_the_review_works_out_what_the_rules_say(world, db):
    """The database's arithmetic is that of count_rules, for any entries."""
    manager, clerk, _, _, milk, *_ = world
    rng = random.Random(7)
    count = start(clerk)
    for _ in range(60):
        db.execute(text("delete from stock_count_claims"))
        db.execute(update(StockCountEntry).values(replaced_at=func.now()))
        for _ in range(rng.randint(1, 5)):
            entry = ok(
                enter(clerk, count, milk, rng.randint(0, 9), rng.choice(["shelf", "stockroom"]))
            )
            # sm_app may not change these, so as the migration's owner would
            fake = {
                "balance_at_entry": rng.randint(-9, 9),
                "received_at_entry": rng.randint(-9, 9),
                "corrected_at_entry": rng.randint(-9, 9) if entry["area"] == "shelf" else 0,
            }
            row = db.get(StockCountEntry, UUID(entry["id"]))
            db.expunge(row)
            db.execute(
                text(
                    "insert into stock_count_entries select gen_random_uuid(), count_id, "
                    "product_id, area, quantity, not_found, :balance_at_entry, "
                    ":received_at_entry, :corrected_at_entry, ledger_position, counted_by, "
                    "counted_at from stock_count_entries where id = :id"
                ),
                fake | {"id": row.id},
            )
            db.execute(
                update(StockCountEntry)
                .where(StockCountEntry.id == row.id)
                .values(replaced_at=func.now())
            )
        db.expire_all()
        live = [
            CountEntry(
                e.area, e.quantity, e.balance_at_entry, e.received_at_entry, e.corrected_at_entry
            )
            for e in db.scalars(
                select(StockCountEntry)
                .where(StockCountEntry.replaced_at.is_(None))
                .order_by(StockCountEntry.ledger_position)
            )
        ]
        assert lines(manager, count)["MILK-1"][1:] == (expected(live), correction(live))


def test_preferred_costs_are_what_an_offer_costs(world, db):
    *_, milk, _, _ = world
    offer = db.scalars(select(SupplierProduct).where(SupplierProduct.product_id == milk.id)).one()
    for size, cost in ((12, 600), (7, 100), (3, 1), (2_000_00, 1), (64, 1), (1_000_000, 10**12)):
        offer.pack_size, offer.pack_cost_minor = size, cost
        db.flush()
        found = suppliers.preferred_costs(db, [milk.id])
        assert found == {milk.id: suppliers.offer_cost_micro(offer)}
        assert found[milk.id] == suppliers.last_cost(db, milk.id, None)
    offer.pack_cost_minor = None
    db.flush()
    assert suppliers.preferred_costs(db, [milk.id]) == {}


# ---- who sees what ------------------------------------------------------------------------------


def test_clerk_cannot_see_expected_or_post(world, db, clock):
    """7,654,321 are in stock: no answer to the clerk holds that, or anything made from it."""
    manager, clerk, store, _, milk, rice, eggs = world
    for product in (milk, rice, eggs):
        move(db, clock, store, product, 7_654_321, unit_cost_micro=3 * MICRO)
    answers = []

    def keep(response):
        answers.append(response)
        return response

    keep(clerk.put(f"{URL}/{uuid4()}", json={"scope": "all"}))
    count = answers[0].json()
    path, entry_id = f"{URL}/{count['id']}", uuid4()
    for _ in range(2):  # the replay too
        keep(enter(clerk, count, milk, 5, entry_id=entry_id))
    keep(enter(clerk, count, milk, 6, entry_id=entry_id))
    keep(enter(clerk, count, milk, 10**13))
    keep(redo(clerk, count, milk))
    other = start(clerk)
    keep(enter(clerk, other, milk, 1))
    keep(enter(clerk, count, rice, 5))
    keep(act(clerk, count, "to-review"))
    ok(act(manager, count, "set-to-zero"))
    refused = [
        clerk.get(f"{path}/review"),
        clerk.get(f"{path}/uncounted"),
        act(clerk, count, "set-to-zero"),
        post(clerk, count),
    ]
    for response in refused:
        error(keep(response), 403, "forbidden")
    ok(post(manager, count))
    keep(enter(clerk, count, milk, 5, entry_id=entry_id))
    keep(enter(clerk, count, milk, 5))
    for listing in (URL, path, f"{path}/entries", f"{path}/products"):
        assert keep(clerk.get(listing)).status_code == 200
    for response in answers:
        assert "765" not in without_ids(response.text), response.text
        for word in ("expected", "difference", "value", "balance", "cost"):
            assert f'"{word}' not in response.text
    assert ok(clerk.get(path))["progress"] is None
    entries = ok(clerk.get(f"{path}/entries"))["items"]
    # not the zero of the eggs: it says that there is stock of them
    assert sorted(e["sku"] for e in entries) == ["MILK-1", "RICE-1"]
    assert {e["not_found"] for e in entries} == {None}


def stock_seen(client, **params):
    items = ok(client.get("/api/stock", params=params))["items"]
    return {r["sku"]: (r["quantity"], r["value_minor"], r["being_counted"]) for r in items}


def test_the_stock_of_what_is_being_counted_is_hidden(world, db, clock, client_as):
    manager, clerk, store, _, milk, rice, eggs = world
    food = catalogue.create_category(
        system_ctx(db, clock, store.id), parent_id=None, name={"en": "Food"}
    )
    fresh = catalogue.create_category(
        system_ctx(db, clock, store.id), parent_id=food.id, name={"en": "Fresh"}
    )
    rice.category_id = fresh.id
    db.flush()
    for product, quantity in ((milk, 7), (rice, 8), (eggs, -9)):
        move(db, clock, store, product, quantity)
    shown = {"MILK-1": 7, "RICE-1": 8, "EGGS-1": -9}

    def hidden():
        seen = stock_seen(clerk)
        assert {k: q for k, (q, _, counted) in seen.items() if not counted}.items() <= shown.items()
        assert {q for q, _, counted in seen.values() if counted} <= {None}
        return {sku for sku, (_, _, counted) in seen.items() if counted}

    def movements(client, product):
        page = ok(client.get(f"/api/stock/{product.id}/movements"))
        return page["being_counted"], [m["quantity_delta"] for m in page["items"]]

    assert hidden() == set()
    everything = start(clerk, "all")
    assert hidden() == set(shown)
    assert stock_seen(clerk, negative_only=True) == {}  # to be on it would tell
    assert stock_seen(manager)["MILK-1"] == (7, None, False)
    assert stock_seen(clerk, product_id=str(milk.id)) == {"MILK-1": (None, None, True)}
    assert movements(clerk, milk) == (True, [None])
    assert movements(manager, milk) == (False, [7])
    ok(act(clerk, everything, "cancel"))
    assert hidden() == set()
    assert set(stock_seen(clerk, negative_only=True)) == {"EGGS-1"}
    category = start(clerk, "category", category_id=str(food.id))
    assert hidden() == {"RICE-1"}
    start(clerk, "negative")
    assert hidden() == {"RICE-1", "EGGS-1"}
    scanned = start(clerk)
    assert hidden() == {"RICE-1", "EGGS-1"}
    ok(enter(clerk, scanned, milk, 7))
    assert hidden() == set(shown)
    ok(act(clerk, category, "cancel"))
    reviewed(clerk, scanned)
    assert hidden() == {"MILK-1", "EGGS-1"}  # until it is posted
    ok(post(manager, scanned))
    assert hidden() == {"EGGS-1"}
    # a value is as good as a quantity
    seer = buyer_with(db, clock, store, client_as, Permission.STOCK_VIEW, Permission.COSTS_VIEW)
    start(manager, "all")
    assert set(stock_seen(seer).values()) == {(None, None, True)}


def test_hiding_stock_costs_one_query_a_page(world, db, clock):
    manager, clerk, *_ = world
    start(clerk, "all")

    def queries(client):
        seen = []

        def count(_conn, _cursor, statement, *_):
            seen.append(statement)

        event.listen(db.get_bind(), "before_cursor_execute", count)
        try:
            ok(client.get("/api/stock"))
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", count)
        return len(seen)

    assert queries(clerk) == queries(manager) + 1


def test_costs_need_their_permission(world, db, clock, client_as):
    _, clerk, store, _, milk, rice, eggs = world
    for product, quantity, cost in ((milk, 10, 1), (eggs, 5, 900)):
        move(db, clock, store, product, quantity, unit_cost_micro=cost * MICRO)
    move(db, clock, store, rice, 1, unit_cost_micro=MICRO)
    count = start(clerk, "all")
    ok(enter(clerk, count, milk, 0))
    ok(enter(clerk, count, eggs, 0))
    poster = buyer_with(db, clock, store, client_as, Permission.STOCK_COUNTS_POST)
    page = review(poster, count)
    # by quantity: the order would tell that eggs are worth more
    assert [r["sku"] for r in page["items"]] == ["MILK-1", "EGGS-1"]
    assert {(r["unit_cost_micro"], r["value_minor"]) for r in page["items"]} == {(None, None)}
    assert page["totals"] == {
        "products": 2,
        "different": 2,
        "without_cost": None,
        "surplus_minor": None,
        "missing_minor": None,
    }
    (left,) = uncounted(poster, count)["items"]
    assert (left["quantity"], left["unit_cost_micro"], left["value_minor"]) == (1, None, None)
    error(enter(poster, count, milk, 1), 403, "forbidden")
    cashier = client_as("cashier")
    error(cashier.get(URL), 403, "forbidden")


# ---- posting many -------------------------------------------------------------------------------


@pytest.fixture
def chunk_of_2(monkeypatch):
    monkeypatch.setattr(counts, "CHUNK", 2)
    monkeypatch.setattr(counts, "INLINE", 2)


def many(app_engine, clock, world, quantities, scope="scanned"):  # noqa: F811
    """A committed count in review with one entry for each product; what the ctx was."""
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, world["store"])
        count = counts.create_count(ctx, uuid4(), scope)
        for product_id, quantity in quantities.items():
            counts.add_entry(
                ctx, count.id, uuid4(), product_id=product_id, area="shelf", quantity=quantity
            )
        version = counts.to_review(ctx, count.id).version
        s.commit()
        return count.id, version


@pytest.fixture
def five(committed, owner_engine, clock):  # noqa: F811
    """Five committed products, the two of `committed` among them."""
    skus = [f"SCMANY-{n}" for n in range(3)]
    try:
        with Session(owner_engine) as s:
            store = s.get(Store, committed["store"])
            more = [make_product(s, clock, store, sku=sku).id for sku in skus]
            s.commit()
        yield committed | {"products": sorted([*committed["products"], *more])}
    finally:
        with owner_engine.begin() as conn:
            conn.execute(
                text(
                    "delete from goods_receipt_corrections where receipt_id in "
                    "(select id from goods_receipts where store_id = :s)"
                ),
                {"s": committed["store"]},
            )
            conn.execute(
                text(
                    "delete from stock_adjustment_keys where movement_id in "
                    "(select id from stock_movements where store_id = :s)"
                ),
                {"s": committed["store"]},
            )
            for table in (
                "goods_receipt_lines",
                "stock_count_offsets",
                "stock_count_results",
                "stock_count_marks",
                "stock_count_dropped_entries",
                "stock_count_entries",
                "stock_count_claims",
                "stock_count_products",
                "stock_movements",
                "stock_balances",
            ):
                conn.execute(
                    text(
                        f"delete from {table} where product_id in "
                        "(select id from products where sku like 'SCMANY-%')"
                    )
                )
            conn.execute(text("delete from products where sku like 'SCMANY-%'"))


def balances(app_engine, world):
    with Session(app_engine) as s:
        rows = s.execute(
            select(StockBalance.product_id, StockBalance.quantity).where(
                StockBalance.store_id == world["store"]
            )
        )
        return {product_id: quantity for product_id, quantity in rows}


def test_large_count_posts_in_chunks_and_resumes(five, app_engine, clock, monkeypatch, chunk_of_2):
    products = five["products"]
    quantities = {p: n + 1 for n, p in enumerate(products)}
    count_id, version = many(app_engine, clock, five, quantities)
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, five["store"])
        assert counts.post_count(ctx, count_id, version).status == "posting"
        s.commit()
        assert counts.progress(s, count_id) == (0, 5, 0)
        with pytest.raises(Conflict) as refused:
            counts.reopen(ctx, count_id)
        assert refused.value.code == "count_posted"
    assert set(balances(app_engine, five).values()) == {0}

    # the worker stops in its second transaction
    real, calls = counts.record_movement, []

    def stops(ctx, **kwargs):
        calls.append(kwargs["product_id"])
        if len(calls) == 4:
            raise KeyboardInterrupt
        return real(ctx, **kwargs)

    monkeypatch.setattr(counts, "record_movement", stops)
    with pytest.raises(KeyboardInterrupt):
        jobs.job_post_counts(app_engine, clock)
    monkeypatch.setattr(counts, "record_movement", real)
    with Session(app_engine) as s:
        assert counts.progress(s, count_id) == (2, 5, 0)
    assert balances(app_engine, five) == dict.fromkeys(products, 0) | {
        p: quantities[p] for p in products[:2]
    }

    assert jobs.job_post_counts(app_engine, clock) == {
        "counts": 1,
        "products": 3,
        "failed_products": 0,
    }
    assert balances(app_engine, five) == quantities
    with Session(app_engine) as s:
        count = s.get(StockCount, count_id)
        assert (count.status, counts.progress(s, count_id)) == ("posted", (5, 5, 0))
        assert s.scalar(select(func.count()).select_from(StockCountClaim)) == 0
        assert verify_ledger(s.connection(), five["store"]) == []
    idle = jobs.job_post_counts(app_engine, clock)
    assert jobs.JOB_SCHEDULE["post_counts"].idle(idle)


def test_records_mended_while_the_job_is_halfway(five, app_engine, clock, chunk_of_2):
    """Each product was typed as 100 where 10 came, but for the last, which agrees. The job has
    done two; the others are mended, one by hand, before it goes on."""
    products = five["products"]
    with Session(app_engine) as s:
        store = s.get(Store, five["store"])
        for product_id in products[:-1]:
            move(s, clock, store, product_id, 100)
        move(s, clock, store, products[-1], 12)
        s.commit()
    count_id, version = many(
        app_engine, clock, five, dict.fromkeys(products[:-1], 10) | {products[-1]: 12}
    )

    def by_hand(session, product_id, quantity):
        service.adjust_stock(
            full_ctx(session, clock, five["store"]),
            product_id=product_id,
            movement_type=MovementType.COUNT_CORRECTION,
            quantity_delta=quantity,
            reason="By hand",
            idempotency_key=uuid4(),
        )

    with Session(app_engine) as s:
        counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
        s.commit()
        (waiting,) = counts.waiting_counts(s)
        assert counts.post_next(s, clock, waiting) == (2, 0, False)
        s.commit()
        by_hand(s, products[2], -90)
        by_hand(s, products[3], -40)
        by_hand(s, products[4], 5)  # wrongly: 12 were counted
        s.commit()
    assert jobs.job_post_counts(app_engine, clock)["products"] == 3
    assert balances(app_engine, five) == dict.fromkeys(products[:-1], 10) | {products[-1]: 12}
    with Session(app_engine) as s:
        rows = s.execute(
            select(StockCountResult.records_changed, StockCountResult.correction)
            .where(StockCountResult.count_id == count_id)
            .order_by(StockCountResult.product_id)
        ).all()
        assert [tuple(r) for r in rows] == [(0, -90), (0, -90), (-90, 0), (-40, -50), (5, -5)]


def test_a_document_corrected_while_its_count_is_posting(five, app_engine, clock, chunk_of_2):
    """Every product but the last was typed as 100 where 10 came, and the last one as 12 where 12
    came. The job has done two when all deliveries are corrected: to 10, and to 11."""
    products = five["products"]
    receipt_id = draft(
        app_engine, clock, five, *((p, 12 if p == products[-1] else 100, {}) for p in products)
    )
    with Session(app_engine) as s:
        receipts.post_receipt(
            full_ctx(s, clock, five["store"]), receipt_id, lines_seen(s, receipt_id)
        )
        s.commit()
    there = dict.fromkeys(products[:-1], 10) | {products[-1]: 12}
    count_id, version = many(app_engine, clock, five, there)
    with Session(app_engine) as s:
        counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
        s.commit()
        (waiting,) = counts.waiting_counts(s)
        counts.post_next(s, clock, waiting)
        s.commit()
        ctx = full_ctx(s, clock, five["store"])
        for line in receipts.lines_of(s, receipt_id):
            quantity = 11 if line.product_id == products[-1] else 10
            data = {"quantity": quantity, "reason": "Mistyped", "idempotency_key": uuid4()}
            corrections.correct_line(
                ctx, receipt_id, line.id, corrections.ReceiptCorrectionIn(**data, base_sequence=0)
            )
        s.commit()
        offsets = s.scalars(select(StockCountOffset.product_id)).all()
        assert sorted(offsets) == products[:2]
    jobs.job_post_counts(app_engine, clock)
    assert balances(app_engine, five) == there
    with Session(app_engine) as s:
        assert verify_ledger(s.connection(), five["store"]) == []


@pytest.mark.parametrize("mend_first", [True, False])
def test_a_correction_beside_the_end_of_a_count_that_agreed(
    committed,  # noqa: F811
    app_engine,
    clock,
    mend_first,
):
    """12 typed, 12 counted, 11 really came: whichever is first, 12 are there. Nothing holds the
    stock of a product that agreed, so they meet at the store's records."""
    product = committed["product"]
    receipt_id = draft(app_engine, clock, committed, (product, 12, {}))
    with Session(app_engine) as s:
        receipts.post_receipt(
            full_ctx(s, clock, committed["store"]), receipt_id, lines_seen(s, receipt_id)
        )
        line_id = receipts.lines_of(s, receipt_id)[0].id
        s.commit()
    count_id, version = many(app_engine, clock, committed, {product: 12})

    def mend(session):
        ctx = full_ctx(session, clock, committed["store"])
        data = {"quantity": 11, "reason": "Mistyped", "idempotency_key": uuid4()}
        sent = corrections.ReceiptCorrectionIn(**data, base_sequence=0)
        return corrections.correct_line(ctx, receipt_id, line_id, sent)[0].quantity

    with Session(app_engine) as s:
        counts.start_posting(full_ctx(s, clock, committed["store"]), count_id, version)
        s.commit()

    def close(session):
        ctx = full_ctx(session, clock, committed["store"])
        return "posted" if counts.post_some(ctx, count_id).finished else None

    first, second = (mend, close) if mend_first else (close, mend)
    with Session(app_engine) as s:
        first(s)
        assert beside(app_engine, s, second) == ["posted" if mend_first else 11]
    assert balances(app_engine, committed)[product] == 12


def test_a_request_posts_in_steps_that_are_committed(five, app_engine, clock, monkeypatch):
    """5 differ, 2 a transaction: what is done when it is interrupted stays, and the worker goes
    on."""
    monkeypatch.setattr(counts, "CHUNK", 2)
    count_id, version = many(app_engine, clock, five, dict.fromkeys(five["products"], 3))
    real, calls = counts.record_movement, []

    def stops(ctx, **kwargs):
        calls.append(kwargs["product_id"])
        if len(calls) == 4:
            raise KeyboardInterrupt
        return real(ctx, **kwargs)

    monkeypatch.setattr(counts, "record_movement", stops)
    with Session(app_engine) as s, pytest.raises(KeyboardInterrupt):
        counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
    monkeypatch.setattr(counts, "record_movement", real)
    with Session(app_engine) as s:
        assert counts.progress(s, count_id) == (2, 5, 0)
        # sent again, it says how far it is
        count = counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
        assert count.status == "posting"
    assert jobs.job_post_counts(app_engine, clock)["products"] == 3
    count_id, version = many(app_engine, clock, five, dict.fromkeys(five["products"], 4))
    with Session(app_engine) as s:
        count = counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
        assert count.status == "posted"
        s.commit()
    assert balances(app_engine, five) == dict.fromkeys(five["products"], 4)


@pytest.mark.parametrize("what", ["delivery", "return"])
def test_a_document_that_waits_for_a_count_holds_no_number(
    committed,  # noqa: F811
    app_engine,
    clock,
    what,
):
    """The numbers of documents are also those of sales entered by hand."""
    product = committed["product"]
    receipt_id = draft(app_engine, clock, committed, (product, 5, {}))

    def document(session):
        ctx = full_ctx(session, clock, committed["store"])
        if what == "delivery":
            return receipts.post_receipt(
                ctx, receipt_id, lines_seen(ctx.session, receipt_id)
            ).status
        data = {
            "supplier_id": committed["supplier"],
            "lines": [{"product_id": product, "quantity": 1, "reason": "damaged"}],
            "allow_negative": True,
            "idempotency_key": uuid4(),
        }
        made = supplier_returns.SupplierReturnIn.model_validate(data)
        return supplier_returns.create_supplier_return(ctx, made)[0].status

    with Session(app_engine) as s:
        service.lock_records(full_ctx(s, clock, committed["store"]), exclusive=True)
        real = s.commit

        def free_then_commit():
            with Session(app_engine) as other:
                other.execute(text("set local lock_timeout = '2s'"))
                lock_counter(other, committed["store"])
            real()

        s.commit = free_then_commit
        assert beside(app_engine, s, document) == ["posted"]


def test_a_mend_beside_posting_is_not_lost(committed, app_engine, clock):  # noqa: F811
    """The mend holds the stock when posting comes to it: posting waits, and then sees it."""
    product = committed["product"]
    with Session(app_engine) as s:
        move(s, clock, s.get(Store, committed["store"]), product, 100)
        s.commit()
    count_id, version = many(app_engine, clock, committed, {product: 10})

    def post_it(session):
        ctx = full_ctx(session, clock, committed["store"])
        return counts.post_count(ctx, count_id, version).status

    with Session(app_engine) as s:
        service.adjust_stock(
            full_ctx(s, clock, committed["store"]),
            product_id=product,
            movement_type=MovementType.COUNT_CORRECTION,
            quantity_delta=-90,
            reason="By hand",
            idempotency_key=uuid4(),
        )
        assert beside(app_engine, s, post_it) == ["posted"]
    assert balances(app_engine, committed)[product] == 10


def test_setting_to_zero_waits_for_a_mend(two_counts, committed, app_engine, clock):  # noqa: F811
    """What it reads is clearly before or after every document."""
    product = committed["product"]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        move(s, clock, s.get(Store, committed["store"]), product, -100)
        counts.to_review(ctx, two_counts[0])
        s.commit()

    def zero(session):
        ctx = full_ctx(session, clock, committed["store"])
        return counts.set_to_zero(ctx, two_counts[0], 2)[1]

    with Session(app_engine) as s:
        service.adjust_stock(
            full_ctx(s, clock, committed["store"]),
            product_id=product,
            movement_type=MovementType.COUNT_CORRECTION,
            quantity_delta=-90,
            reason="By hand",
            idempotency_key=uuid4(),
        )
        assert beside(app_engine, s, zero) == [1]
    with Session(app_engine) as s:
        assert s.scalar(select(StockCountEntry.balance_at_entry)) == -190
        line = counts.review_lines(
            full_ctx(s, clock, committed["store"]), two_counts[0], cursor=None
        )[0][0]
        assert (line.records_changed, line.difference) == (0, 190)


def test_a_product_that_fails_does_not_hold_up_the_rest(five, app_engine, clock, chunk_of_2):
    first, *rest = five["products"]
    with Session(app_engine) as s:
        move(s, clock, s.get(Store, five["store"]), first, -5)
        s.commit()
    # 5 below zero and the most that can be entered: the difference is out of bounds
    count_id, version = many(app_engine, clock, five, {first: 10**12} | dict.fromkeys(rest, 3))
    with Session(app_engine) as s:
        counts.post_count(full_ctx(s, clock, five["store"]), count_id, version)
        s.commit()
    detail = jobs.job_post_counts(app_engine, clock)
    assert detail == {"counts": 1, "products": 5, "failed_products": 1}
    assert balances(app_engine, five) == dict.fromkeys(rest, 3) | {first: -5}
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, five["store"])
        assert counts.progress(s, count_id) == (5, 5, 1)
        (line,), after = counts.review_lines(ctx, count_id, only_failed=True, cursor=None)
        assert (line.product_id, line.result, line.error) == (first, "failed", "invalid_delta")
        assert after is None and s.get(StockCount, count_id).status == "posted"
        # it can be counted again
        count = counts.create_count(ctx, uuid4(), "scanned")
        counts.add_entry(ctx, count.id, uuid4(), product_id=first, area="shelf", quantity=1)


def test_a_count_that_cannot_go_on_does_not_stop_the_others(
    five, app_engine, clock, monkeypatch, chunk_of_2
):
    products = five["products"]
    ids = []
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, five["store"])
        for chosen in (products[:3], products[3:]):
            count = counts.create_count(ctx, uuid4(), "scanned")
            for p in chosen:
                counts.add_entry(ctx, count.id, uuid4(), product_id=p, area="shelf", quantity=1)
            counts.to_review(ctx, count.id)
            ids.append((count.id, count.version))
        s.commit()
        monkeypatch.setattr(counts, "INLINE", 1)
        for count_id, version in ids:
            counts.post_count(ctx, count_id, version)
        s.commit()
    real = counts._post_some

    def broken(ctx, count):
        if count.id == ids[0][0]:
            raise RuntimeError("no")
        return real(ctx, count)

    monkeypatch.setattr(counts, "_post_some", broken)
    with pytest.raises(jobs.JobFailed) as failed:
        jobs.job_post_counts(app_engine, clock)
    assert failed.value.detail["counts"] == 1
    assert [f["count"] for f in failed.value.detail["failures"]] == ["SC-000001"]


def test_two_post_the_same_count_at_once(five, app_engine, clock, chunk_of_2):
    """Two workers beside each other, and the request sent twice: everything once."""
    quantities = {p: n + 1 for n, p in enumerate(five["products"])}
    count_id, version = many(app_engine, clock, five, quantities)

    def request(session):
        ctx = full_ctx(session, clock, five["store"])
        return counts.post_count(ctx, count_id, version).status

    assert together(app_engine, request, request) == ["posting"] * 2

    def work(session):
        products = 0
        (waiting,) = counts.waiting_counts(session)
        session.commit()
        while True:
            done = counts.post_next(session, clock, waiting)
            session.commit()
            products += done.products
            if done.finished:
                return products

    assert sum(together(app_engine, work, work)) == 5
    assert balances(app_engine, five) == quantities
    with Session(app_engine) as s:
        moves = select(func.count()).where(StockMovement.store_id == five["store"])
        assert s.scalar(moves) == 5


# ---- at the same moment -------------------------------------------------------------------------


def adder(clock, world, count_id, product_id, entry_id=None, quantity=1, replaces=None):
    def add(session):
        ctx = full_ctx(session, clock, world["store"])
        return counts.add_entry(
            ctx,
            count_id,
            entry_id or uuid4(),
            product_id=product_id,
            area="shelf",
            quantity=quantity,
            replaces=replaces,
        ).quantity

    return add


@pytest.fixture
def two_counts(committed, app_engine, clock):  # noqa: F811
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        made = [counts.create_count(ctx, uuid4(), "all").id for _ in range(2)]
        s.commit()
    return made


def test_two_counts_add_one_product_at_once(two_counts, committed, app_engine, clock):  # noqa: F811
    first, second = (adder(clock, committed, c, committed["product"]) for c in two_counts)
    with Session(app_engine) as s:
        first(s)
        assert beside(app_engine, s, second) == ["in_other_count"]
    other = committed["products"][1]
    results = together(
        app_engine, *(adder(clock, committed, c, other) for c in (*two_counts, *two_counts))
    )
    assert sorted(map(str, results)) == ["1", "1", "in_other_count", "in_other_count"]


def test_one_entry_twice_at_once(two_counts, committed, app_engine, clock):  # noqa: F811
    entry_id = uuid4()
    add = adder(clock, committed, two_counts[0], committed["product"], entry_id, 4)
    with Session(app_engine) as s:
        add(s)
        assert beside(app_engine, s, add) == [4]
    assert together(app_engine, *[add] * 4) == [4] * 4
    with Session(app_engine) as s:
        assert s.scalar(select(func.count()).select_from(StockCountEntry)) == 1


def test_an_entry_beside_a_recount_that_names_it(
    two_counts,
    committed,  # noqa: F811
    app_engine,
    clock,
):
    """Whichever is first, the entry does not count afterwards."""
    count_id, product = two_counts[0], committed["product"]
    for entry_first in (True, False):
        entry_id = uuid4()
        add = adder(clock, committed, count_id, product, entry_id)

        def redo(session, entry_id=entry_id):
            ctx = full_ctx(session, clock, committed["store"])
            return counts.recount(ctx, count_id, product, [entry_id])

        first, second = (add, redo) if entry_first else (redo, add)
        with Session(app_engine) as s:
            first(s)
            assert beside(app_engine, s, second) == [None if entry_first else "entry_replaced"]
        with Session(app_engine) as s:
            live = select(func.count()).where(StockCountEntry.replaced_at.is_(None))
            assert s.scalar(live) == 0


def test_an_entry_beside_one_that_replaces_it(
    two_counts,
    committed,  # noqa: F811
    app_engine,
    clock,
):
    """Whichever is first, only the new one counts. One that is not named refuses it."""
    count_id, product = two_counts[0], committed["product"]
    kept: list = []
    for entry_first in (True, False):
        entry_id, new = uuid4(), uuid4()
        add = adder(clock, committed, count_id, product, entry_id)
        instead = adder(clock, committed, count_id, product, new, 5, [entry_id, *kept])
        first, second = (add, instead) if entry_first else (instead, add)
        with Session(app_engine) as s:
            first(s)
            assert beside(app_engine, s, second) == [5 if entry_first else "entry_replaced"]
        with Session(app_engine) as s:
            live = select(StockCountEntry.id).where(StockCountEntry.replaced_at.is_(None))
            assert s.scalars(live).all() == [new]
        kept = [new]
    with Session(app_engine) as s:
        adder(clock, committed, count_id, product)(s)
        late = adder(clock, committed, count_id, product, None, 5, kept)
        assert beside(app_engine, s, late) == ["entries_changed"]


def test_an_entry_beside_the_end_of_counting(two_counts, committed, app_engine, clock):  # noqa: F811
    add = adder(clock, committed, two_counts[0], committed["product"])
    with Session(app_engine) as s:
        counts.to_review(full_ctx(s, clock, committed["store"]), two_counts[0])
        assert beside(app_engine, s, add) == ["count_not_open"]


def test_an_entry_waits_for_a_sale_and_reads_what_it_left(
    two_counts,
    committed,  # noqa: F811
    app_engine,
    clock,
):
    product = committed["product"]
    with Session(app_engine) as s:
        store = s.get(Store, committed["store"])
        move(s, clock, store, product, -3)
        beside(app_engine, s, adder(clock, committed, two_counts[0], product))
    with Session(app_engine) as s:
        assert s.scalar(select(StockCountEntry.balance_at_entry)) == -3


def test_setting_to_zero_after_another_count_posted(
    two_counts,
    committed,  # noqa: F811
    app_engine,
    clock,
):
    """The other count, begun at the same time, found 7 and is just being posted: they are left
    alone, as it was not known here that they are gone."""
    product, (one, two) = committed["product"], two_counts
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        move(s, clock, s.get(Store, committed["store"]), product, 10)
        adder(clock, committed, one, product, quantity=7)(s)
        version = counts.to_review(ctx, one).version
        two_version = counts.to_review(ctx, two).version
        s.commit()

    def zero(session):
        ctx = full_ctx(session, clock, committed["store"])
        return counts.set_to_zero(ctx, two, two_version)[1:]

    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        counts.start_posting(ctx, one, version)
        s.commit()
        assert counts.post_some(ctx, one).finished
        assert beside(app_engine, s, zero) == [(0, 1)]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        page = counts.list_set_aside(ctx, two, cursor=None)
        assert [(i.why, i.other_count) for i in page.items] == [("counted", "SC-000001")]
        counts.post_count(ctx, two, two_version)
        s.commit()
    assert balances(app_engine, committed)[product] == 7


@pytest.mark.parametrize("recounted", [False, True])
def test_a_return_at_the_till_while_products_are_set_to_zero(
    two_counts,
    committed,  # noqa: F811
    five,
    app_engine,
    clock,
    recounted,
):
    """The other product is being entered in another count, so the claims wait; meanwhile a
    customer brings one back. It is in the balance by the time the zeros are written. The claim
    taken for it goes again, also if a third product, which was to be counted again and has its
    claim already, makes the zeros as many as the new claims."""
    first, second = committed["products"]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        store = s.get(Store, committed["store"])
        if recounted:
            third = next(p for p in five["products"] if p not in (first, second))
            move(s, clock, store, third, -5)
            adder(clock, committed, two_counts[1], third, again := uuid4())(s)
            counts.recount(ctx, two_counts[1], third, [again])
        for product_id in (first, second):
            move(s, clock, store, product_id, -2)
        version = counts.to_review(ctx, two_counts[1]).version
        s.commit()
        # claims are taken in product order: the first is free, the second is waited for
        adder(clock, committed, two_counts[0], max(first, second))(s)
        zero = threading.Thread(target=lambda: outcome.append(zeroed()))
        outcome: list = []

        def zeroed():
            with Session(app_engine) as other:
                ctx = full_ctx(other, clock, committed["store"])
                done = counts.set_to_zero(ctx, two_counts[1], version)[1:]
                other.commit()
                return done

        zero.start()
        zero.join(timeout=0.7)
        assert zero.is_alive(), outcome
        with Session(app_engine) as till:
            store = till.get(Store, committed["store"])
            move(till, clock, store, min(first, second), 1, MovementType.CUSTOMER_RETURN)
            till.commit()
        s.rollback()
        zero.join(timeout=30)
    assert outcome == [(1 + recounted, 1)]
    with Session(app_engine) as s:
        if recounted:
            claims = set(s.scalars(select(StockCountClaim.product_id)))
            assert claims == set(s.scalars(select(StockCountEntry.product_id)))
            return
        (claim,) = s.scalars(select(StockCountClaim))
        (entry,) = s.scalars(select(StockCountEntry))
        assert claim.product_id == entry.product_id == max(first, second)


def test_the_unit_type_is_fixed_while_a_product_is_counted(world, db, clock):
    _, clerk, store, _, _, _, eggs = world
    count = start(clerk)
    ok(enter(clerk, count, eggs, 30))
    patch = catalogue.ProductPatch(unit_type="weight")
    with pytest.raises(Conflict) as refused:
        catalogue.update_product(system_ctx(db, clock, store.id), eggs.id, patch)
    assert refused.value.code == "unit_type_in_use"
    ok(act(clerk, count, "cancel"))
    catalogue.update_product(system_ctx(db, clock, store.id), eggs.id, patch)


def test_tills_sell_while_a_large_count_posts(shop, app_engine, clock, monkeypatch):  # noqa: F811
    """Two tills sell both products while the worker corrects them, one a transaction."""
    monkeypatch.setattr(counts, "CHUNK", 1)
    monkeypatch.setattr(counts, "INLINE", 1)
    count_id, version = many(app_engine, clock, shop, dict.fromkeys(shop["products"], 9))
    with Session(app_engine) as s:
        counts.post_count(full_ctx(s, clock, shop["store"]), count_id, version)
        s.commit()

    def work(_session):
        return jobs.job_post_counts(app_engine, clock)["products"]

    assert together(app_engine, work, seller(shop, 0), seller(shop, 1)) == [2, "sold", "sold"]
    assert balances(app_engine, shop) == dict.fromkeys(shop["products"], 7)


# ---- corrections of deliveries after a count ----------------------------------------------------


def test_a_delivery_correction_replays_the_cost_a_count_found(world, db, clock):
    """10 came at an unknown cost; a count finds 2 more, and the 50.00 the supplier asks by
    now; then 12 came at 70.00: the average is 60.00."""
    manager, _, store, acme, _, _, eggs = world
    receipt, row = delivered(manager, acme, eggs, 10)
    move(db, clock, store, eggs, -10)
    put_product(manager, acme, eggs, pack_size=1, pack_cost_minor=5000)
    count = start(manager)
    ok(enter(manager, count, eggs, 12))
    reviewed(manager, count)
    ok(post(manager, count))
    result = db.scalars(select(StockCountResult)).one()
    assert (result.set_average, result.unit_cost_micro) == (True, 5000 * MICRO)
    second, its_row = delivered(manager, acme, eggs, 12, pack_cost_minor=7000)
    assert stock(db, store, eggs) == (24, 6000 * MICRO)
    # 3 of the first 10 never came: the count would have found 15 more, not 12, at the same cost
    ok(correct(manager, receipt, row, quantity=7))
    assert stock(db, store, eggs) == (24, 6000 * MICRO)
    # their cost becomes known, 30.00: the count would not have asked the supplier
    ok(correct(manager, receipt, row, pack_size=1, pack_cost_minor=3000))
    assert stock(db, store, eggs) == (24, 5000 * MICRO)


def test_an_opening_count_before_a_corrected_delivery(world, db, clock):
    """R52: the first delivery finds what the opening count left, cost included."""
    manager, _, store, acme, milk, *_ = world
    count = start(manager)
    ok(enter(manager, count, milk, 10))
    reviewed(manager, count)
    ok(post(manager, count))
    assert last_move(db, milk).movement_type == "opening_balance"
    receipt, row = delivered(manager, acme, milk, 10, pack_size=1, pack_cost_minor=100)
    assert stock(db, store, milk) == (20, 75 * MICRO)
    ok(correct(manager, receipt, row, quantity=30))
    assert stock(db, store, milk) == (40, 87_500_000)


def test_an_opening_count_after_a_line_that_never_came(world, db, clock):
    """R52: 0 of a delivery came, all damaged; the opening count then sets the cost. Correcting
    the line to 5 of unknown cost replays over the opening."""
    manager, _, store, acme, _, _, eggs = world
    receipt, row = delivered(manager, acme, eggs, 0, damaged_quantity=5)
    put_product(manager, acme, eggs, pack_size=1, pack_cost_minor=80)
    count = start(manager)
    ok(enter(manager, count, eggs, 10))
    reviewed(manager, count)
    ok(post(manager, count))
    assert last_move(db, eggs).movement_type == "opening_balance"
    ok(correct(manager, receipt, row, quantity=5))
    assert stock(db, store, eggs) == (10, 80 * MICRO)  # counted since


# ---- real sessions ------------------------------------------------------------------------------


def test_counts_work_on_the_apps_own_sessions(committed, owner_engine, settings, clock):  # noqa: F811
    """Nothing overridden: every request commits and closes its own session."""
    with Session(owner_engine) as s:
        store = s.get(Store, committed["store"])
        username = make_user(s, clock, store).username
        first, second = (s.get(catalogue.Product, p) for p in committed["products"])
        for product in (first, second):
            move(s, clock, store, product, 5)
        s.commit()
        for row in (store, first, second):
            s.refresh(row)
        s.expunge_all()
    with TestClient(create_app(settings, clock=clock)) as client:
        login(client, username)
        count, entry_id = start(client, "all"), uuid4()
        assert ok(client.get(URL))["items"][0]["number"] == "SC-000001"
        sent = ok(enter(client, count, first, 4, entry_id=entry_id))
        assert ok(enter(client, count, first, 4, entry_id=entry_id)) == sent
        assert redo(client, count, first, entry_id).status_code == 204
        ok(enter(client, count, first, 3))
        assert len(ok(client.get(f"{URL}/{count['id']}/entries"))["items"]) == 1
        assert ok(client.get(f"{URL}/{count['id']}/products"))["items"] == []
        reviewed(client, count)
        assert ok(act(client, count, "reopen"))["status"] == "open"
        reviewed(client, count)
        assert uncounted(client, count)["count"] == 1
        assert ok(act(client, count, "set-to-zero"))["products"] == 1
        assert lines(client, count) == {first.sku: (3, 5, -2), second.sku: (0, 5, -5)}
        assert ok(post(client, count))["status"] == "posted"
        assert ok(client.get(f"{URL}/{count['id']}"))["progress"]["done"] == 2
        assert ok(act(client, start(client), "cancel"))["status"] == "cancelled"
    with Session(owner_engine) as s:
        assert stock(s, store, first)[0] == 3 and stock(s, store, second)[0] == 0


# ---- many products -------------------------------------------------------------------------------


@pytest.mark.slow
def test_a_count_of_100k_products(owner_engine, clock, capsys):
    """On a database of its own, committed and analysed, as autovacuum leaves it."""
    admin, name, url = _scratch_db(owner_engine)
    owner = create_engine(url)
    app = create_engine(make_url(url).set(username="sm_app"))
    said = []

    def timed(label, act, limit):
        started = timer.perf_counter()
        with Session(app) as s:
            result = act(full_ctx(s, clock, store_id))
            s.commit()
        took = timer.perf_counter() - started
        said.append(f"{label}: {took:.2f} s")
        assert took < limit, said
        return result

    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = url
        command.upgrade(cfg, "head")
        with Session(owner) as s:
            store_id = make_store(s, clock).id
            template = make_product(s, clock, s.get(Store, store_id), sku="T").id
            s.commit()
        p = {"s": store_id, "t": template, "now": clock.now()}
        for sql in (
            "insert into products (id, sku, name, unit_type, tax_class_id, search_text, "
            "created_at, updated_at) select gen_random_uuid(), 'K' || n, name, unit_type, "
            "tax_class_id, search_text, :now, :now "
            "from products, generate_series(1, 100000) n where id = :t",
            "insert into stock_balances (store_id, product_id, quantity, updated_at, "
            "avg_cost_micro) select :s, id, 20, :now, 1000000 * (1 + length(sku)) "
            "from products where sku like 'K%'",
            "insert into stock_movements (id, occurred_at, store_id, product_id, movement_type, "
            "quantity_delta) select uuidv7(), :now, :s, id, 'received', 20 "
            "from products where sku like 'K%'",
            "analyze",
        ):
            with owner.begin() as conn:
                conn.execute(text(sql), p)
        with Session(app) as s:
            products = s.scalars(
                select(StockBalance.product_id).order_by(StockBalance.product_id)
            ).all()

        def version_now(ctx):
            return counts.get_count(ctx, count_id).version

        def new(ctx):
            return counts.create_count(ctx, uuid4(), "all").id

        def enter_one(product_id):
            return lambda ctx: counts.add_entry(
                ctx, count_id, uuid4(), product_id=product_id, area="shelf", quantity=3
            )

        count_id = timed("create", new, 2)
        took = []
        for product_id in products[:200]:
            started = timer.perf_counter()
            with Session(app) as s:
                enter_one(product_id)(full_ctx(s, clock, store_id))
                s.commit()
            took.append((timer.perf_counter() - started) * 1000)
        took.sort()
        said.append(f"add an entry: median {took[100]:.1f} ms, p95 {took[190]:.1f} ms")

        # 20,000 products counted by hand: 5,000 of them differ
        with owner.begin() as conn:
            for sql in (
                "insert into stock_count_claims select :s, product_id, :c from stock_balances "
                "where product_id > :last order by product_id limit 19800",
                "insert into stock_count_entries (id, count_id, product_id, area, quantity, "
                "balance_at_entry, received_at_entry, corrected_at_entry, ledger_position, "
                "counted_at) select uuidv7(), :c, product_id, 'shelf', "
                "case when row_number() over (order by product_id) <= 4800 then 17 else 20 end, "
                "20, 20, 0, uuidv7(), :now from stock_count_claims where product_id > :last",
            ):
                conn.execute(text(sql), p | {"c": count_id, "last": products[199]})
        with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("analyze"))

            # 500 mended by hand and 300,000 other movements since
            mend = text(
                "insert into stock_movements (id, occurred_at, store_id, product_id, "
                "movement_type, quantity_delta) select uuidv7(), :now, :s, product_id, :kind, "
                ":q from stock_balances, generate_series(1, :times) where product_id > :last "
                "order by product_id limit :n"
            )
            last = {"last": products[199]}
            conn.execute(
                mend, p | last | {"kind": "count_correction", "q": 1, "times": 1, "n": 500}
            )
            conn.execute(mend, p | last | {"kind": "sold", "q": -1, "times": 4, "n": 300_000})
            conn.execute(
                text(
                    "update stock_balances b set quantity = (select sum(quantity_delta) "
                    "from stock_movements m where m.product_id = b.product_id)"
                )
            )

        def open_review(ctx):
            counts.review_lines(ctx, count_id, cursor=None)
            return counts.review_totals(ctx, count_id)

        timed("to review", lambda ctx: counts.to_review(ctx, count_id), 2)
        totals = timed("open the review of 20,000", open_review, 5)
        assert (totals.products, totals.different) == (20_000, 5_000)
        timed(
            "list the 80,000 not counted",
            lambda c: counts.list_uncounted(c, count_id, cursor=None),
            10,
        )

        # 5,000 corrections while a till sells five products at a time
        version = timed(
            "start posting",
            lambda c: counts.post_count(c, count_id, version_now(c)).version,
            10,
        )
        assert version
        stop, sales = threading.Event(), []

        def till():
            rng = random.Random(1)
            while not stop.is_set():
                chosen = sorted(rng.sample(products[:5000], 5))
                started = timer.perf_counter()
                with Session(app) as s:
                    ctx = system_ctx(s, clock, store_id)
                    for product_id in chosen:
                        record_movement(
                            ctx,
                            product_id=product_id,
                            movement_type=MovementType.SOLD,
                            quantity_delta=-1,
                            reason=None,
                        )
                    s.commit()
                sales.append((timer.perf_counter() - started) * 1000)
                timer.sleep(0.01)

        thread = threading.Thread(target=till, daemon=True)
        thread.start()
        started = timer.perf_counter()
        try:
            detail = jobs.job_post_counts(app, clock)
            took_posting = timer.perf_counter() - started
        finally:
            stop.set()
            thread.join(timeout=30)
        assert detail == {"counts": 1, "products": 5000, "failed_products": 0}
        sales.sort()
        said.append(
            f"post 5,000 corrections: {took_posting:.1f} s; meanwhile {len(sales)} sales, "
            f"median {sales[len(sales) // 2]:.0f} ms, p95 {sales[len(sales) * 95 // 100]:.0f} ms, "
            f"longest {sales[-1]:.0f} ms"
        )

        count_id = timed("create", new, 2)
        timed("to review", lambda ctx: counts.to_review(ctx, count_id), 2)
        _, zeroed, _ = timed(
            "set 100,000 to zero", lambda c: counts.set_to_zero(c, count_id, version_now(c)), 60
        )
        assert zeroed > 99_000
        timed("open the review of 100,000", open_review, 15)
        with Session(app) as s:
            assert verify_ledger(s.connection(), store_id) == []
    finally:
        with capsys.disabled():
            print("\n" + "\n".join(said))
        owner.dispose()
        app.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
