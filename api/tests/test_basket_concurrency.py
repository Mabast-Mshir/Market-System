import threading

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
from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.checkout import basket_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import DomainError
from supermarket.shifts.service import open_shift


def test_two_tills_resume_same_basket_one_wins(app_engine, owner_engine, clock):
    store_id = None
    skus = ("RACE",)
    try:
        with Session(app_engine) as setup:
            store = make_store(setup, clock, code="BRACE")
            store_id = store.id
            update_checkout_settings(
                system_ctx(setup, clock, store.id), CheckoutSettingsPatch(denominations=[100])
            )
            product = make_product(setup, clock, store, sku="RACE")
            set_price(setup, clock, store, product, "1.00")
            who = []
            for code, name in (("T1", "one"), ("T2", "two"), ("T3", "three")):
                till, _ = make_till(setup, clock, store, code=code)
                user = make_pin_user(setup, clock, store, role_code="cashier", username=name)
                who.append((till.id, user.id, name))
            setup.commit()
            product_id = product.id

            def ctx_for(session, i):
                till_id, user_id, name = who[i]
                return Ctx(
                    session=session,
                    clock=clock,
                    actor=Actor(user_id, name, "till"),
                    store_id=store_id,
                    permissions=frozenset({"till.sell"}),
                    till_id=till_id,
                )

            for i in range(3):
                open_shift(ctx_for(setup, i), opening_float_minor=0, counts=None)
            setup.commit()
            owner_ctx = ctx_for(setup, 0)
            basket_service.add_product(owner_ctx, product_id, 2)
            basket_id = basket_service.suspend(owner_ctx).id
            setup.commit()

        barrier = threading.Barrier(2, timeout=10)
        results: dict[int, object] = {}

        def racer(i):
            try:
                with Session(app_engine) as session:
                    ctx = ctx_for(session, i)
                    barrier.wait()
                    basket = basket_service.resume(ctx, basket_id)
                    session.commit()
                    results[i] = ("ok", basket.till_id)
            except DomainError as exc:
                results[i] = ("error", exc.status, exc.code)
            except Exception as exc:  # noqa: BLE001
                results[i] = ("crash", repr(exc))

        threads = [threading.Thread(target=racer, args=(i,), daemon=True) for i in (1, 2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
            assert not t.is_alive(), "a resume hung"
        outcomes = sorted(results.values(), key=lambda r: r[0])
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        assert outcomes[0][1:] == (409, "basket_taken")
        winner = next(i for i, r in results.items() if r[0] == "ok")
        with Session(app_engine) as check:
            basket = check.execute(select(Basket)).scalar_one()
            assert basket.status == "open" and basket.till_id == who[winner][0]
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
