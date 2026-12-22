import threading
from unittest.mock import patch
from uuid import uuid4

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
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale
from supermarket.checkout.sale_service import TenderBody
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.checkout.tills_models import TillCounter
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import DomainError
from supermarket.shifts.models import DrawerEntry, Shift
from supermarket.shifts.service import open_shift
from supermarket.stock.models import StockMovement


def _world(app_engine, clock, code, tills, *, reverse_odd=False):
    with Session(app_engine) as setup:
        store = make_store(setup, clock, code=code)
        update_checkout_settings(
            system_ctx(setup, clock, store.id), CheckoutSettingsPatch(denominations=[100])
        )
        p1 = make_product(setup, clock, store, sku=f"{code}-A")
        p2 = make_product(setup, clock, store, sku=f"{code}-B")
        for p in (p1, p2):
            set_price(setup, clock, store, p, "1.00")
        who = []
        for i in range(tills):
            till, _ = make_till(setup, clock, store, code=f"T{i + 1}")
            user = make_pin_user(setup, clock, store, role_code="cashier", username=f"c{i + 1}")
            who.append((till.id, user.id, user.username))
        setup.commit()

        def ctx_for(session, i):
            till_id, user_id, name = who[i]
            return Ctx(
                session=session,
                clock=clock,
                actor=Actor(user_id, name, "till"),
                store_id=store.id,
                permissions=frozenset({"till.sell"}),
                till_id=till_id,
            )

        baskets = []
        for i in range(tills):
            open_shift(ctx_for(setup, i), opening_float_minor=0, counts=None)
            order = (p2, p1) if reverse_odd and i % 2 else (p1, p2)
            basket_service.add_product(ctx_for(setup, i), order[0].id, 1)
            baskets.append(basket_service.add_product(ctx_for(setup, i), order[1].id, 1).id)
        setup.commit()
        return store.id, who, baskets, ctx_for, (p1.id, p2.id)


def _run(app_engine, targets):
    """Run each target(session) in its own thread and connection; return outcomes by index."""
    barrier = threading.Barrier(len(targets), timeout=10)
    results: dict[int, object] = {}

    def racer(i, fn):
        try:
            with Session(app_engine) as session:
                barrier.wait()
                sale, created = fn(session)
                session.commit()
                results[i] = ("ok", sale.id, created)
        except DomainError as exc:
            results[i] = ("error", exc.status, exc.code)
        except Exception as exc:  # noqa: BLE001
            results[i] = ("crash", repr(exc))

    threads = [
        threading.Thread(target=racer, args=(i, fn), daemon=True) for i, fn in enumerate(targets)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
        assert not t.is_alive(), "a completion hung"
    return results


def test_concurrent_retries_with_same_key_make_one_sale(app_engine, owner_engine, clock):
    store_id = None
    skus = ("CRACE-A", "CRACE-B")
    try:
        store_id, who, baskets, ctx_for, _ = _world(app_engine, clock, "CRACE", 1)
        key = uuid4()

        def attempt(session):
            return sale_service.complete_basket(
                ctx_for(session, 0),
                basket_id=baskets[0],
                idempotency_key=key,
                tenders=[TenderBody(method="cash", amount_minor=200)],
                expected_total_minor=200,
            )

        results = _run(app_engine, [attempt] * 3)
        assert all(r[0] == "ok" for r in results.values()), results
        assert sorted(r[2] for r in results.values()) == [False, False, True]
        assert len({r[1] for r in results.values()}) == 1
        with Session(app_engine) as check:
            (sale,) = check.scalars(select(Sale).where(Sale.store_id == store_id)).all()
            assert sale.receipt_code == "T1-000001"
            moves = check.scalars(
                select(StockMovement).where(StockMovement.store_id == store_id)
            ).all()
            assert sorted(m.quantity_delta for m in moves) == [-1, -1]
            entries = check.scalars(
                select(DrawerEntry)
                .join(Shift, Shift.id == DrawerEntry.shift_id)
                .where(DrawerEntry.kind == "sale", Shift.store_id == store_id)
            ).all()
            assert [e.amount_minor for e in entries] == [200]
            assert check.get(TillCounter, who[0][0]).next_receipt_number == 2
            assert check.get(Basket, baskets[0]).status == "completed"
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))


def test_same_key_from_two_tills_one_sale_other_gets_409(app_engine, owner_engine, clock):
    store_id = None
    skus = ("KRACE-A", "KRACE-B")
    try:
        store_id, who, baskets, ctx_for, _ = _world(app_engine, clock, "KRACE", 2)
        key = uuid4()

        def attempt(i):
            def run(session):
                return sale_service.complete_basket(
                    ctx_for(session, i),
                    basket_id=baskets[i],
                    idempotency_key=key,
                    tenders=[TenderBody(method="cash", amount_minor=200)],
                    expected_total_minor=200,
                )

            return run

        results = _run(app_engine, [attempt(0), attempt(1)])
        outcomes = sorted(results.values(), key=lambda r: r[0])
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        assert outcomes[0][1:] == (409, "idempotency_conflict")
        winner = next(i for i, r in results.items() if r[0] == "ok")
        loser = 1 - winner
        with Session(app_engine) as check:
            assert (
                check.scalar(
                    select(func.count()).select_from(Sale).where(Sale.store_id == store_id)
                )
                == 1
            )
            assert check.get(Basket, baskets[loser]).status == "open"
            assert check.get(TillCounter, who[loser][0]).next_receipt_number == 1
            assert check.get(TillCounter, who[winner][0]).next_receipt_number == 2
            moves = check.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(StockMovement.store_id == store_id)
            )
            assert moves == 2
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))


def test_opposite_line_orders_on_two_tills_do_not_deadlock(app_engine, owner_engine, clock):
    store_id = None
    skus = ("ORACE-A", "ORACE-B")
    try:
        store_id, who, ids, ctx_for, (pa, pb) = _world(
            app_engine, clock, "ORACE", 2, reverse_odd=True
        )

        def attempt(i):
            def run(session):
                return sale_service.complete_basket(
                    ctx_for(session, i),
                    basket_id=ids[i],
                    idempotency_key=uuid4(),
                    tenders=[TenderBody(method="cash", amount_minor=200)],
                    expected_total_minor=200,
                )

            return run

        # Pause each sale after its first movement so the two interleave: unsorted, till 1 holds
        # A and till 2 holds B and they deadlock; sorted, till 2 waits for A (the pause times out).
        real = sale_service.record_movement
        gate = threading.Barrier(2)
        first = threading.local()

        def paused(*args, **kwargs):
            out = real(*args, **kwargs)
            if not getattr(first, "done", False):
                first.done = True
                try:
                    gate.wait(timeout=1.5)
                except threading.BrokenBarrierError:
                    pass
            return out

        with patch("supermarket.checkout.sale_service.record_movement", paused):
            results = _run(app_engine, [attempt(0), attempt(1)])
        assert [r[0] for r in results.values()] == ["ok", "ok"], results
        with Session(app_engine) as check:
            qty = dict(
                check.execute(
                    select(StockMovement.product_id, func.sum(StockMovement.quantity_delta))
                    .where(StockMovement.store_id == store_id)
                    .group_by(StockMovement.product_id)
                ).all()
            )
            assert qty == {pa: -2, pb: -2}
            assert (
                check.scalar(
                    select(func.count()).select_from(Sale).where(Sale.store_id == store_id)
                )
                == 2
            )
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
