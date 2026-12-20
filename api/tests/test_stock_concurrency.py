import threading

import pytest
from factories import assert_purged, make_product, make_store, purge_store
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from supermarket.core.context import Actor, Ctx
from supermarket.stock import service
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBalance, StockMovement
from supermarket.stock.rules import MovementType

pytestmark = pytest.mark.concurrency

THREADS, EACH = 8, 50


def test_concurrent_movements_keep_balance_equal_to_ledger(owner_engine, app_engine, clock):
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCST")
            product = make_product(setup, clock, store, sku="CONCST-1")
            ids.update(store=store.id, product=product.id)
            setup.commit()

        errors: list[BaseException] = []
        barrier = threading.Barrier(THREADS)

        def worker() -> None:
            try:
                with Session(app_engine) as s:
                    ctx = Ctx(s, clock, Actor(None, "conc", "cli"), ids["store"])
                    barrier.wait(timeout=10)
                    for _ in range(EACH):
                        service.record_movement(
                            ctx,
                            product_id=ids["product"],
                            movement_type=MovementType.RECEIVED,
                            quantity_delta=1,
                            reason=None,
                        )
                        s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert not errors, errors
        assert not any(t.is_alive() for t in threads)

        with Session(app_engine) as check:
            balance = check.get(StockBalance, (ids["store"], ids["product"]))
            assert balance is not None and balance.quantity == THREADS * EACH == 400
            total = check.scalar(
                select(func.sum(StockMovement.quantity_delta)).where(
                    StockMovement.store_id == ids["store"]
                )
            )
            assert total == 400
            assert verify_ledger(check.connection(), ids["store"]) == []
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONCST-1"], tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCST-1"], tax_codes=["STD"])


def test_movement_in_flight_blocks_a_unit_type_change(owner_engine, app_engine, clock):
    """record_movement holds FOR SHARE on the product: a unit-type PATCH waits for it and
    then sees the movement (I2)."""
    from supermarket.catalogue.service import ProductPatch, update_product
    from supermarket.core.errors import ValidationFailed

    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONCUT")
            product = make_product(setup, clock, store, sku="CONCUT-1", unit_type="each")
            ids.update(store=store.id, product=product.id)
            setup.commit()

        outcome: dict = {}
        with Session(app_engine) as mover:
            service.record_movement(
                Ctx(mover, clock, Actor(None, "conc", "cli"), ids["store"]),
                product_id=ids["product"], movement_type=MovementType.RECEIVED,
                quantity_delta=1, reason=None,
            )  # fmt: skip

            def patcher() -> None:
                with Session(app_engine) as s:
                    try:
                        update_product(
                            Ctx(s, clock, Actor(None, "conc", "cli"), ids["store"]),
                            ids["product"],
                            ProductPatch(unit_type="weight"),
                        )
                        s.commit()
                        outcome["result"] = "changed"
                    except ValidationFailed as exc:
                        outcome["result"] = exc.code

            t = threading.Thread(target=patcher)
            t.start()
            t.join(timeout=1.5)
            assert t.is_alive(), "the unit-type change must wait for the movement's lock"
            mover.commit()
        t.join(timeout=30)
        assert outcome["result"] == "unit_type_locked"
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONCUT-1"], tax_codes=["STD"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCUT-1"], tax_codes=["STD"])
