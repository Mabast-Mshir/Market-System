"""Goods-in on real connections: twins, one order in two deliveries, tills selling the same
products, and an import beside it."""

import threading
import time
from datetime import date
from uuid import uuid4

import pytest
from factories import assert_purged, purge_store
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_purchase_orders import beside, committed  # noqa: F401 - committed is a fixture
from test_sale_concurrency import _world
from test_supply_import import full_ctx

from supermarket.checkout import sale_service
from supermarket.checkout.sale_service import TenderBody
from supermarket.core.errors import Conflict, DomainError
from supermarket.purchasing import orders, receipts
from supermarket.purchasing.order_models import PurchaseOrder
from supermarket.purchasing.receipt_models import GoodsReceipt, GoodsReceiptLine
from supermarket.stock.models import StockBalance, StockBatch, StockMovement
from supermarket.stores.models import StoreCounter
from supermarket.suppliers import service as suppliers
from supermarket.suppliers import supply_csv
from supermarket.suppliers.models import SupplierProduct

EXPIRY = date(2027, 1, 10)


def draft(app_engine, clock, world, *lines, order_id=None):
    """A committed draft holding (product, quantity, extra fields) lines."""
    receipt_id = uuid4()
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, world["store"])
        receipts.start_receipt(ctx, receipt_id, world["supplier"], order_id)
        for product_id, quantity, extra in lines:
            data = receipts.GoodsReceiptLineIn(product_id=product_id, quantity=quantity, **extra)
            receipts.put_line(ctx, receipt_id, uuid4(), data)
        s.commit()
    return receipt_id


def sent_order(app_engine, clock, world, packs):
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, world["store"])
        lines = [orders.OrderLineIn(product_id=world["product"], packs=packs)]
        order = orders.create_order(ctx, world["supplier"], lines, uuid4())
        orders.send_order(ctx, order.id, order.updated_at)
        s.commit()
        return order.id


def together(app_engine, *actions):
    """Each action on its own connection, all at once: their answers, or what they raised."""
    barrier = threading.Barrier(len(actions), timeout=10)
    results: list[object] = [None] * len(actions)

    def run(i, action) -> None:
        try:
            with Session(app_engine) as s:
                barrier.wait()
                results[i] = action(s)
                s.commit()
        except DomainError as exc:
            results[i] = exc.code
        except BaseException as exc:  # noqa: BLE001 - surfaced by the caller's asserts
            results[i] = exc

    threads = [threading.Thread(target=run, args=a, daemon=True) for a in enumerate(actions)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "one hangs"
    return results


def poster(clock, world, receipt_id):
    def post(session):
        receipt = receipts.post_receipt(full_ctx(session, clock, world["store"]), receipt_id)
        return receipt.number, receipt.differences

    return post


def stock_of(session, world, product_id):
    return session.scalar(
        select(StockBalance.quantity).where(
            StockBalance.store_id == world["store"], StockBalance.product_id == product_id
        )
    )


def test_two_receipts_for_one_order_post_concurrently(
    committed,  # noqa: F811
    app_engine,
    clock,
):
    order_id = sent_order(app_engine, clock, committed, 6)  # 36 pieces
    product = committed["product"]
    twelve = draft(app_engine, clock, committed, (product, 12, {}), order_id=order_id)
    rest = draft(app_engine, clock, committed, (product, 24, {}), order_id=order_id)
    with Session(app_engine) as s:
        first = poster(clock, committed, twelve)(s)
        (second,) = beside(app_engine, s, poster(clock, committed, rest))
    assert (first[0], second[0]) == ("GR-000001", "GR-000002")
    assert (first[1][0]["received_before"], first[1][0]["short"]) == (0, 24)
    assert (second[1][0]["received_before"], second[1][0]["short"]) == (12, 0)
    with Session(app_engine) as s:
        order = s.get(PurchaseOrder, order_id)
        assert (order.status, order.lines[0].quantity_received) == ("received", 36)
        assert stock_of(s, committed, product) == 36


def test_the_second_delivery_of_a_completed_order_is_refused(
    committed,  # noqa: F811
    app_engine,
    clock,
):
    order_id = sent_order(app_engine, clock, committed, 1)
    both = [
        draft(app_engine, clock, committed, (committed["product"], 6, {}), order_id=order_id)
        for _ in range(2)
    ]
    with Session(app_engine) as s:
        poster(clock, committed, both[0])(s)
        assert beside(app_engine, s, poster(clock, committed, both[1])) == ["order_closed"]
    with Session(app_engine) as s:
        assert stock_of(s, committed, committed["product"]) == 6
        assert s.get(StoreCounter, committed["store"]).next_gr_number == 2  # no gap


def test_posting_twice_at_once_adds_stock_once(committed, app_engine, clock):  # noqa: F811
    product = committed["product"]
    receipt_id = draft(app_engine, clock, committed, (product, 5, {"expiry_date": EXPIRY}))
    results = together(app_engine, *[poster(clock, committed, receipt_id)] * 4)
    assert results[0][0] == "GR-000001" and results == [results[0]] * 4, results
    with Session(app_engine) as s:
        assert stock_of(s, committed, product) == 5
        count = select(func.count()).select_from(StockMovement)
        assert s.scalar(count.where(StockMovement.store_id == committed["store"])) == 1


def test_the_same_request_twice_at_once(committed, app_engine, clock):  # noqa: F811
    receipt_id, line_id = uuid4(), uuid4()

    def start(session):
        ctx = full_ctx(session, clock, committed["store"])
        return receipts.start_receipt(ctx, receipt_id, committed["supplier"], None).status

    # the first is still uncommitted when its twin arrives
    with Session(app_engine) as s:
        start(s)
        assert beside(app_engine, s, start) == ["draft"]
    assert together(app_engine, *[start] * 4) == ["draft"] * 4

    data = receipts.GoodsReceiptLineIn(product_id=committed["product"], quantity=5)

    def put_into(target):
        def put(session):
            ctx = full_ctx(session, clock, committed["store"])
            return receipts.put_line(ctx, target, line_id, data)[1].quantity

        return put

    with Session(app_engine) as s:
        put_into(receipt_id)(s)
        assert beside(app_engine, s, put_into(receipt_id)) == [5]
    with Session(app_engine) as s:
        assert s.scalar(select(func.count()).select_from(GoodsReceipt)) == 1
        assert s.scalar(select(func.count()).select_from(GoodsReceiptLine)) == 1

    # one id for lines of two deliveries, at once
    line_id = uuid4()
    other = draft(app_engine, clock, committed)
    with Session(app_engine) as s:
        put_into(receipt_id)(s)
        assert beside(app_engine, s, put_into(other)) == ["idempotency_conflict"]


def test_a_line_sent_while_the_delivery_is_posted_is_refused(
    committed,  # noqa: F811
    app_engine,
    clock,
):
    product = committed["product"]
    receipt_id = draft(app_engine, clock, committed, (product, 5, {}))

    def put(session):
        ctx = full_ctx(session, clock, committed["store"])
        data = receipts.GoodsReceiptLineIn(product_id=product, quantity=1)
        return receipts.put_line(ctx, receipt_id, uuid4(), data)

    with Session(app_engine) as s:
        poster(clock, committed, receipt_id)(s)
        assert beside(app_engine, s, put) == ["receipt_posted"]
    with Session(app_engine) as s:
        assert s.scalar(select(func.count()).select_from(GoodsReceiptLine)) == 1


# ---- tills --------------------------------------------------------------------------------------


@pytest.fixture
def shop(app_engine, owner_engine, clock):
    """Two tills, each with a basket of the same two products in opposite order, and a
    supplier."""
    world: dict = {}
    skus = ["GOTILL-A", "GOTILL-B"]
    try:
        store_id, _, baskets, ctx_for, products = _world(
            app_engine, clock, "GOTILL", 2, reverse_odd=True
        )
        world |= {
            "store": store_id,
            "baskets": baskets,
            "ctx_for": ctx_for,
            "products": sorted(products),
        }
        with Session(owner_engine) as s:
            ctx = full_ctx(s, clock, store_id)
            data = suppliers.SupplierIn(code="GOTILL", name="G")
            world["supplier"] = suppliers.create_supplier(ctx, data).id
            s.commit()
        yield world
    finally:
        purge_store(
            owner_engine, world.get("store"), skus=skus, tax_codes=["STD"], store_code="GOTILL"
        )
        with owner_engine.begin() as conn:
            conn.execute(text("delete from suppliers where code = 'GOTILL'"))
        assert_purged(owner_engine, world.get("store"), skus=skus, tax_codes=["STD"])


def seller(shop, i):
    def sell(session):
        sale_service.complete_basket(
            shop["ctx_for"](session, i),
            basket_id=shop["baskets"][i],
            idempotency_key=uuid4(),
            tenders=[TenderBody(method="cash", amount_minor=200)],
            expected_total_minor=200,
        )
        return "sold"

    return sell


def test_posting_while_tills_sell_the_same_products(shop, app_engine, clock, monkeypatch):
    """The delivery holds the first product when both tills come for it: they wait, nobody
    deadlocks, and every movement counts once."""
    first, second = shop["products"]
    dated = {"expiry_date": EXPIRY, "pack_size": 1, "pack_cost_minor": 40}
    receipt_id = draft(
        app_engine, clock, shop, (second, 10, dated), (first, 10, dated), (second, 5, dated)
    )
    outcome: list[object] = []

    def sell_at_both() -> None:
        outcome.extend(together(app_engine, seller(shop, 0), seller(shop, 1)))

    tills = threading.Thread(target=sell_at_both)
    real, order = receipts.record_movement, []

    def paused(ctx, **kwargs):
        movement = real(ctx, **kwargs)
        order.append((kwargs["product_id"], kwargs["quantity_delta"]))
        if len(order) == 1:
            tills.start()
            time.sleep(0.7)
            assert not outcome
        return movement

    monkeypatch.setattr(receipts, "record_movement", paused)
    with Session(app_engine) as s:
        poster(clock, shop, receipt_id)(s)
        s.commit()
    tills.join(timeout=30)
    assert outcome == ["sold", "sold"]
    assert order == [(first, 10), (second, 10), (second, 5)]
    with Session(app_engine) as s:
        assert [stock_of(s, shop, p) for p in (first, second)] == [8, 13]
        for product, left in ((first, 8), (second, 13)):
            batches = select(func.sum(StockBatch.quantity_remaining))
            assert s.scalar(batches.where(StockBatch.product_id == product)) == left


def test_a_delivery_waits_for_a_sale_and_keeps_its_change(shop, app_engine, clock):
    first, second = shop["products"]
    receipt_id = draft(app_engine, clock, shop, (second, 10, {}), (first, 10, {}))
    with Session(app_engine) as s:
        seller(shop, 0)(s)
        ((number, _),) = beside(app_engine, s, poster(clock, shop, receipt_id))
    assert number == "GR-000001"
    with Session(app_engine) as s:
        assert [stock_of(s, shop, p) for p in (first, second)] == [9, 9]


def test_posting_and_sales_race_freely(shop, app_engine, clock):
    first, second = shop["products"]
    drafts = [
        draft(app_engine, clock, shop, *lines)
        for lines in (
            [(second, 3, {"expiry_date": EXPIRY}), (first, 3, {})],
            [(first, 4, {"expiry_date": EXPIRY}), (second, 4, {})],
        )
    ]
    results = together(
        app_engine, *(poster(clock, shop, d) for d in drafts), seller(shop, 0), seller(shop, 1)
    )
    assert results[2:] == ["sold", "sold"]
    assert {r[0] for r in results[:2]} == {"GR-000001", "GR-000002"}, results
    with Session(app_engine) as s:
        assert [stock_of(s, shop, p) for p in (first, second)] == [5, 5]


# ---- writers of supplier costs ------------------------------------------------------------------


SUPPLY = (
    b"sku,supplier_code,pack_cost,track_expiry\nCONPO-1,CONPO-A,7.00,yes\nCONPO-2,CONPO-A,,no\n"
)


def importer(clock, world):
    def run(session):
        ctx = full_ctx(session, clock, world["store"])
        supply_csv.apply_supply(ctx, SUPPLY, batch_id=uuid4(), expected_rows=2)
        return "imported"

    return run


def cost_of(app_engine, world):
    with Session(app_engine) as s:
        return s.get(SupplierProduct, (world["supplier"], world["product"])).pack_cost_minor


def test_posting_waits_for_a_supply_import(committed, app_engine, clock):  # noqa: F811
    """It then judges expiry by what the import set, and its typed cost is the newest."""
    product = committed["product"]
    undated = draft(app_engine, clock, committed, (product, 6, {"pack_cost_minor": 800}))
    dated = draft(
        app_engine,
        clock,
        committed,
        (product, 6, {"pack_cost_minor": 800, "expiry_date": EXPIRY}),
    )
    with Session(app_engine) as s:
        importer(clock, committed)(s)
        assert beside(app_engine, s, poster(clock, committed, undated)) == ["expiry_required"]
    assert cost_of(app_engine, committed) == 700
    with Session(app_engine) as s:
        poster(clock, committed, dated)(s)
        s.commit()
    assert cost_of(app_engine, committed) == 800


def test_a_supply_import_waits_for_posting(committed, app_engine, clock, monkeypatch):  # noqa: F811
    """The import, which also locks the products it changes, starts in the middle of a post."""
    lines = [(p, 6, {"pack_cost_minor": 800}) for p in reversed(sorted(committed["products"]))]
    receipt_id = draft(app_engine, clock, committed, *lines)
    outcome: list[object] = []
    thread = threading.Thread(
        target=lambda: outcome.extend(together(app_engine, importer(clock, committed)))
    )
    real = receipts.record_movement

    def paused(ctx, **kwargs):
        if not thread.ident:
            thread.start()
            thread.join(timeout=0.7)
            assert thread.is_alive(), outcome
        return real(ctx, **kwargs)

    monkeypatch.setattr(receipts, "record_movement", paused)
    with Session(app_engine) as s:
        poster(clock, committed, receipt_id)(s)
        s.commit()
    thread.join(timeout=30)
    assert outcome == ["imported"]
    assert cost_of(app_engine, committed) == 700


def test_posting_waits_for_an_edit_of_the_pack(committed, app_engine, clock):  # noqa: F811
    """The typed cost is for a pack of 6; the supplier's pack has just become 12."""
    product = committed["product"]
    receipt_id = draft(app_engine, clock, committed, (product, 6, {"pack_cost_minor": 800}))
    with Session(app_engine) as s:
        suppliers.put_supplier_product(
            full_ctx(s, clock, committed["store"]),
            committed["supplier"],
            product,
            suppliers.SupplierProductIn(pack_size=12, pack_cost_minor=1500),
        )
        ((number, _),) = beside(app_engine, s, poster(clock, committed, receipt_id))
    assert number == "GR-000001" and cost_of(app_engine, committed) == 1500


def test_a_failed_post_leaves_nothing(committed, app_engine, clock, monkeypatch):  # noqa: F811
    """A failure at the second product takes back the first, the number and the cost."""
    lines = [(p, 6, {"pack_cost_minor": 800}) for p in committed["products"]]
    receipt_id = draft(app_engine, clock, committed, *lines)
    real, calls = receipts.record_movement, []

    def failing(ctx, **kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            raise Conflict("The connection was lost")
        return real(ctx, **kwargs)

    monkeypatch.setattr(receipts, "record_movement", failing)
    assert together(app_engine, poster(clock, committed, receipt_id)) == ["conflict"]
    assert cost_of(app_engine, committed) is None
    with Session(app_engine) as s:
        assert [stock_of(s, committed, p) for p in committed["products"]] == [None, None]
        assert s.get(GoodsReceipt, receipt_id).status == "draft"
    monkeypatch.setattr(receipts, "record_movement", real)
    ((number, _),) = together(app_engine, poster(clock, committed, receipt_id))
    assert number == "GR-000001"
