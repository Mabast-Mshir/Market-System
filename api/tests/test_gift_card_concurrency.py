"""Two tills spending the same gift card at once never take more than it holds (Review Focus
1): the card row is locked (lock order step 7) and its balance checked under the lock."""

import threading
import time
from unittest.mock import patch
from uuid import uuid4

from factories import (
    assert_purged,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    make_user,
    purge_store,
    set_price,
    system_ctx,
)
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_gift_cards import TENDERS

from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale
from supermarket.checkout.sale_service import TenderBody
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.checkout.tills_models import TillCounter
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import DomainError
from supermarket.shifts.service import open_shift
from supermarket.stock.models import StockMovement
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry

CODE = "RACE-CARD-0001"


def _world(app_engine, clock, code):
    """A committed store with two tills, each with an open shift and a basket holding one 6.00
    product, and an active gift card holding 10.00 (sold on the first till)."""
    with Session(app_engine) as s:
        store = make_store(s, clock, code=code)
        ctx = system_ctx(s, clock, store.id)
        update_checkout_settings(ctx, CheckoutSettingsPatch(denominations=[100], tenders=TENDERS))
        p = make_product(s, clock, store, sku=f"{code}-A")
        set_price(s, clock, store, p, "6.00")
        manager = make_user(s, clock, store, role_code="manager", username=f"g{code}m")
        stored_value.register_batch(
            Ctx(
                session=s,
                clock=clock,
                actor=Actor(manager.id, manager.username, "backoffice"),
                store_id=store.id,
            ),
            "race",
            [CODE],
        )
        who = []
        for i in range(2):
            till, _ = make_till(s, clock, store, code=f"T{i + 1}")
            user = make_pin_user(s, clock, store, role_code="cashier", username=f"g{code}{i}")
            who.append((till.id, user.id, user.username))
        s.commit()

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

        for i in range(2):
            open_shift(ctx_for(s, i), opening_float_minor=0, counts=None)
        sold = basket_service.add_card_load(ctx_for(s, 0), CODE, 1000)
        sale_service.complete_basket(
            ctx_for(s, 0),
            basket_id=sold.id,
            idempotency_key=uuid4(),
            tenders=[TenderBody(method="cash", amount_minor=1000)],
            expected_total_minor=1000,
        )
        baskets = [basket_service.add_product(ctx_for(s, i), p.id, 1).id for i in range(2)]
        s.commit()
        return store.id, who, baskets, ctx_for


def _wait_until_blocked(app_engine, pid, timeout=10.0):
    deadline = time.monotonic() + timeout
    with app_engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                text("select wait_event_type from pg_stat_activity where pid = :p"), {"p": pid}
            ).scalar()
            if waiting == "Lock":
                return
            conn.rollback()
            time.sleep(0.02)
    raise AssertionError("the other completion never waited for the card's lock")


def test_concurrent_redemptions_never_overspend(app_engine, owner_engine, clock):
    """6.00 + 6.00 from a card holding 10.00: exactly one sale goes through. The overlap is
    forced: whichever completion locks the card first holds the lock until the other one is
    seen waiting for it, so both have read the card before either writes."""
    store_id = None
    skus = ("GRACE-A",)
    try:
        store_id, who, baskets, ctx_for = _world(app_engine, clock, "GRACE")
        barrier = threading.Barrier(2, timeout=10)
        pids: dict[int, int] = {}
        results: dict[int, tuple] = {}
        first = threading.Lock()
        holder: list[int] = []
        real_lock = stored_value.lock_accounts

        def lock_and_hold(session, ids):
            cards = real_lock(session, ids)
            me = int(threading.current_thread().name)
            with first:
                go_first = not holder
                if go_first:
                    holder.append(me)
            if go_first:
                _wait_until_blocked(app_engine, pids[1 - me])
            return cards

        def racer(i):
            try:
                with Session(app_engine) as session:
                    pids[i] = session.execute(text("select pg_backend_pid()")).scalar_one()
                    barrier.wait()
                    sale, _ = sale_service.complete_basket(
                        ctx_for(session, i),
                        basket_id=baskets[i],
                        idempotency_key=uuid4(),
                        tenders=[TenderBody(method="gift_card", amount_minor=600, code=CODE)],
                        expected_total_minor=600,
                    )
                    session.commit()
                    results[i] = ("ok", sale.id)
            except DomainError as exc:
                results[i] = ("error", exc.status, exc.code, exc.details)
            except Exception as exc:  # noqa: BLE001
                results[i] = ("crash", repr(exc))

        with patch.object(stored_value, "lock_accounts", lock_and_hold):
            threads = [
                threading.Thread(target=racer, args=(i,), name=str(i), daemon=True)
                for i in range(2)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
                assert not t.is_alive(), "a completion hung"
        assert len(holder) == 1, "the card lock was never taken"
        outcomes = sorted(results.values(), key=lambda o: o[0])
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        assert outcomes[0][1:] == (409, "stored_value_insufficient", {"balance_minor": 400})
        winner = next(i for i, r in results.items() if r[0] == "ok")
        assert winner == holder[0]  # the one that locked first spent the money
        loser = 1 - winner
        with Session(app_engine) as check:
            card = check.scalar(select(StoredValueAccount).where(StoredValueAccount.code == CODE))
            assert card.balance_minor == 400
            kinds = check.scalars(
                select(StoredValueEntry.kind)
                .where(StoredValueEntry.account_id == card.id)
                .order_by(StoredValueEntry.created_at, StoredValueEntry.id)
            ).all()
            assert kinds == ["issued", "redeemed"]
            assert stored_value.verify_stored_value_ledger(check.connection()) == []
            # the loser wrote nothing: no sale, no receipt number, no stock, basket still open
            sales = check.scalars(select(Sale.id).where(Sale.store_id == store_id)).all()
            assert len(sales) == 2  # the card's own sale and the winner's
            assert check.get(Basket, baskets[loser]).status == "open"
            expected_counter = 2 if loser == 0 else 1  # the first till also sold the card
            assert check.get(TillCounter, who[loser][0]).next_receipt_number == expected_counter
            moves = check.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(StockMovement.store_id == store_id)
            )
            assert moves == 1
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
