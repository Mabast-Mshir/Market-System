"""What the tests of stock counts share: a small shop, and the requests of the pages."""

import time as timer
from uuid import uuid4

import pytest
from factories import make_product, system_ctx
from sqlalchemy import select
from test_purchase_orders import ok
from test_suppliers import new_supplier, put_product

from supermarket.stock.models import StockBalance, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stores.models import Store

URL = "/api/stock-counts"
MICRO = 1_000_000
JAN, FEB, MAR = "2027-01-10", "2027-02-10", "2027-03-10"


@pytest.fixture(name="world")
def count_world(db, clock, client_as):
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
