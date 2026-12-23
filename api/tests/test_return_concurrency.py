import threading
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
from supermarket.checkout.sale_models import Sale, SaleLine
from supermarket.checkout.sale_service import TenderBody
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.checkout.tills_models import TillCounter
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import DomainError
from supermarket.returns import service as return_service
from supermarket.returns.models import Return, ReturnLine
from supermarket.returns.service import ReturnBody, ReturnLineBody
from supermarket.shifts.models import DrawerEntry, Shift
from supermarket.shifts.service import open_shift
from supermarket.stock.models import StockMovement


def _world(app_engine, clock, code, tills, *, quantity=3):
    """One committed store with a sale of `quantity` pieces and a signed-in cashier per till."""
    with Session(app_engine) as setup:
        store = make_store(setup, clock, code=code)
        update_checkout_settings(
            system_ctx(setup, clock, store.id), CheckoutSettingsPatch(denominations=[100])
        )
        product = make_product(setup, clock, store, sku=f"{code}-A")
        set_price(setup, clock, store, product, "1.00")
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
                permissions=frozenset({"till.sell", "refunds.issue"}),
                till_id=till_id,
            )

        for i in range(tills):
            open_shift(ctx_for(setup, i), opening_float_minor=0, counts=None)
        basket_service.add_product(ctx_for(setup, 0), product.id, quantity)
        basket = basket_service.current_basket(ctx_for(setup, 0))
        sale, _ = sale_service.complete_basket(
            ctx_for(setup, 0),
            basket_id=basket.id,
            idempotency_key=uuid4(),
            tenders=[TenderBody(method="cash", amount_minor=quantity * 100)],
            expected_total_minor=quantity * 100,
        )
        line_id = setup.scalar(select(SaleLine.id).where(SaleLine.sale_id == sale.id))
        setup.commit()
        return store.id, who, ctx_for, sale.id, line_id, product.id


def _run(app_engine, targets):
    """Run each target(session) in its own thread and connection; return outcomes by index."""
    barrier = threading.Barrier(len(targets), timeout=10)
    results: dict[int, object] = {}

    def racer(i, fn):
        try:
            with Session(app_engine) as session:
                barrier.wait()
                ret, created = fn(session)
                session.commit()
                results[i] = ("ok", ret.id, created)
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
        assert not t.is_alive(), "a return hung"
    return results


def _body(sale_id, line_id, quantity, key=None):
    return ReturnBody(
        idempotency_key=key or uuid4(),
        sale_id=sale_id,
        lines=[ReturnLineBody(sale_line_id=line_id, quantity=quantity, disposition="sellable")],
        method="cash",
    )


def test_concurrent_returns_same_line_never_exceed_quantity(app_engine, owner_engine, clock):
    store_id = None
    skus = ("RRACE-A",)
    try:
        store_id, who, ctx_for, sale_id, line_id, product_id = _world(app_engine, clock, "RRACE", 3)

        def attempt(i):
            def run(session):
                # 3 sold: two returns of 2 can never both fit, two of 1 and one of 2 can't either
                return return_service.create_return(ctx_for(session, i), _body(sale_id, line_id, 2))

            return run

        results = _run(app_engine, [attempt(0), attempt(1), attempt(2)])
        assert not [r for r in results.values() if r[0] == "crash"], results
        oks = [r for r in results.values() if r[0] == "ok"]
        errors = [r for r in results.values() if r[0] == "error"]
        assert len(oks) == 1 and len(errors) == 2, results
        assert all(e[1:] == (409, "over_return") for e in errors)
        with Session(app_engine) as check:
            assert (
                check.scalar(
                    select(func.coalesce(func.sum(ReturnLine.quantity), 0))
                    .join(Return, Return.id == ReturnLine.return_id)
                    .where(Return.store_id == store_id)
                )
                == 2
            )
            assert (
                check.scalar(
                    select(func.count()).select_from(Return).where(Return.store_id == store_id)
                )
                == 1
            )
            winner = check.get(Return, oks[0][1])
            # the winner took the next number on its own till; losers consumed none
            counters = [check.get(TillCounter, w[0]).next_receipt_number for w in who]
            expected = [2, 1, 1]  # till 1 made the sale; the others have issued nothing
            expected[[w[0] for w in who].index(winner.till_id)] += 1
            assert counters == expected
            moves = check.scalars(
                select(StockMovement).where(
                    StockMovement.store_id == store_id,
                    StockMovement.movement_type == "customer_return",
                )
            ).all()
            assert [m.quantity_delta for m in moves] == [2]
            drawers = check.scalars(
                select(DrawerEntry)
                .join(Shift, Shift.id == DrawerEntry.shift_id)
                .where(DrawerEntry.kind == "refund", Shift.store_id == store_id)
            ).all()
            assert [d.amount_minor for d in drawers] == [-200]
            assert (
                check.scalar(
                    select(func.count()).select_from(Sale).where(Sale.store_id == store_id)
                )
                == 1
            )
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))


def test_concurrent_retries_with_same_key_make_one_return(app_engine, owner_engine, clock):
    store_id = None
    skus = ("KRET-A",)
    try:
        store_id, who, ctx_for, sale_id, line_id, _ = _world(app_engine, clock, "KRET", 1)
        key = uuid4()

        def attempt(session):
            return return_service.create_return(
                ctx_for(session, 0), _body(sale_id, line_id, 1, key)
            )

        results = _run(app_engine, [attempt] * 3)
        assert all(r[0] == "ok" for r in results.values()), results
        assert sorted(r[2] for r in results.values()) == [False, False, True]
        assert len({r[1] for r in results.values()}) == 1
        with Session(app_engine) as check:
            (ret,) = check.scalars(select(Return).where(Return.store_id == store_id)).all()
            assert ret.receipt_code == "T1-R000002"
            assert check.get(TillCounter, who[0][0]).next_receipt_number == 3
            moves = check.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(
                    StockMovement.store_id == store_id,
                    StockMovement.movement_type == "customer_return",
                )
            )
            assert moves == 1
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
