"""Purchase orders: drafts, sending, cancelling, numbering, what is on order and the message."""

import threading
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from conftest import login
from factories import (
    assert_purged,
    make_product,
    make_store,
    make_user,
    purge_store,
    system_ctx,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_suppliers import audits, error, new_supplier, put_product
from test_supply_import import full_ctx

from supermarket.app import create_app
from supermarket.auth import service as auth
from supermarket.auth.permissions import Permission
from supermarket.catalogue import import_writer
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.importer import import_products
from supermarket.core.errors import DomainError, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.purchasing import orders
from supermarket.purchasing.order_models import PurchaseOrder, PurchaseOrderLine
from supermarket.stores.models import Store, StoreCounter
from supermarket.suppliers import service as suppliers

ORDERS = "/api/purchase-orders"


@pytest.fixture
def world(db, clock, client_as):
    """A manager; MILK (ACME sells it, 12 for 6.00), RICE by weight (ACME, 5 kg, cost
    unknown) and EGGS, which ACME does not list."""
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    milk = make_product(db, clock, store, sku="MILK-1", name={"en": "Milk", "ar": "حليب"})
    rice = make_product(db, clock, store, sku="RICE-1", name={"en": "Rice"}, unit_type="weight")
    eggs = make_product(db, clock, store, sku="EGGS-1", name={"en": "Eggs"})
    acme = new_supplier(manager, lead_time_days=3)
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=600, supplier_sku="AC-MILK")
    put_product(manager, acme, rice, pack_size=5000)
    return manager, store, acme, milk, rice, eggs


def line(product, packs=2, **extra):
    return {"product_id": str(product.id), "packs": packs} | extra


def body(supplier, *lines, **extra):
    return {
        "supplier_id": supplier["id"],
        "lines": list(lines),
        "idempotency_key": str(uuid4()),
    } | extra


def create(client, supplier, *lines, **extra):
    response = client.post(ORDERS, json=body(supplier, *lines, **extra))
    assert response.status_code == 201, response.text
    made = response.json()
    assert made.pop("replayed_at") is None
    return made


def replace(client, order, *lines, **extra):
    sent = {
        "supplier_id": order["supplier_id"],
        "lines": list(lines),
        "expected_updated_at": order["updated_at"],
    } | extra
    return client.put(f"{ORDERS}/{order['id']}", json=sent)


def act(client, order, action, **sent):
    """Cancelling and closing name the version they are for: the newest one, unless given."""
    if action in ("cancel", "close-short") and not sent:
        sent = {"expected_updated_at": fetch(client, order)["updated_at"]}
    return client.post(f"{ORDERS}/{order['id']}/{action}", json=sent or None)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def send(client, order):
    return act(client, order, "send", expected_updated_at=order["updated_at"])


def fetch(client, order):
    return ok(client.get(f"{ORDERS}/{order['id']}"))


def buyer_with(db, clock, store, client_as, *permissions):
    ctx = system_ctx(db, clock, store.id)
    auth.set_role_permissions(ctx, "stock_clerk", [str(p) for p in permissions])
    return client_as("stock_clerk")


def receive(db, clock, store, order, quantities):
    """What goods-in (Task 7) does to an order: lock it, add what arrived, refresh."""
    ctx = system_ctx(db, clock, store.id)
    locked = orders.lock_order(ctx, UUID(order["id"]))
    for row in locked.lines:
        row.quantity_received += quantities.get(row.product_id, 0)
    orders.refresh_status(locked, clock.now())
    db.flush()


def test_order_lifecycle(world, db, clock):
    manager, store, acme, milk, rice, eggs = world
    created = create(
        manager,
        acme,
        line(milk, 3),
        line(rice, 2),
        line(eggs, 1, pack_size=30, pack_cost_minor=450),
        notes="  ring the bell  ",
    )
    assert created["number"] == "PO-000001" and created["status"] == "draft"
    assert created["notes"] == "ring the bell" and created["expected_date"] is None
    first, second, third = created["lines"]
    assert (first["sku"], first["supplier_sku"], first["pack_size"]) == ("MILK-1", "AC-MILK", 12)
    assert (first["pack_cost_minor"], first["quantity"], first["quantity_received"]) == (600, 36, 0)
    assert (second["pack_size"], second["pack_cost_minor"], second["quantity"]) == (
        5000,
        None,
        10000,
    )
    assert (third["supplier_sku"], third["pack_cost_minor"]) == (None, 450)
    assert created["total_cost_minor"] is None  # rice's cost is unknown

    # the line is a snapshot: a later change of the supplier's product does not move it
    put_product(manager, acme, milk, pack_size=24, pack_cost_minor=999, supplier_sku="NEW")
    assert fetch(manager, created)["lines"][0] == first

    sent = ok(send(manager, created))
    assert sent["status"] == "sent" and sent["sent_at"] is not None
    assert sent["expected_date"] == "2026-12-21"  # the 18th and three days of lead time
    error(send(manager, sent), 409, "order_not_draft")
    error(act(manager, sent, "close-short"), 409, "order_not_partly_received")

    receive(db, clock, store, sent, {milk.id: 36, rice.id: 100})
    partly = fetch(manager, sent)
    assert partly["status"] == "partly_received" and partly["closed_at"] is None
    closed = ok(act(manager, partly, "close-short"))
    assert closed["status"] == "received" and closed["closed_short"] is True
    assert closed["closed_at"] is not None
    error(act(manager, closed, "close-short"), 409, "order_not_partly_received")
    receive(db, clock, store, closed, {})  # a later refresh never reopens a closed order
    assert fetch(manager, closed)["status"] == "received"

    for action in ("purchase_order.created", "purchase_order.sent", "purchase_order.closed_short"):
        assert len(audits(db, action)) == 1, action
    assert "ring the bell" not in str(audits(db, "purchase_order.created")[0].after)


def test_refresh_status_follows_the_lines(world, db, clock):
    manager, store, acme, milk, _, eggs = world
    order = ok(send(manager, create(manager, acme, line(milk, 1), line(eggs, 1, pack_size=6))))
    receive(db, clock, store, order, {milk.id: 12})
    assert fetch(manager, order)["status"] == "partly_received"
    receive(db, clock, store, order, {eggs.id: 7})  # more than ordered still counts
    full = fetch(manager, order)
    assert full["status"] == "received" and full["closed_short"] is False
    assert full["closed_at"] is not None
    receive(db, clock, store, order, {milk.id: -12, eggs.id: -7})  # a delivery correction
    again = fetch(manager, order)
    assert again["status"] == "sent" and again["closed_at"] is None


def test_only_drafts_can_be_edited(world, db, clock):
    manager, store, acme, milk, rice, eggs = world
    order = create(manager, acme, line(milk), line(rice))
    first_id = order["lines"][0]["id"]
    clock.advance(timedelta(minutes=1))
    edited = ok(
        replace(manager, order, line(eggs, 4, pack_size=6), line(milk, 5), notes="second try")
    )
    assert [(x["sku"], x["packs"]) for x in edited["lines"]] == [("EGGS-1", 4), ("MILK-1", 5)]
    assert edited["lines"][1]["id"] == first_id and edited["number"] == order["number"]
    assert edited["notes"] == "second try" and edited["updated_at"] != order["updated_at"]
    assert len(audits(db, "purchase_order.updated")) == 1

    sent = ok(send(manager, edited))
    error(replace(manager, sent, line(milk)), 409, "order_not_draft")
    error(replace(manager, sent | {"id": str(uuid4())}, line(milk)), 404, "not_found")


def test_stale_edit_refused(world, clock):
    manager, _, acme, milk, rice, _ = world
    order = create(manager, acme, line(milk))
    clock.advance(timedelta(minutes=1))
    ok(replace(manager, order, line(milk, 7)))
    error(replace(manager, order, line(rice)), 409, "order_changed")
    assert [(x["sku"], x["packs"]) for x in fetch(manager, order)["lines"]] == [("MILK-1", 7)]


def test_cancel_refused_once_received(world, db, clock):
    manager, store, acme, milk, *_ = world
    draft = create(manager, acme, line(milk))
    cancelled = ok(act(manager, draft, "cancel"))
    assert cancelled["status"] == "cancelled" and cancelled["cancelled_at"] is not None
    error(act(manager, cancelled, "cancel"), 409, "order_not_open")
    error(send(manager, cancelled), 409, "order_not_draft")

    sent = ok(send(manager, create(manager, acme, line(milk))))
    assert ok(act(manager, sent, "cancel"))["status"] == "cancelled"

    received = ok(send(manager, create(manager, acme, line(milk))))
    receive(db, clock, store, received, {milk.id: 1})
    error(act(manager, received, "cancel"), 409, "order_has_receipts")
    receive(db, clock, store, received, {milk.id: 23})
    error(act(manager, received, "cancel"), 409, "order_has_receipts")
    assert len(audits(db, "purchase_order.cancelled")) == 2


def test_cancel_and_close_short_are_for_the_version_that_was_read(world, db, clock):
    manager, store, acme, milk, *_ = world

    def refused(order, action, code="order_changed"):
        stale = act(manager, order, action, expected_updated_at=order["updated_at"])
        error(stale, 409, code)

    draft = create(manager, acme, line(milk))
    clock.advance(timedelta(minutes=1))
    edited = ok(replace(manager, draft, line(milk, 5)))
    refused(draft, "cancel")
    clock.advance(timedelta(minutes=1))
    sent = ok(send(manager, edited))
    refused(edited, "cancel")  # a draft when it was read, and the supplier has it now
    assert fetch(manager, draft)["status"] == "sent"

    clock.advance(timedelta(minutes=1))
    receive(db, clock, store, sent, {milk.id: 12})
    partly = fetch(manager, sent)
    refused(sent, "cancel", "order_has_receipts")
    clock.advance(timedelta(minutes=1))
    receive(db, clock, store, sent, {milk.id: 12})  # still partly received, but more came
    refused(partly, "close-short")
    now = fetch(manager, sent)
    closed = act(manager, now, "close-short", expected_updated_at=now["updated_at"])
    assert ok(closed)["closed_short"] is True
    error(manager.post(f"{ORDERS}/{draft['id']}/cancel", json={}), 422, "invalid_request")


def test_on_order_counts_open_orders_only(world, db, clock):
    manager, store, acme, milk, rice, eggs = world

    def on_order():
        return orders.on_order(db, store.id, [milk.id, rice.id, eggs.id])

    sent = ok(send(manager, create(manager, acme, line(milk, 2))))  # 24
    partly = ok(send(manager, create(manager, acme, line(milk, 1), line(rice, 1))))
    receive(db, clock, store, partly, {milk.id: 100})  # over: never negative
    create(manager, acme, line(eggs, 1, pack_size=6))  # a draft is not on order
    ok(act(manager, create(manager, acme, line(milk, 9)), "cancel"))
    closed = ok(send(manager, create(manager, acme, line(milk, 4))))
    receive(db, clock, store, closed, {milk.id: 1})
    ok(act(manager, closed, "close-short"))

    assert on_order() == {milk.id: 24, rice.id: 5000}
    receive(db, clock, store, sent, {milk.id: 4})
    assert on_order() == {milk.id: 20, rice.id: 5000}
    assert orders.on_order(db, store.id, []) == {}
    assert orders.on_order(db, uuid4(), [milk.id]) == {}


def test_an_order_total_stays_exact_in_a_browser(world, db):
    """The known line costs never add up to more than a JSON number holds exactly."""
    manager, store, acme, milk, rice, eggs = world
    big = line(milk, 100_000, pack_size=1_000_000, pack_cost_minor=10**10)  # 10^15
    order = create(manager, acme, big, line(rice))  # an unknown cost beside it changes nothing
    assert order["lines"][0]["quantity"] == 10**11 and order["total_cost_minor"] is None
    assert ok(send(manager, order))
    assert orders.on_order(db, store.id, [milk.id])[milk.id] == 10**11

    fits = line(milk, 2**12, pack_cost_minor=10**12)  # 4.1 * 10^15
    rest = line(eggs, 1, pack_size=1, pack_cost_minor=10**12)
    nearly = create(manager, acme, fits, rest)
    over = line(milk, 9008, pack_cost_minor=10**12)
    assert 9008 * 10**12 > MAX_AMOUNT_MINOR > (2**12 + 1) * 10**12
    for response in (
        manager.post(ORDERS, json=body(acme, over)),
        manager.post(ORDERS, json=body(acme, over, line(rice))),
        replace(manager, nearly, over),
    ):
        refused = error(response, 422, "order_total_too_large")
        assert not refused.get("details") and "000" not in refused["message"]
    assert fetch(manager, nearly) == nearly

    top = line(milk, 69431, pack_cost_minor=6361 * 20394401)  # exactly the largest amount
    assert create(manager, acme, top)["total_cost_minor"] == MAX_AMOUNT_MINOR
    one_more = line(eggs, 1, pack_size=1, pack_cost_minor=1)
    error(manager.post(ORDERS, json=body(acme, top, one_more)), 422, "order_total_too_large")

    # a copy takes today's prices, which may no longer fit
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=10**12)
    source = create(manager, acme, line(milk, 9008, pack_cost_minor=1))
    copied = act(manager, source, "copy", idempotency_key=str(uuid4()))
    error(copied, 422, "order_total_too_large")


def test_an_order_has_a_line_limit(world, db, clock, monkeypatch):
    _, store, acme, milk, rice, _ = world
    monkeypatch.setattr(orders, "LINES_MAX", 1)
    ctx = system_ctx(db, clock, store.id)
    lines = [orders.OrderLineIn(product_id=p.id, packs=1) for p in (milk, rice)]
    with pytest.raises(ValidationFailed) as refused:
        orders.create_order(ctx, UUID(acme["id"]), lines, uuid4())
    assert refused.value.code == "order_too_many_lines"


def test_a_draft_changed_by_someone_else_is_not_sent(world, clock):
    manager, _, acme, milk, *_ = world
    order = create(manager, acme, line(milk))
    clock.advance(timedelta(minutes=1))
    edited = ok(replace(manager, order, line(milk, 40)))
    error(send(manager, order), 409, "order_changed")
    assert fetch(manager, order)["status"] == "draft"
    assert ok(send(manager, edited))["status"] == "sent"


def test_order_text_has_no_costs(world, db, clock):
    manager, store, acme, milk, rice, eggs = world
    order = create(
        manager,
        acme,
        line(milk, 3),
        line(rice, 2),
        line(eggs, 1, pack_size=30, pack_cost_minor=45099),
        notes="internal: haggle",
    )
    draft = ok(manager.get(f"{ORDERS}/{order['id']}/text"))["text"]
    assert draft == (
        "Main Store\nPurchase order PO-000001\n\n"
        "AC-MILK – Milk – 3 × 12\nRice – 2 × 5.000 kg\nEggs – 1 × 30\n"
    )
    ok(send(manager, order))
    message = ok(manager.get(f"{ORDERS}/{order['id']}/text"))["text"]
    assert "Expected: 2026-12-21" in message
    for private in ("600", "6.00", "45099", "450.99", "haggle"):
        assert private not in message

    db.get(Store, store.id).default_locale = "ar"
    arabic = orders.order_text(db.get(PurchaseOrder, UUID(order["id"])), "ar")
    assert "أمر شراء PO-000001" in arabic and "التاريخ المتوقع: 2026-12-21" in arabic
    assert "AC-MILK – حليب – 3 × 12" in arabic and "Rice" in arabic
    read = ok(manager.get(f"{ORDERS}/{order['id']}/text"))
    assert read["text"] == arabic
    assert read["updated_at"] == fetch(manager, order)["updated_at"]  # of which version it is


def test_replayed_create_makes_one_order(world, db, clock):
    manager, _, acme, milk, *_ = world
    sent = body(acme, line(milk), notes="once")
    first = manager.post(ORDERS, json=sent)
    again = manager.post(ORDERS, json=sent)
    assert first.status_code == 201 and again.status_code == 201, again.text
    assert first.json()["replayed_at"] is None
    assert again.json() == first.json() | {"replayed_at": first.json()["created_at"]}
    # still the same order after it moved on, and after the supplier stopped
    ok(send(manager, first.json()))
    manager.put(f"/api/suppliers/{acme['id']}", json={"code": "ACME", "name": "A", "active": False})
    assert manager.post(ORDERS, json=sent).json()["id"] == first.json()["id"]
    error(manager.post(ORDERS, json=sent | {"notes": "twice"}), 409, "idempotency_conflict")
    assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 1
    assert len(audits(db, "purchase_order.created")) == 1


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"packs": 0}, 422, "packs_invalid"),
        ({"packs": 100_001}, 422, "packs_invalid"),
        ({"pack_size": 0}, 422, "pack_size_invalid"),
        ({"pack_cost_minor": -1}, 422, "pack_cost_invalid"),
        ({"supplier_sku": "4111111111111111"}, 422, "card_number"),
        ({"product_id": str(uuid4())}, 404, "not_found"),
    ],
)
def test_line_input_is_checked(world, db, change, status, code):
    manager, _, acme, milk, *_ = world
    error(manager.post(ORDERS, json=body(acme, line(milk) | change)), status, code)
    assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 0
    assert create(manager, acme)["number"] == "PO-000001"  # nothing was numbered


def test_order_input_is_checked(world):
    manager, _, acme, milk, _, eggs = world
    error(manager.post(ORDERS, json=body(acme, line(eggs))), 422, "pack_size_required")
    error(
        manager.post(ORDERS, json=body(acme, line(milk), line(milk))), 422, "duplicate_order_line"
    )
    error(manager.post(ORDERS, json=body(acme, notes="card 4111111111111111")), 422, "card_number")
    error(manager.post(ORDERS, json=body(acme, notes="n" * 1001)), 422, "order_notes_too_long")
    error(manager.post(ORDERS, json=body({"id": str(uuid4())})), 404, "not_found")
    empty = create(manager, acme)
    assert empty["total_cost_minor"] == 0
    error(send(manager, empty), 422, "order_empty")


def test_inactive_suppliers_and_discontinued_products(world, db, clock):
    manager, store, acme, milk, rice, _ = world
    draft = create(manager, acme, line(milk))
    ctx = system_ctx(db, clock, store.id)
    catalogue.update_product(ctx, milk.id, catalogue.ProductPatch(status="discontinued"))
    error(manager.post(ORDERS, json=body(acme, line(milk))), 409, "product_discontinued")
    assert fetch(manager, draft)["lines"][0]["discontinued"] is True
    kept = ok(replace(manager, draft, line(milk, 3), line(rice)))  # already on it: stays
    other = create(manager, acme, line(rice))
    error(replace(manager, other, line(milk)), 409, "product_discontinued")
    assert ok(send(manager, kept))["status"] == "sent"

    manager.put(f"/api/suppliers/{acme['id']}", json={"code": "ACME", "name": "A", "active": False})
    error(manager.post(ORDERS, json=body(acme, line(rice))), 409, "supplier_inactive")
    error(send(manager, other), 409, "supplier_inactive")
    ok(replace(manager, other, line(rice, 3)))  # the draft can still be edited
    error(act(manager, other, "copy", idempotency_key=str(uuid4())), 409, "supplier_inactive")


def test_copy_order(world, db, clock):
    manager, store, acme, milk, rice, eggs = world
    source = create(
        manager,
        acme,
        line(milk, 3),
        line(rice, 2),
        line(eggs, 1, pack_size=30, pack_cost_minor=450, supplier_sku="EG"),
        notes="weekly",
    )
    put_product(manager, acme, milk, pack_size=12, pack_cost_minor=700, supplier_sku="AC-2")
    ctx = system_ctx(db, clock, store.id)
    catalogue.update_product(ctx, rice.id, catalogue.ProductPatch(status="discontinued"))
    ok(act(manager, source, "cancel"))

    key = str(uuid4())
    response = act(manager, source, "copy", idempotency_key=key)
    assert response.status_code == 201, response.text
    copy = response.json()
    assert (copy["number"], copy["status"], copy["notes"]) == ("PO-000002", "draft", "weekly")
    left_out = [{"product_id": str(rice.id), "sku": "RICE-1", "name": {"en": "Rice"}}]
    assert copy["left_out"] == left_out and source["left_out"] == []
    assert audits(db, "purchase_order.created")[1].after["left_out"] == left_out
    assert fetch(manager, copy)["left_out"] == left_out
    catalogue.update_product(ctx, rice.id, catalogue.ProductPatch(status="active"))
    got = [
        (x["sku"], x["packs"], x["pack_size"], x["pack_cost_minor"], x["supplier_sku"])
        for x in copy["lines"]
    ]
    assert got == [("MILK-1", 3, 12, 700, "AC-2"), ("EGGS-1", 1, 30, 450, "EG")]
    assert copy["replayed_at"] is None
    clock.advance(timedelta(minutes=5))
    again = act(manager, source, "copy", idempotency_key=key).json()
    assert again["id"] == copy["id"] and again["left_out"] == left_out
    assert again["replayed_at"] == copy["created_at"]
    assert "replayed_at" not in fetch(manager, copy)
    error(act(manager, copy, "copy", idempotency_key=key), 409, "idempotency_conflict")


def test_list_filters_and_pages(world, clock):
    manager, _, acme, milk, rice, _ = world
    best = new_supplier(manager, "BEST")
    made = []
    for supplier, lines in (
        (acme, [line(milk, 2), line(rice)]),
        (best, []),
        (acme, [line(milk, 1)]),
    ):
        clock.advance(timedelta(minutes=1))
        made.append(create(manager, supplier, *lines))
    first = ok(manager.get(ORDERS, params={"limit": 2}))
    assert [o["number"] for o in first["items"]] == ["PO-000003", "PO-000002"]
    rest = ok(manager.get(ORDERS, params={"limit": 2, "cursor": first["next_cursor"]}))
    assert [o["number"] for o in rest["items"]] == ["PO-000001"] and rest["next_cursor"] is None
    assert [(o["line_count"], o["total_cost_minor"]) for o in first["items"]] == [(1, 600), (0, 0)]
    assert (rest["items"][0]["line_count"], rest["items"][0]["total_cost_minor"]) == (2, None)
    assert rest["items"][0]["supplier_code"] == "ACME"

    ok(send(manager, made[0]))
    for params, numbers in (
        ({"status": "draft"}, ["PO-000003", "PO-000002"]),
        ({"status": "sent"}, ["PO-000001"]),
        ({"supplier_id": best["id"]}, ["PO-000002"]),
        ({"supplier_id": acme["id"], "status": "draft"}, ["PO-000003"]),
    ):
        items = ok(manager.get(ORDERS, params=params))["items"]
        assert [o["number"] for o in items] == numbers, params
    error(manager.get(ORDERS, params={"cursor": "no"}), 422, "invalid_cursor")


def test_costs_are_private(world, db, clock, client_as):
    manager, store, acme, milk, rice, eggs = world
    buyer = buyer_with(db, clock, store, client_as, Permission.PURCHASE_ORDERS_MANAGE)
    order = create(buyer, acme, line(milk))
    assert order["lines"][0]["pack_cost_minor"] is None and order["total_cost_minor"] is None
    assert fetch(manager, order)["lines"][0]["pack_cost_minor"] == 600  # copied silently
    for sent in (600, None):
        error(
            buyer.post(ORDERS, json=body(acme, line(milk, pack_cost_minor=sent))), 403, "forbidden"
        )
    # another pack size would change a known cost
    error(buyer.post(ORDERS, json=body(acme, line(milk, pack_size=6))), 403, "forbidden")
    error(replace(buyer, order, line(milk, pack_size=6)), 403, "forbidden")
    unlisted = create(buyer, acme, line(eggs, pack_size=6))
    assert fetch(manager, unlisted)["lines"][0]["pack_cost_minor"] is None

    # an edit by someone who cannot see costs keeps the ones a manager typed
    clock.advance(timedelta(minutes=1))
    priced = ok(replace(manager, order, line(milk, pack_cost_minor=555)))
    clock.advance(timedelta(minutes=1))
    edited = ok(replace(buyer, priced, line(milk, 9)))
    assert edited["lines"][0]["pack_cost_minor"] is None
    assert fetch(manager, order)["lines"][0]["pack_cost_minor"] == 555
    assert ok(buyer.get(ORDERS))["items"][0]["total_cost_minor"] is None

    # with costs.view, another pack size leaves the cost unknown unless one is sent
    sized = create(manager, acme, line(milk, pack_size=6))
    assert sized["lines"][0]["pack_cost_minor"] is None


def test_a_product_on_an_order_keeps_its_unit_type(world):
    manager, _, acme, _, _, eggs = world  # eggs: no supplier row, no levels, no movements
    create(manager, acme, line(eggs, pack_size=30))
    patched = manager.patch(f"/api/products/{eggs.id}", json={"unit_type": "weight"})
    refused = error(patched, 409, "unit_type_in_use")
    assert "purchase order" in refused["message"]
    for dry_run in ("true", "false"):
        imported = manager.post(
            "/api/catalogue/import",
            params={"dry_run": dry_run},
            files={"file": ("p.csv", b"sku,name,unit_type\nEGGS-1,Eggs,weight\n")},
        )
        assert "unit_type_in_use" in imported.text, imported.text
    assert manager.get(f"/api/products/{eggs.id}").json()["unit_type"] == "each"


def test_clerk_reads_orders_but_cannot_change_them(world, db, clock, client_as):
    manager, _, acme, milk, *_ = world
    order = create(manager, acme, line(milk))
    clerk = client_as("stock_clerk")
    assert fetch(clerk, order)["lines"][0]["pack_cost_minor"] is None
    assert ok(clerk.get(ORDERS))["items"][0]["total_cost_minor"] is None
    for response in (
        clerk.post(ORDERS, json=body(acme)),
        replace(clerk, order, line(milk)),
        send(clerk, order),
        act(clerk, order, "cancel"),
        act(clerk, order, "close-short"),
        act(clerk, order, "copy", idempotency_key=str(uuid4())),
        clerk.get(f"{ORDERS}/{order['id']}/text"),
        client_as("cashier").get(ORDERS),
    ):
        error(response, 403, "forbidden")


# ---- on committed data ----------------------------------------------------------------------


@pytest.fixture
def committed(owner_engine, clock):
    """A committed store with one product and one supplier selling it."""
    ids: dict = {}
    skus = ["CONPO-1", "CONPO-2"]
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONPO")
            ids["store"] = store.id
            ctx = system_ctx(setup, clock, store.id)
            ids["products"] = [make_product(setup, clock, store, sku=sku).id for sku in skus]
            ids["product"] = ids["products"][0]
            ids["supplier"] = suppliers.create_supplier(
                ctx, suppliers.SupplierIn(code="CONPO-A", name="A")
            ).id
            for product_id in ids["products"]:
                suppliers.put_supplier_product(
                    ctx,
                    ids["supplier"],
                    product_id,
                    suppliers.SupplierProductIn(pack_size=6, expected_updated_at=None),
                )
            setup.commit()
        yield ids
    finally:
        purge_store(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])
        with owner_engine.begin() as conn:
            conn.execute(text("delete from suppliers where code like 'CONPO-%'"))
        assert_purged(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])


def place(session, clock, committed, key=None):
    ctx = system_ctx(session, clock, committed["store"])
    lines = [orders.OrderLineIn(product_id=committed["product"], packs=1)]
    order, _ = orders.create_order(ctx, committed["supplier"], lines, key or uuid4())
    return order.number


def meanwhile(app_engine, clock, committed, finish, key=None, same_key=False):
    """A creates and waits; B creates beside it; A then commits or rolls back."""
    outcome: list[object] = []
    key = key or uuid4()

    def second() -> None:
        try:
            with Session(app_engine) as s:
                outcome.append(place(s, clock, committed, key if same_key else None))
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(exc)

    thread = threading.Thread(target=second)
    with Session(app_engine) as s:
        first = place(s, clock, committed, key)
        thread.start()
        thread.join(timeout=0.7)
        assert thread.is_alive(), outcome  # waiting for the counter
        finish(s)
    thread.join(timeout=30)
    return first, outcome


def test_numbers_have_no_gaps_and_no_duplicates(committed, app_engine, clock):
    first, (second,) = meanwhile(app_engine, clock, committed, Session.commit)
    assert (first, second) == ("PO-000001", "PO-000002")
    lost, (kept,) = meanwhile(app_engine, clock, committed, Session.rollback)
    assert lost == kept == "PO-000003"  # the number of an order that failed is used again
    with Session(app_engine) as s:
        numbers = s.scalars(
            select(PurchaseOrder.number).where(PurchaseOrder.store_id == committed["store"])
        )
        assert sorted(numbers) == ["PO-000001", "PO-000002", "PO-000003"]
        assert s.get(StoreCounter, committed["store"]).next_po_number == 4


def test_a_twin_create_waits_and_replays(committed, app_engine, clock):
    first, (second,) = meanwhile(app_engine, clock, committed, Session.commit, same_key=True)
    assert first == second == "PO-000001"
    with Session(app_engine) as s:
        assert s.get(StoreCounter, committed["store"]).next_po_number == 2
        assert s.scalar(select(func.count()).select_from(PurchaseOrderLine)) == 1


def test_orders_work_on_the_apps_own_sessions(committed, owner_engine, settings, clock):
    """Nothing overridden: every request commits and closes its own session."""
    with Session(owner_engine) as s:
        username = make_user(s, clock, s.get(Store, committed["store"])).username
        s.commit()
    with TestClient(create_app(settings, clock=clock)) as client:
        login(client, username)
        supplier = {"id": str(committed["supplier"])}
        order = create(client, supplier, {"product_id": str(committed["product"]), "packs": 2})
        edited = ok(replace(client, order, {"product_id": str(committed["product"]), "packs": 3}))
        assert edited["lines"][0]["quantity"] == 18
        assert fetch(client, order) == edited
        sent = body(supplier, {"product_id": str(committed["product"]), "packs": 1})
        made = [client.post(ORDERS, json=sent).json() for _ in range(2)]
        assert [m["replayed_at"] for m in made] == [None, made[0]["created_at"]]
        assert ok(send(client, order))["status"] == "sent"
        assert "3 × 6" in ok(client.get(f"{ORDERS}/{order['id']}/text"))["text"]
        assert ok(client.get(ORDERS))["items"][-1]["number"] == "PO-000001"
        copy = act(client, order, "copy", idempotency_key=str(uuid4()))
        assert copy.status_code == 201, copy.text
        assert ok(act(client, copy.json(), "cancel"))["status"] == "cancelled"


def beside(app_engine, held, act_second):
    """`act_second` runs on its own connection while `held` is uncommitted; then commit."""
    outcome: list[object] = []

    def second() -> None:
        try:
            with Session(app_engine) as s:
                outcome.append(act_second(s))
                s.commit()
        except DomainError as exc:
            outcome.append(exc.code)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(exc)

    thread = threading.Thread(target=second)
    thread.start()
    thread.join(timeout=0.7)
    assert thread.is_alive(), outcome
    held.commit()
    thread.join(timeout=30)
    return outcome


@pytest.mark.parametrize("first", ["send", "cancel"])
def test_one_of_two_moves_on_a_draft_wins(committed, app_engine, clock, first):
    with Session(app_engine) as s:
        ctx = system_ctx(s, clock, committed["store"])
        lines = [orders.OrderLineIn(product_id=committed["product"], packs=1)]
        order, _ = orders.create_order(ctx, committed["supplier"], lines, uuid4())
        order_id, read_at = order.id, order.updated_at
        s.commit()

    def send_it(session):
        ctx = system_ctx(session, clock, committed["store"])
        return orders.send_order(ctx, order_id, read_at).status

    with Session(app_engine) as s:
        if first == "send":
            send_it(s)
        else:
            orders.cancel_order(system_ctx(s, clock, committed["store"]), order_id, read_at)
        assert beside(app_engine, s, send_it) == ["order_not_draft"]


def test_one_key_in_two_stores_at_once_is_a_conflict(committed, owner_engine, app_engine, clock):
    key, other = uuid4(), None
    try:
        with Session(owner_engine) as setup:
            other = make_store(setup, clock, code="CONPO2").id
            setup.commit()

        def place_in(session, store_id):
            ctx = system_ctx(session, clock, store_id)
            lines = [orders.OrderLineIn(product_id=committed["product"], packs=1)]
            return orders.create_order(ctx, committed["supplier"], lines, key)[0].number

        with Session(app_engine) as s:
            place_in(s, committed["store"])
            assert beside(app_engine, s, lambda b: place_in(b, other)) == ["idempotency_conflict"]
    finally:
        purge_store(owner_engine, other)
        assert_purged(owner_engine, other)


@pytest.mark.parametrize("how", ["create", "replace"])
def test_a_unit_type_changed_while_an_order_is_planned_is_refused(
    committed, app_engine, clock, how
):
    """The pack size was read in pieces; the product is sold by weight once the order's write
    gets its lock."""
    product_id = committed["products"][1]
    typed = [orders.OrderLineIn(product_id=product_id, packs=1, pack_size=6)]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        suppliers.remove_supplier_product(ctx, committed["supplier"], product_id)
        draft, _ = orders.create_order(ctx, committed["supplier"], [], uuid4())
        draft_id, read_at = draft.id, draft.updated_at
        s.commit()

    def write_order(session):
        ctx = full_ctx(session, clock, committed["store"])
        if how == "create":
            return orders.create_order(ctx, committed["supplier"], typed, uuid4())[0].number
        return orders.update_order(
            ctx, draft_id, committed["supplier"], typed, expected_updated_at=read_at
        ).number

    with Session(app_engine) as s:
        catalogue.update_product(
            full_ctx(s, clock, committed["store"]),
            product_id,
            catalogue.ProductPatch(unit_type="weight"),
        )
        assert beside(app_engine, s, write_order) == ["unit_type_changed"]
    with Session(app_engine) as s:
        assert write_order(s).startswith("PO-")  # sent again, it is planned by weight
        assert s.scalar(select(func.count()).select_from(PurchaseOrderLine)) == 1


@pytest.mark.parametrize("how", ["create", "replace"])
def test_writing_an_order_does_not_deadlock_with_the_catalogue_import(
    committed, app_engine, clock, monkeypatch, how
):
    """The import holds product 1 and is about to lock product 2; an order typed 2, then 1
    must wait for it holding neither."""
    first, second = sorted(committed["products"])
    typed = [orders.OrderLineIn(product_id=p, packs=1) for p in (second, first)]
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        draft, _ = orders.create_order(ctx, committed["supplier"], [], uuid4())
        draft_id, read_at = draft.id, draft.updated_at
        s.commit()
    outcome: list[object] = []

    def write_order() -> None:
        try:
            with Session(app_engine) as s:
                ctx = full_ctx(s, clock, committed["store"])
                if how == "create":
                    orders.create_order(ctx, committed["supplier"], typed, uuid4())
                else:
                    orders.update_order(
                        ctx, draft_id, committed["supplier"], typed, expected_updated_at=read_at
                    )
                s.commit()
                outcome.append("written")
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(exc)

    thread = threading.Thread(target=write_order)
    real = import_writer._slices

    def pause_between_locks(items, size):
        for i, part in enumerate(real(items, size)):
            if size == 1 and i == 1:
                thread.start()
                thread.join(timeout=0.7)
                assert thread.is_alive(), outcome
            yield part

    monkeypatch.setattr(import_writer, "LOCK_CHUNK", 1)
    monkeypatch.setattr(import_writer, "_slices", pause_between_locks)
    products = b"sku,name,brand\nCONPO-1,One,New\nCONPO-2,Two,New\n"
    with Session(app_engine) as s:
        report = import_products(full_ctx(s, clock, committed["store"]), products, dry_run=False)
        assert report.updates == 2
        s.commit()
    thread.join(timeout=30)
    assert outcome == ["written"]
