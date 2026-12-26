"""Goods-in: drafts written line by line from a phone, posting, differences, costs, expiry."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from conftest import login
from factories import make_product, make_store, make_user, system_ctx, without_ids
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_purchase_orders import (  # noqa: F401 - committed is a fixture
    act,
    buyer_with,
    committed,
    create,
    fetch,
    line,
    ok,
    send,
)
from test_suppliers import audits, error, new_supplier, put_product

from supermarket.app import create_app
from supermarket.auth.permissions import Permission
from supermarket.purchasing import receipts
from supermarket.purchasing.receipt_models import GoodsReceipt, GoodsReceiptLine
from supermarket.stock.models import StockBalance, StockBatch, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store
from supermarket.suppliers.models import SupplierProduct

GOODS_IN = "/api/goods-in"
TODAY = date(2026, 12, 18)
MICRO = 1_000_000


@pytest.fixture
def world(db, clock, client_as):
    """A manager; MILK (ACME, 12 for 6.00), RICE by weight (ACME, 5 kg, cost unknown), YOG
    tracks expiry (ACME, 10 for 5.00) and EGGS, which ACME does not list."""
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    milk = make_product(db, clock, store, sku="MILK-1")
    rice = make_product(db, clock, store, sku="RICE-1", unit_type="weight")
    yog = make_product(db, clock, store, sku="YOG-1")
    yog.track_expiry = True
    eggs = make_product(db, clock, store, sku="EGGS-1")
    db.flush()
    acme = new_supplier(manager)
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=600)
    put_product(manager, acme, rice, pack_size=5000)
    put_product(manager, acme, yog, pack_size=10, pack_cost_minor=500)
    return manager, store, acme, milk, rice, yog, eggs


def sent_order(manager, acme, *lines):
    return ok(send(manager, create(manager, acme, *lines)))


def start(client, supplier, order=None, receipt_id=None, **extra):
    sent = {"supplier_id": supplier["id"], "order_id": order and order["id"]} | extra
    return client.put(f"{GOODS_IN}/{receipt_id or uuid4()}", json=sent)


def started(client, supplier, order=None, **extra):
    return ok(start(client, supplier, order, **extra))


def put(client, receipt, product, quantity, on=None, **extra):
    """`on` is the line being edited, as the client last saw it, or the id of a new one."""
    line_id, version = (on["id"], on["version"]) if isinstance(on, dict) else (on or uuid4(), 0)
    sent = {"product_id": str(product.id), "quantity": quantity, "version": version} | extra
    return client.put(f"{GOODS_IN}/{receipt['id']}/lines/{line_id}", json=sent)


def remove(client, receipt, on):
    line_id, version = (on["id"], on["version"]) if isinstance(on, dict) else (on, 0)
    path = f"{GOODS_IN}/{receipt['id']}/lines/{line_id}"
    return client.delete(path, params={"version": version})


def seen_lines(receipt):
    return [{"id": ln["id"], "version": ln["version"]} for ln in receipt["lines"]]


def post(client, receipt, lines=None):
    """`lines` is what the client saw; left out, the delivery as it is now."""
    if lines is None:
        lines = seen_lines(read(client, receipt))
    return client.post(f"{GOODS_IN}/{receipt['id']}/post", json={"lines": lines})


def read(client, receipt):
    return ok(client.get(f"{GOODS_IN}/{receipt['id']}"))


def balance(db, store, product):
    row = db.get(StockBalance, (store.id, product.id), populate_existing=True)
    return (row.quantity, row.avg_cost_micro) if row else (0, None)


def difference(answer, product):
    (found,) = [d for d in answer["differences"] if d["product_id"] == str(product.id)]
    keys = ("ordered", "received_before", "received_now", "damaged", "short", "over")
    return tuple(found[k] for k in keys)


def test_receive_against_order_updates_stock_cost_and_status(world, db):
    manager, store, acme, milk, rice, *_ = world
    order = sent_order(manager, acme, line(milk, 3), line(rice, 2))
    receipt = started(manager, acme, order, supplier_document=" INV-7 ")
    assert (receipt["status"], receipt["number"], receipt["lines"]) == ("draft", None, [])
    assert receipt["supplier_document"] == "INV-7" and receipt["order_number"] == "PO-000001"
    milk_line = ok(put(manager, receipt, milk, 36))
    assert (milk_line["pack_size"], milk_line["pack_cost_minor"]) == (12, 600)
    assert (milk_line["cost_source"], milk_line["cost_missing"]) == ("order", False)
    rice_line = ok(put(manager, receipt, rice, 10_000))
    assert (rice_line["cost_source"], rice_line["cost_missing"]) == (None, True)
    assert balance(db, store, milk) == (0, None)  # nothing moves before posting

    answer = ok(post(manager, receipt))
    assert answer["receipt"]["number"] == "GR-000001"
    assert answer["receipt"]["status"] == "posted" and answer["receipt"]["posted_at"]
    assert balance(db, store, milk) == (36, 50 * MICRO)
    assert balance(db, store, rice) == (10_000, None)
    moved = db.scalars(select(StockMovement).where(StockMovement.product_id == milk.id)).one()
    assert (moved.movement_type, moved.unit_cost_micro) == ("received", 50 * MICRO)
    assert (moved.reference_type, str(moved.reference_id)) == ("goods_receipt", receipt["id"])
    after = fetch(manager, order)
    assert after["status"] == "received"
    assert [ln["quantity_received"] for ln in after["lines"]] == [36, 10_000]
    (entry,) = audits(db, "goods_in.post")
    assert entry.after["number"] == "GR-000001" and len(entry.after["differences"]) == 2
    assert "cost" not in str(entry.after)


def test_partial_then_rest(world, db):
    manager, store, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk, 3))
    first = started(manager, acme, order)
    ok(put(manager, first, milk, 24))
    one = ok(post(manager, first))
    assert difference(one, milk) == (36, 0, 24, 0, 12, 0)
    assert fetch(manager, order)["status"] == "partly_received"
    second = started(manager, acme, order)
    ok(put(manager, second, milk, 12))
    two = ok(post(manager, second))
    assert difference(two, milk) == (36, 24, 12, 0, 0, 0)
    assert two["receipt"]["number"] == "GR-000002"
    assert fetch(manager, order)["status"] == "received"
    assert balance(db, store, milk)[0] == 36
    assert ok(post(manager, first)) == one  # what it said then, not what is true now
    # a late truck for an order that is already received: all of it is over
    late = started(manager, acme, order)
    ok(put(manager, late, milk, 6))
    assert difference(ok(post(manager, late)), milk) == (36, 36, 6, 0, 0, 6)
    after = fetch(manager, order)
    assert (after["status"], after["lines"][0]["quantity_received"]) == ("received", 42)


def test_short_over_and_damaged_differences(world, db):
    manager, store, acme, milk, rice, yog, eggs = world
    order = sent_order(manager, acme, line(milk, 3), line(rice, 1), line(yog, 2))
    receipt = started(manager, acme, order)
    ok(put(manager, receipt, milk, 30, damaged_quantity=4))
    ok(put(manager, receipt, rice, 5_200))
    ok(put(manager, receipt, eggs, 6))
    before = ok(manager.get(f"{GOODS_IN}/{receipt['id']}/differences"))
    answer = ok(post(manager, receipt))
    assert answer["differences"] == before["items"]
    assert difference(answer, milk) == (36, 0, 30, 4, 6, 0)
    assert difference(answer, rice) == (5_000, 0, 5_200, 0, 0, 200)
    assert difference(answer, yog) == (20, 0, 0, 0, 20, 0)  # ordered, none came
    assert difference(answer, eggs) == (0, 0, 6, 0, 0, 6)
    assert [d["not_ordered"] for d in answer["differences"]] == [False, False, False, True]
    assert balance(db, store, milk)[0] == 30  # damaged goods never enter stock
    assert fetch(manager, order)["status"] == "partly_received"


def test_expiry_required_only_for_tracked_products(world, db, clock):
    manager, store, acme, milk, _, yog, _ = world
    receipt = started(manager, acme)
    plain = ok(put(manager, receipt, milk, 5))
    missing = ok(put(manager, receipt, yog, 5))
    assert (plain["track_expiry"], missing["track_expiry"]) == (False, True)
    ok(put(manager, receipt, yog, 0, damaged_quantity=2))  # damaged only: no date needed
    refused = error(post(manager, receipt), 422, "expiry_required")
    assert refused["details"] == {"line_ids": [missing["id"]]}

    yesterday = (TODAY - timedelta(days=1)).isoformat()
    missing = ok(put(manager, receipt, yog, 5, missing, expiry_date=yesterday))
    refused = error(post(manager, receipt), 422, "already_expired")
    assert refused["details"] == {"line_ids": [missing["id"]]}
    assert balance(db, store, milk) == (0, None)  # all or nothing

    ok(put(manager, receipt, yog, 5, missing, expiry_date=TODAY.isoformat()))
    # a date on a product that does not need one also makes a batch
    ok(put(manager, receipt, milk, 5, plain, expiry_date="2027-01-10", lot_code=" L1 "))
    # expired goods recorded as damaged are fine
    ok(put(manager, receipt, yog, 0, damaged_quantity=1, expiry_date=yesterday))
    posted = ok(post(manager, receipt))["receipt"]
    batches = {b.product_id: b for b in db.scalars(select(StockBatch))}
    assert batches[yog.id].expiry_date == TODAY and batches[yog.id].quantity_remaining == 5
    assert (batches[milk.id].lot_code, batches[milk.id].quantity_received) == ("L1", 5)
    assert [ln["batch_id"] for ln in posted["lines"]] == [
        str(batches[milk.id].id),
        str(batches[yog.id].id),
        None,
        None,
    ]


def test_expiry_is_compared_with_the_business_day(world, clock, client_as):
    _, _, acme, _, _, yog, _ = world
    clock.set(datetime(2026, 12, 18, 23, 0, tzinfo=UTC))  # 02:00 on the 19th; the day ends at 4
    manager = client_as("manager")
    receipt = started(manager, acme)
    row = ok(put(manager, receipt, yog, 5, expiry_date="2026-12-17"))
    error(post(manager, receipt), 422, "already_expired")
    ok(put(manager, receipt, yog, 5, row, expiry_date="2026-12-18"))
    ok(post(manager, receipt))


def test_two_expiry_dates_for_one_product(world, db):
    manager, store, acme, _, _, yog, _ = world
    order = sent_order(manager, acme, line(yog, 2))
    receipt = started(manager, acme, order)
    ok(put(manager, receipt, yog, 12, expiry_date="2027-01-05", pack_cost_minor=500))
    ok(put(manager, receipt, yog, 8, expiry_date="2026-12-30", pack_cost_minor=1000))
    answer = ok(post(manager, receipt))
    assert difference(answer, yog) == (20, 0, 20, 0, 0, 0)
    moves = db.scalars(select(StockMovement).order_by(StockMovement.id)).all()
    assert [m.quantity_delta for m in moves] == [12, 8]  # in the order they were counted
    batches = db.execute(
        select(StockBatch.quantity_remaining).order_by(StockBatch.expiry_date)
    ).scalars()
    assert list(batches) == [8, 12]
    assert balance(db, store, yog) == (20, 70 * MICRO)  # (12 × 0.50 + 8 × 1.00) / 20
    assert fetch(manager, order)["status"] == "received"


def test_delivery_into_negative_stock(world, db, clock):
    manager, store, acme, _, _, yog, _ = world
    record_movement(
        system_ctx(db, clock, store.id),
        product_id=yog.id,
        movement_type=MovementType.SOLD,
        quantity_delta=-3,
        reason=None,
    )
    receipt = started(manager, acme)
    ok(put(manager, receipt, yog, 10, expiry_date="2027-01-05"))
    ok(post(manager, receipt))
    assert balance(db, store, yog) == (7, 50 * MICRO)
    batch = db.scalars(select(StockBatch)).one()
    assert (batch.quantity_received, batch.quantity_remaining) == (10, 7)


def test_resending_a_line_does_not_double_it(world, db, clock):
    manager, store, acme, milk, _, _, eggs = world
    receipt = started(manager, acme)
    line_id = str(uuid4())
    first = ok(put(manager, receipt, milk, 5, line_id))
    saved = read(manager, receipt)
    clock.advance(timedelta(minutes=1))
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=720)
    assert ok(put(manager, receipt, milk, 5, line_id)) == first
    assert read(manager, receipt) == saved  # nothing changed, not even the time
    changed = ok(put(manager, receipt, milk, 7, first, damaged_quantity=1))
    assert (first["version"], changed["version"]) == (1, 2)
    assert (changed["quantity"], changed["damaged_quantity"]) == (7, 1)
    assert changed["pack_cost_minor"] == 720  # taken again when the line is saved
    assert read(manager, receipt)["updated_at"] != saved["updated_at"]
    swapped = ok(put(manager, receipt, eggs, 7, changed))
    assert (swapped["sku"], swapped["pack_cost_minor"]) == ("EGGS-1", None)
    assert len(read(manager, receipt)["lines"]) == 1

    other = started(manager, acme)
    error(put(manager, other, eggs, 7, line_id), 409, "idempotency_conflict")
    error(remove(manager, other, swapped), 409, "idempotency_conflict")
    # deleting twice is one deletion
    assert remove(manager, receipt, swapped).status_code == 204
    assert remove(manager, receipt, swapped).status_code == 204
    assert read(manager, receipt)["lines"] == []
    # nor may another delivery use the id of a line that is gone
    error(put(manager, other, eggs, 7, line_id), 409, "idempotency_conflict")
    error(remove(manager, other, swapped), 409, "idempotency_conflict")


def test_a_late_resend_does_not_restore_a_deleted_line(world, client_as):
    manager, _, acme, milk, _, _, eggs = world
    clerk = client_as("stock_clerk")
    receipt = started(manager, acme)
    line_id = str(uuid4())
    row = ok(put(clerk, receipt, milk, 5, line_id))
    edited = ok(put(clerk, receipt, milk, 6, row))
    assert remove(manager, receipt, edited).status_code == 204
    error(put(clerk, receipt, milk, 5, line_id), 409, "line_deleted")  # the first request
    error(put(clerk, receipt, milk, 6, row), 409, "line_deleted")  # the edit
    never_seen = {"id": str(uuid4()), "version": 3}
    error(put(clerk, receipt, eggs, 1, never_seen), 409, "line_deleted")
    assert read(manager, receipt)["lines"] == []


def test_a_late_resend_does_not_restore_an_old_quantity(world, client_as):
    manager, _, acme, milk, *_ = world
    clerk = client_as("stock_clerk")
    receipt = started(manager, acme)
    line_id = str(uuid4())
    row = ok(put(clerk, receipt, milk, 10, line_id))
    twelve = ok(put(manager, receipt, milk, 12, row, pack_cost_minor=7654))
    for late in (
        put(clerk, receipt, milk, 10, line_id),
        put(clerk, receipt, milk, 11, row),
        remove(clerk, receipt, row),
    ):
        refused = error(late, 409, "line_changed")
        assert "7654" not in without_ids(late.text)
        now = refused["details"]["line"]
        assert (now["quantity"], now["version"]) == (12, 2)
        assert [now[k] for k in ("pack_cost_minor", "cost_source", "cost_missing")] == [None] * 3
    seen = error(put(manager, receipt, milk, 11, row), 409, "line_changed")["details"]["line"]
    assert seen == twelve == read(manager, receipt)["lines"][0]
    assert ok(put(clerk, receipt, milk, 11, twelve))["version"] == 3


def test_a_delete_may_arrive_before_its_put(world):
    manager, _, acme, milk, *_ = world
    receipt = started(manager, acme)
    line_id = str(uuid4())
    assert remove(manager, receipt, line_id).status_code == 204
    error(put(manager, receipt, milk, 5, line_id), 409, "line_deleted")
    assert read(manager, receipt)["lines"] == []


def test_restarting_a_receipt_makes_one(world, db, clock):
    manager, _, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk))
    first = started(manager, acme, order, supplier_document="A")
    assert started(manager, acme, order, receipt_id=first["id"], supplier_document="A") == first
    assert started(manager, acme, order, receipt_id=first["id"]) == first  # not sent: kept
    # a late start never changes the document: that is a request of its own
    assert started(manager, acme, order, receipt_id=first["id"], supplier_document="B") == first
    error(start(manager, acme, receipt_id=first["id"]), 409, "idempotency_conflict")
    assert db.scalar(select(func.count()).select_from(GoodsReceipt)) == 1
    assert len(audits(db, "goods_in.start")) == 1

    there = make_store(db, clock, code="OTHER")
    elsewhere = GoodsReceipt(
        id=uuid4(),
        store_id=there.id,
        supplier_id=UUID(acme["id"]),
        status="draft",
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    db.add(elsewhere)
    db.flush()
    error(start(manager, acme, receipt_id=elsewhere.id), 409, "idempotency_conflict")
    error(manager.get(f"{GOODS_IN}/{elsewhere.id}"), 404, "not_found")
    error(put(manager, {"id": elsewhere.id}, milk, 1), 404, "not_found")


def test_the_document_is_edited_on_its_own(world):
    manager, _, acme, milk, *_ = world
    receipt = started(manager, acme, supplier_document="A")

    def rename(document, version):
        body = {"supplier_document": document, "version": version}
        return manager.put(f"{GOODS_IN}/{receipt['id']}/document", json=body)

    ok(put(manager, receipt, milk, 1))  # counting goes on meanwhile
    named = ok(rename(" B ", receipt["version"]))
    assert (named["supplier_document"], named["version"]) == ("B", 2)
    assert ok(rename("B", receipt["version"])) == named  # sent again
    error(rename("C", receipt["version"]), 409, "receipt_changed")
    error(rename("x" * 61, 2), 422, "receipt_text_too_long")
    assert ok(rename(None, 2))["supplier_document"] is None
    ok(post(manager, receipt))
    assert ok(rename(None, 2))["status"] == "posted"
    error(rename("LATE", 3), 409, "receipt_posted")


def test_posting_twice_adds_stock_once(world, db):
    manager, store, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk, 3))
    receipt = started(manager, acme, order)
    counted = ok(put(manager, receipt, milk, 12))
    first = ok(post(manager, receipt))
    assert ok(post(manager, receipt)) == first
    assert balance(db, store, milk)[0] == 12
    assert fetch(manager, order)["lines"][0]["quantity_received"] == 12
    assert len(audits(db, "goods_in.post")) == 1
    # the line sent again finds what it asked for; every edit is refused
    assert ok(put(manager, receipt, milk, 12, counted["id"])) == first["receipt"]["lines"][0]
    error(put(manager, receipt, milk, 13, counted), 409, "receipt_posted")
    error(put(manager, receipt, milk, 1), 409, "receipt_posted")
    error(remove(manager, receipt, counted), 409, "receipt_posted")
    error(remove(manager, receipt, str(uuid4())), 409, "receipt_posted")
    error(manager.post(f"{GOODS_IN}/{receipt['id']}/cancel"), 409, "receipt_posted")
    assert started(manager, acme, order, receipt_id=receipt["id"])["status"] == "posted"


def test_cancelled_receipt_refuses_everything(world, db):
    manager, store, acme, milk, *_ = world
    receipt = started(manager, acme)
    row = ok(put(manager, receipt, milk, 12))
    cancelled = ok(manager.post(f"{GOODS_IN}/{receipt['id']}/cancel"))
    assert cancelled["status"] == "cancelled" and cancelled["number"] is None
    assert ok(manager.post(f"{GOODS_IN}/{receipt['id']}/cancel")) == cancelled
    error(put(manager, receipt, milk, 12, row["id"]), 409, "receipt_cancelled")
    error(remove(manager, receipt, row), 409, "receipt_cancelled")
    error(post(manager, receipt), 409, "receipt_cancelled")
    assert balance(db, store, milk) == (0, None)
    assert len(audits(db, "goods_in.cancel")) == 1


def test_posting_needs_lines_and_a_sent_order(world, db):
    manager, _, acme, milk, *_ = world
    error(post(manager, started(manager, acme)), 422, "receipt_empty")
    draft = create(manager, acme, line(milk))
    error(start(manager, acme, draft), 409, "order_not_open")
    order = ok(send(manager, draft))
    other = new_supplier(manager, code="BEST")
    error(start(manager, other, order), 409, "order_supplier_mismatch")
    receipt = started(manager, acme, order)
    ok(put(manager, receipt, milk, 5))
    ok(act(manager, order, "cancel"))
    error(post(manager, receipt), 409, "order_not_open")
    assert read(manager, receipt)["status"] == "draft"


def test_a_late_truck_for_an_order_closed_short(world, db):
    manager, store, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk, 3))
    first = started(manager, acme, order)
    ok(put(manager, first, milk, 12))
    ok(post(manager, first))
    closed = ok(act(manager, order, "close-short"))
    late = started(manager, acme, order)
    ok(put(manager, late, milk, 24))
    assert difference(ok(post(manager, late)), milk) == (36, 12, 24, 0, 0, 24)  # nobody waited
    after = fetch(manager, order)
    assert (after["status"], after["closed_short"]) == ("received", True)
    assert after["closed_at"] == closed["closed_at"]
    assert after["lines"][0]["quantity_received"] == 36
    assert balance(db, store, milk)[0] == 36


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"quantity": 0}, 422, "quantity_invalid"),
        ({"quantity": -1, "damaged_quantity": 5}, 422, "quantity_invalid"),
        ({"damaged_quantity": -1}, 422, "quantity_invalid"),
        ({"quantity": 10**12 + 1}, 422, "quantity_invalid"),
        ({"quantity": 1.5}, 422, "validation_failed"),
        ({"lot_code": "L1"}, 422, "lot_needs_expiry"),
        ({"lot_code": "x" * 61, "expiry_date": "2027-01-01"}, 422, "receipt_text_too_long"),
        ({"lot_code": "4111111111111111", "expiry_date": "2027-01-01"}, 422, "card_number"),
        ({"version": -1}, 422, "validation_failed"),
        ({"pack_size": 0}, 422, "pack_size_invalid"),
        ({"pack_cost_minor": -1}, 422, "pack_cost_invalid"),
        ({"product_id": str(uuid4())}, 404, "not_found"),
    ],
)
def test_line_input_is_checked(world, change, status, code):
    manager, _, acme, milk, *_ = world
    receipt = started(manager, acme)
    sent = {"product_id": str(milk.id), "quantity": 1, "version": 0} | change
    response = manager.put(f"{GOODS_IN}/{receipt['id']}/lines/{uuid4()}", json=sent)
    assert response.status_code == status, response.text
    if code != "validation_failed":
        error(response, status, code)
    assert read(manager, receipt)["lines"] == []


def test_document_is_checked(world):
    manager, _, acme, *_ = world
    error(start(manager, acme, supplier_document="x" * 61), 422, "receipt_text_too_long")
    error(start(manager, acme, supplier_document="4111 1111 1111 1111"), 422, "card_number")


def test_a_receipt_has_a_line_limit(world, monkeypatch):
    manager, _, acme, milk, *_ = world
    monkeypatch.setattr(receipts, "LINES_MAX", 1)
    receipt = started(manager, acme)
    first = ok(put(manager, receipt, milk, 1))
    error(put(manager, receipt, milk, 1), 422, "receipt_too_many_lines")
    ok(put(manager, receipt, milk, 2, first))


def test_clerk_never_sees_or_sets_costs(world, db, clock, client_as):
    manager, store, acme, milk, rice, _, eggs = world
    clerk = client_as("stock_clerk")
    order = sent_order(manager, acme, line(milk, 3), line(rice))
    receipt = started(clerk, acme, order)
    mine = ok(put(clerk, receipt, milk, 30))
    hidden = ("pack_cost_minor", "cost_source", "cost_missing")
    assert [mine[k] for k in hidden] == [None] * 3
    for cost in (600, None):
        error(put(clerk, receipt, milk, 30, pack_cost_minor=cost), 403, "forbidden")
    # neither answer says whether a cost is known: milk's is, rice's is not
    for product in (milk, rice):
        error(put(clerk, receipt, product, 30, pack_size=7), 403, "forbidden")
    ok(put(clerk, receipt, eggs, 30, pack_size=30))  # nobody listed one
    seen = read(manager, receipt)["lines"][0]
    assert (seen["pack_cost_minor"], seen["cost_source"]) == (600, "order")

    # a manager corrects the cost, and the pack it is for; the clerk's phone sends its line again
    priced = ok(put(manager, receipt, milk, 30, mine, pack_size=24, pack_cost_minor=1440))
    assert len(audits(db, "goods_in.cost_typed")) == 1
    assert "1440" not in without_ids(audits(db, "goods_in.cost_typed")[0].after)
    for on, extra in (
        (mine["id"], {}),
        (mine, {"pack_size": 12}),
        (priced, {"damaged_quantity": 2}),
    ):
        again = ok(put(clerk, receipt, milk, 30, on, **extra))
        assert [again[k] for k in hidden] == [None] * 3
        kept = read(manager, receipt)["lines"][0]
        assert (kept["pack_size"], kept["pack_cost_minor"]) == (24, 1440), extra
        assert kept["cost_source"] == "typed"

    answer = ok(post(clerk, receipt))
    listed = ok(clerk.get(GOODS_IN))
    differences = ok(clerk.get(f"{GOODS_IN}/{receipt['id']}/differences"))
    for shown in (answer, listed, differences, read(clerk, receipt)):
        assert "1440" not in without_ids(shown) and "60000000" not in without_ids(shown)
    assert balance(db, store, milk) == (30, 60 * MICRO)


def test_a_manager_clearing_a_cost_makes_it_unknown(world, db, client_as):
    manager, store, acme, milk, *_ = world
    receipt = started(manager, acme)
    row = ok(put(manager, receipt, milk, 5, pack_cost_minor=None))
    assert (row["cost_source"], row["cost_missing"]) == ("typed", True)
    ok(put(client_as("stock_clerk"), receipt, milk, 6, row))
    assert read(manager, receipt)["lines"][0]["pack_cost_minor"] is None
    resized = ok(put(manager, receipt, milk, 5, pack_size=6))  # the cost was for 12
    assert (resized["pack_size"], resized["pack_cost_minor"]) == (6, None)
    ok(post(manager, receipt))
    assert balance(db, store, milk) == (11, None)
    assert db.get(SupplierProduct, (UUID(acme["id"]), milk.id)).pack_cost_minor == 600


def test_cost_comes_from_the_order_else_the_supplier(world):
    manager, _, acme, milk, rice, yog, eggs = world
    order = sent_order(manager, acme, line(milk), line(rice))
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=720)
    put_product(manager, acme, rice, pack_size=1000, pack_cost_minor=150)
    receipt = started(manager, acme, order)

    def cost(product, **extra):
        row = ok(put(manager, receipt, product, 1, **extra))
        return row["pack_size"], row["pack_cost_minor"], row["cost_source"]

    assert cost(milk) == (12, 600, "order")
    assert cost(rice) == (1000, 150, "supplier")  # unknown on the order
    assert cost(yog) == (10, 500, "supplier")  # an extra
    assert cost(eggs) == (1, None, None)
    assert cost(milk, pack_cost_minor=600) == (12, 600, "order")  # sent back as shown
    assert cost(milk, pack_cost_minor=601) == (12, 601, "typed")
    assert cost(eggs, pack_size=30, pack_cost_minor=0) == (30, 0, "typed")
    error(put(manager, receipt, eggs, 1, pack_cost_minor=450), 422, "pack_size_required")


def test_a_cost_without_a_pack_size_is_for_the_lines_pack(world, client_as):
    manager, _, acme, milk, _, _, eggs = world
    receipt = started(manager, acme)
    row = ok(put(client_as("stock_clerk"), receipt, eggs, 30, pack_size=30))
    row = ok(put(manager, receipt, eggs, 30, row, pack_cost_minor=450))
    assert (row["pack_size"], row["pack_cost_minor"], row["cost_source"]) == (30, 450, "typed")
    # the supplier has changed its pack since the line was saved
    row = ok(put(manager, receipt, milk, 12))
    put_product(manager, acme, milk, pack_size=24, pack_cost_minor=1200)
    row = ok(put(manager, receipt, milk, 12, row, pack_cost_minor=630))
    assert (row["pack_size"], row["pack_cost_minor"]) == (12, 630)


def test_a_typed_cost_needs_a_pack_size_somebody_named(world, client_as):
    """A line of an unlisted product starts with a pack of 1 that nobody chose."""
    manager, _, acme, milk, _, _, eggs = world
    receipt = started(manager, acme)
    row = ok(put(client_as("stock_clerk"), receipt, eggs, 30))
    assert (row["pack_size"], row["cost_source"]) == (1, None)
    error(put(manager, receipt, eggs, 30, row, pack_cost_minor=450), 422, "pack_size_required")
    put_product(manager, acme, eggs, pack_size=30)  # listed since, but the line shows 1
    error(put(manager, receipt, eggs, 30, row, pack_cost_minor=450), 422, "pack_size_required")
    row = ok(put(manager, receipt, eggs, 30, row, pack_size=1, pack_cost_minor=15))
    assert (row["pack_size"], row["pack_cost_minor"]) == (1, 15)
    row = ok(put(manager, receipt, eggs, 30, row, pack_cost_minor=16))
    assert (row["pack_size"], row["pack_cost_minor"]) == (1, 16)


def test_typing_the_inherited_cost_back_undoes_a_typed_one(world, db, client_as):
    manager, _, acme, milk, _, _, eggs = world
    receipt = started(manager, acme)
    row = ok(put(manager, receipt, milk, 12, pack_cost_minor=700))
    row = ok(put(manager, receipt, milk, 12, row, pack_cost_minor=600))
    assert row["cost_source"] == "supplier"
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=650)
    ok(put(client_as("stock_clerk"), receipt, milk, 13, row))
    assert read(manager, receipt)["lines"][0]["pack_cost_minor"] == 650
    # nothing is known about eggs: clearing the typed cost leaves nothing typed
    row = ok(put(manager, receipt, eggs, 6, pack_size=6, pack_cost_minor=90))
    row = ok(put(manager, receipt, eggs, 6, row, pack_cost_minor=None))
    assert (row["cost_source"], row["cost_missing"]) == (None, True)


def test_the_last_cost_for_the_suppliers_pack_wins(world, db):
    manager, _, acme, milk, *_ = world
    receipt = started(manager, acme)
    ok(put(manager, receipt, milk, 12, pack_cost_minor=610))
    ok(put(manager, receipt, milk, 12, pack_cost_minor=620))
    ok(put(manager, receipt, milk, 24, pack_size=24, pack_cost_minor=1300))
    ok(post(manager, receipt))
    db.expire_all()
    assert db.get(SupplierProduct, (UUID(acme["id"]), milk.id)).pack_cost_minor == 620


def test_only_a_typed_cost_becomes_the_suppliers(world, db, client_as):
    manager, _, acme, milk, _, yog, eggs = world
    order = sent_order(manager, acme, line(milk), line(yog))
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=720)  # newer than the order
    changes = len(audits(db, "supplier_product.updated"))
    receipt = started(manager, acme, order)
    ok(put(manager, receipt, milk, 24))
    typed = ok(put(manager, receipt, yog, 20, expiry_date="2027-01-05", pack_cost_minor=550))
    ok(put(manager, receipt, yog, 0, damaged_quantity=1))  # says nothing about the cost
    ok(put(manager, receipt, eggs, 30, pack_size=30, pack_cost_minor=450))  # not listed
    assert typed["cost_source"] == "typed"
    supplier = UUID(acme["id"])
    assert db.get(SupplierProduct, (supplier, yog.id)).pack_cost_minor == 500
    ok(post(client_as("stock_clerk"), receipt))
    db.expire_all()
    assert db.get(SupplierProduct, (supplier, milk.id)).pack_cost_minor == 720
    assert db.get(SupplierProduct, (supplier, yog.id)).pack_cost_minor == 550
    assert db.get(SupplierProduct, (supplier, eggs.id)) is None
    (entry,) = audits(db, "supplier_product.updated")[changes:]
    assert (entry.before["pack_cost_minor"], entry.after["pack_cost_minor"]) == (500, 550)


def test_a_typed_cost_for_another_pack_size_is_not_the_suppliers(world, db):
    manager, store, acme, milk, *_ = world
    receipt = started(manager, acme)
    ok(put(manager, receipt, milk, 24, pack_size=24, pack_cost_minor=1300))
    ok(post(manager, receipt))
    db.expire_all()
    row = db.get(SupplierProduct, (UUID(acme["id"]), milk.id))
    assert (row.pack_size, row.pack_cost_minor) == (12, 600)
    assert balance(db, store, milk) == (24, 54_166_667)


def test_no_order_needs_permission(world, db, clock, client_as):
    manager, store, acme, milk, *_ = world
    clerk = client_as("stock_clerk")
    refused = error(start(clerk, acme), 403, "forbidden")
    assert refused["details"]["missing"] == ["goods_in.no_order"]
    receipt = started(manager, acme)
    ok(put(clerk, receipt, milk, 5))  # any receiver may continue any draft
    answer = ok(post(clerk, receipt))
    assert difference(answer, milk) == (0, 0, 5, 0, 0, 0)  # nothing to compare with
    assert answer["differences"][0]["not_ordered"] is False
    error(client_as("cashier").get(GOODS_IN), 403, "forbidden")
    allowed = buyer_with(
        db, clock, store, client_as, Permission.GOODS_IN_RECEIVE, Permission.GOODS_IN_NO_ORDER
    )
    started(allowed, acme)


def test_inactive_supplier_and_discontinued_product(world):
    manager, _, acme, milk, *_ = world
    order = sent_order(manager, acme, line(milk))
    gone = manager.patch(f"/api/products/{milk.id}", json={"status": "discontinued"})
    assert gone.status_code == 200, gone.text
    inactive = {"code": "ACME", "name": "ACME Ltd", "active": False}
    assert manager.put(f"/api/suppliers/{acme['id']}", json=inactive).status_code == 200
    error(start(manager, acme), 409, "supplier_inactive")
    receipt = started(manager, acme, order)
    ok(put(manager, receipt, milk, 24))
    ok(post(manager, receipt))


def test_drafts_come_first_and_name_who_worked_on_them(world, clock, client_as):
    manager, _, acme, milk, *_ = world
    made = []
    for _ in range(5):
        made.append(started(manager, acme))
        clock.advance(timedelta(minutes=1))
    for i in (1, 4):
        ok(put(manager, made[i], milk, 1))
        ok(post(manager, made[i]))
    ok(put(client_as("stock_clerk"), made[0], milk, 1))
    wanted = [made[i]["id"] for i in (3, 2, 0, 4, 1)]
    listed, cursor = [], None
    while True:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = ok(manager.get(GOODS_IN, params=params))
        listed += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert [r["id"] for r in listed] == wanted
    assert listed[2]["line_count"] == 1
    assert read(manager, made[0])["updated_by_id"] != read(manager, made[0])["created_by_id"]
    assert listed[2]["created_by_name"] == listed[2]["updated_by_name"] == "Test User"
    drafts = ok(manager.get(GOODS_IN, params={"status": "draft"}))["items"]
    assert [r["id"] for r in drafts] == wanted[:3]
    params = {"supplier_id": str(uuid4())}
    assert ok(manager.get(GOODS_IN, params=params))["items"] == []
    for bad in ("no", "d", "x" + "a" * 20):
        error(manager.get(GOODS_IN, params={"cursor": bad}), 422, "invalid_cursor")


def test_a_received_product_keeps_its_unit_type(world):
    manager, _, acme, *_, eggs = world
    ok(put(manager, started(manager, acme), eggs, 5))
    patched = manager.patch(f"/api/products/{eggs.id}", json={"unit_type": "weight"})
    error(patched, 409, "unit_type_in_use")


# ---- on the app's own sessions ----------------------------------------------------------------


def test_receiving_works_on_the_apps_own_sessions(
    committed,  # noqa: F811
    owner_engine,
    settings,
    clock,
):
    """Nothing overridden: every request commits and closes its own session."""
    with Session(owner_engine) as s:
        store = s.get(Store, committed["store"])
        manager = make_user(s, clock, store).username
        clerk = make_user(s, clock, store, role_code="stock_clerk").username
        s.commit()
        ids = committed["products"]
    supplier = {"id": str(committed["supplier"])}

    def put_id(client, receipt, product_id, quantity, line_id=None, version=0, **extra):
        sent = {"product_id": str(product_id), "quantity": quantity, "version": version} | extra
        path = f"{GOODS_IN}/{receipt['id']}/lines/{line_id or uuid4()}"
        return client.put(path, json=sent)

    app = create_app(settings, clock=clock)
    with TestClient(app) as boss, TestClient(app) as phone:
        login(boss, manager)
        login(phone, clerk)
        order = create(boss, supplier, {"product_id": str(ids[0]), "packs": 2})
        order = ok(send(boss, order))
        receipt = started(phone, supplier, order)
        assert started(phone, supplier, order, receipt_id=receipt["id"]) == receipt
        first = ok(put_id(phone, receipt, ids[0], 6, expiry_date="2027-01-01", lot_code="A"))
        body = {"expiry_date": "2027-01-01", "lot_code": "A"}
        assert ok(put_id(phone, receipt, ids[0], 6, first["id"], **body)) == first
        ok(put_id(boss, receipt, ids[0], 6, first["id"], 1, pack_cost_minor=300, **body))
        late = put_id(phone, receipt, ids[0], 7, first["id"], 1, **body)
        shown = error(late, 409, "line_changed")["details"]["line"]
        assert (shown["version"], shown["pack_cost_minor"]) == (2, None)
        extra = ok(put_id(phone, receipt, ids[1], 1))
        assert extra["not_ordered"] is True
        gone = remove(phone, receipt, extra)
        assert gone.status_code == 204 and gone.content == b""
        error(put_id(phone, receipt, ids[1], 1, extra["id"]), 409, "line_deleted")
        compared = ok(phone.get(f"{GOODS_IN}/{receipt['id']}/differences"))["items"]
        assert [(d["received_now"], d["short"]) for d in compared] == [(6, 6)]
        assert ok(phone.get(GOODS_IN))["items"][0]["line_count"] == 1
        answer = ok(post(phone, receipt))
        assert answer["receipt"]["number"] == "GR-000001"
        assert ok(post(phone, receipt)) == answer
        assert read(phone, receipt) == answer["receipt"]
        assert fetch(boss, order)["status"] == "partly_received"
        dropped = started(phone, supplier, order)
        assert ok(phone.post(f"{GOODS_IN}/{dropped['id']}/cancel"))["status"] == "cancelled"
    with Session(owner_engine) as s:
        assert s.get(StockBalance, (committed["store"], ids[0])).quantity == 6
        assert s.get(SupplierProduct, (committed["supplier"], ids[0])).pack_cost_minor == 300
        row = s.get(GoodsReceiptLine, UUID(first["id"]))
        assert row.movement_id is not None and row.batch_id is not None


def test_posting_names_the_lines_that_were_seen(world, db):  # noqa: F811
    manager, store, acme, milk, rice, *_ = world
    receipt = started(manager, acme)
    first = ok(put(manager, receipt, milk, 12))
    ok(put(manager, receipt, rice, 5000))
    both = seen_lines(read(manager, receipt))
    one, two = both
    for seen in (
        [],
        [one],  # one was added meanwhile
        [one, {"id": str(uuid4()), "version": 1}],
        [*both, {"id": str(uuid4()), "version": 1}],  # one was removed
        [one, two | {"version": 2}],  # another version
    ):
        error(post(manager, receipt, seen), 409, "receipt_lines_changed")
    ok(put(manager, receipt, milk, 24, first))
    error(post(manager, receipt, both), 409, "receipt_lines_changed")
    assert read(manager, receipt)["status"] == "draft" and balance(db, store, milk)[0] == 0
    posted = ok(post(manager, receipt, list(reversed(seen_lines(read(manager, receipt))))))
    assert balance(db, store, milk)[0] == 24
    # sent again it answers the same, whatever lines it names
    assert ok(post(manager, receipt, both)) == ok(post(manager, receipt, [])) == posted
    path = f"{GOODS_IN}/{receipt['id']}/post"
    assert manager.post(path).status_code == 422
    empty = started(manager, acme)
    error(post(manager, empty, []), 422, "receipt_empty")
    error(post(manager, empty, both), 409, "receipt_lines_changed")
