"""A catalogue import locks the products it changes FOR UPDATE, in id order. A line of a sale, a
refund or any other document locks its product's key (the foreign key). So whatever writes lines
of several products has to take those locks in the same order, or it and the import wait for each
other, and PostgreSQL ends one of them: the till's request, as often as not."""

import threading
import time
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from factories import (
    assert_purged,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    purge_store,
    set_price,
    system_ctx,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.sale_models import SaleLine
from supermarket.checkout.sale_service import ManualSaleBody, TenderBody
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.core.context import Actor, Ctx
from supermarket.pricing import promotion_service, tax_service
from supermarket.pricing.promotion_service import PromotionIn
from supermarket.returns import service as return_service
from supermarket.returns.service import ReturnBody
from supermarket.shifts.service import open_shift
from supermarket.stock import counts
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement

SKUS = ("XLOCK-A", "XLOCK-B")
CASH = [TenderBody(method="cash", amount_minor=200)]


@pytest.fixture
def shop(app_engine, owner_engine, clock):
    """A committed store whose till has sold two products, the one with the later id first, and
    has them again in its basket in that order."""
    store_id = None
    try:
        with Session(app_engine) as s:
            store = make_store(s, clock, code="XLOCK")
            store_id = store.id
            admin = system_ctx(s, clock, store_id)
            update_checkout_settings(admin, CheckoutSettingsPatch(denominations=[100]))
            products = [make_product(s, clock, store, sku=sku) for sku in SKUS]
            for p in products:
                set_price(s, clock, store, p, "1.00")
            tax_service._add_rate(
                admin, products[0].tax_class, 1500, clock.now() - timedelta(days=30)
            )
            first, second = sorted(products, key=lambda p: p.id)
            till, _ = make_till(s, clock, store)
            user = make_pin_user(s, clock, store, role_code="cashier", username="xc")
            actor, till_id = Actor(user.id, user.username, "till"), till.id

            def at_till(session):
                return Ctx(
                    session=session,
                    clock=clock,
                    actor=actor,
                    store_id=store_id,
                    permissions=frozenset({"till.sell", "refunds.issue"}),
                    till_id=till_id,
                )

            ctx = at_till(s)
            open_shift(ctx, opening_float_minor=0, counts=None)

            def fill():
                basket_service.add_product(ctx, second.id, 1)
                return basket_service.add_product(ctx, first.id, 1).id

            sale, _ = _complete(ctx, fill())
            lines = s.scalars(
                select(SaleLine.id).where(SaleLine.sale_id == sale.id).order_by(SaleLine.position)
            ).all()
            found = {
                "at_till": at_till,
                "sale": sale.id,
                "sale_lines": list(lines),
                "products": (first.id, second.id),
                "basket": fill(),
            }
            s.commit()
        yield found
    finally:
        purge_store(owner_engine, store_id, skus=SKUS, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=SKUS, tax_codes=("STD",))


def _complete(ctx, basket_id):
    return sale_service.complete_basket(
        ctx, basket_id=basket_id, idempotency_key=uuid4(), tenders=CASH, expected_total_minor=200
    )


def _beside_an_import(app_engine, clock, shop, write):
    """`write(session)` while an import renames both products. The import holds the first one
    when `write` starts, and goes on to the second once `write` waits for it."""
    from supermarket.catalogue import import_writer
    from supermarket.catalogue.importer import import_products

    store_id = shop["at_till"](None).store_id
    csv = "sku,name\n" + "".join(f"{sku},New {sku}\n" for sku in SKUS)
    has_first, ended = threading.Event(), threading.Event()
    outcome: dict[str, object] = {}
    pid: list[int] = []
    in_import = threading.local()

    def waits_for_the_import():
        deadline = time.monotonic() + 10
        with app_engine.connect() as conn:
            while time.monotonic() < deadline and not ended.is_set():
                waiting = pid and conn.scalar(
                    text("select cardinality(pg_blocking_pids(:p)) > 0"), {"p": pid[0]}
                )
                if waiting:
                    return
                time.sleep(0.02)
        raise AssertionError("the other request never waited for the import")

    real = import_writer.diff_plan

    def paused(*args):
        real(*args)
        if getattr(in_import, "yes", False) and not has_first.is_set():
            has_first.set()
            waits_for_the_import()

    def importing():
        in_import.yes = True
        try:
            with Session(app_engine) as session:
                report = import_products(
                    system_ctx(session, clock, store_id), csv.encode(), dry_run=False
                )
                outcome["import"] = report.updates
        except Exception as exc:  # noqa: BLE001
            outcome["import"] = repr(exc)

    def writing():
        try:
            with Session(app_engine) as session:
                pid.append(session.scalar(text("select pg_backend_pid()")))
                assert has_first.wait(10)
                write(session)
                outcome["write"] = "ok"
        except Exception as exc:  # noqa: BLE001
            outcome["write"] = repr(exc)
        finally:
            ended.set()

    # One product a statement, so that there is a moment between the two; and only the lock, not
    # the plan made before it, may set `paused` off.
    with (
        patch.object(import_writer, "LOCK_CHUNK", 1),
        patch.object(import_writer, "diff_plan", paused),
    ):
        threads = [threading.Thread(target=t, daemon=True) for t in (importing, writing)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
            assert not t.is_alive(), "it hung"
    assert outcome == {"import": 2, "write": "ok"}


def test_a_sale_and_an_import(app_engine, clock, shop):
    _beside_an_import(
        app_engine, clock, shop, lambda s: _complete(shop["at_till"](s), shop["basket"])
    )


def test_a_refund_and_an_import(app_engine, clock, shop):
    body = ReturnBody(
        idempotency_key=uuid4(),
        sale_id=shop["sale"],
        lines=[
            {"sale_line_id": line, "quantity": 1, "disposition": "sellable"}
            for line in shop["sale_lines"]
        ],
        method="cash",
    )
    _beside_an_import(
        app_engine,
        clock,
        shop,
        lambda s: return_service.create_return(shop["at_till"](s), body),
    )


def test_a_manual_sale_and_an_import(app_engine, clock, shop):
    first, second = shop["products"]
    body = ManualSaleBody(
        idempotency_key=uuid4(),
        occurred_at=clock.now(),
        lines=[{"product_id": p, "quantity": 1, "unit_price_minor": 100} for p in (second, first)],
        tenders=CASH,
        note="slip 1",
    )
    _beside_an_import(
        app_engine,
        clock,
        shop,
        lambda s: sale_service.create_manual_sale(shop["at_till"](s), body),
    )


def test_a_promotion_and_an_import(app_engine, clock, shop):
    first, second = shop["products"]
    body = PromotionIn(
        name={"en": "Deal"},
        kind="percent_off",
        percent_bp=1000,
        ends_at=clock.now() + timedelta(days=1),
        product_ids=[second, first],
    )
    store_id = shop["at_till"](None).store_id

    def create(session):
        promotion_service.create_promotion(system_ctx(session, clock, store_id), body)
        session.flush()

    _beside_an_import(app_engine, clock, shop, create)


def test_a_stock_count_locks_its_products_in_id_order(db, clock):
    """What a count writes for many products at once is written, and so locked, in id order."""
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    ids = []
    for n in range(40):
        p = make_product(db, clock, store, sku=f"P{n:03}")
        ids.append(p.id)
    for product_id in reversed(ids):
        record_movement(
            ctx,
            product_id=product_id,
            movement_type=MovementType.DAMAGED,
            quantity_delta=-1,
            reason="x",
        )
    count = counts.create_count(ctx, uuid4(), "negative")
    counts.to_review(ctx, count.id)
    _, zeroed, _ = counts.set_to_zero(ctx, count.id, count.version)
    assert zeroed == 40
    counts.start_posting(ctx, count.id, count.version)
    for table in ("stock_count_products", "stock_count_entries", "stock_count_results"):
        written = db.scalars(
            text(f"select product_id from {table} where count_id = :c order by ctid"),
            {"c": count.id},
        ).all()
        assert written == sorted(ids), table
