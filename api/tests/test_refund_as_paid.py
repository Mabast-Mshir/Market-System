"""Refunds go back the way the customer paid: a sale paid with store credit, a gift card or
points gives cash only up to its cash part, unless a supervisor approves more."""

import threading
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from factories import assert_purged, make_pin_user, purge_store, system_ctx
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_basket_promotions import promo
from test_customers import attach, enrol
from test_gift_cards import CARD_A, CARD_B, gift, loaded, register, sell_load
from test_loyalty import POINTS_TENDER, _world, give, pts
from test_returns import MAX, SUE, nothing_returned, refund
from test_sales import add, card, cash, complete, err, product
from test_store_credit import TENDERS, credit, credited, no_receipt, note_of, sell, settings

from supermarket.auth.models import RolePermission
from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.sale_service import TenderBody
from supermarket.core.context import Ctx
from supermarket.core.errors import DomainError
from supermarket.customers import service as customers
from supermarket.returns import service as return_service
from supermarket.returns.models import Return
from supermarket.returns.service import ReturnBody
from supermarket.shifts.models import DrawerEntry

CREDIT_AS_CASH = "refunds.credit_as_cash"
ONE = [(0, 1, "sellable")]


def limits(client, sale):
    r = client.get(f"/api/sales/{sale['id']}/returnable")
    assert r.status_code == 200, r.text
    return r.json()["refund_limits"]


def open_(cash_max, **methods):
    return {
        "cash_max_minor": cash_max,
        "methods": [{"method": m, "remaining_minor": n} for m, n in methods.items()],
    }


def needs_approval(r, cash_max, **methods):
    e = err(r, 403, "approval_required")
    assert e["details"] == {"permission": CREDIT_AS_CASH, **open_(cash_max, **methods)}


def ok(r):
    assert r.status_code == 201, r.text
    return r.json()


def drop_permission(db, role, permission):
    db.execute(
        text("delete from role_permissions where role_code = :r and permission = :p"),
        {"r": role, "p": permission},
    )


def gift_split(db, clock, client, *, on_card=2000, in_cash=1000):
    """A 3 x 10.00 sale: 20.00 by gift card, 10.00 in cash."""
    store, till, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "10.00")
    sell_load(client, CARD_A, 5000)
    return store, till, sell(client, p, 3, [gift(CARD_A, on_card), cash(in_cash)])


def note_sale(db, clock, client, **kw):
    """A 2 x 5.00 sale paid with a 10.00 credit note."""
    store, till, _ = credited(db, clock, client, **kw)
    p = product(db, clock, store, "SOAP", "5.00")
    note = note_of(db, ok(no_receipt(client, p, 2))["id"])
    return store, till, note, sell(client, p, 2, [credit(note.code, 1000)])


@pytest.mark.parametrize("setting", ["no_receipt", "off"])
def test_note_paid_sale_refunds_to_store_credit_not_cash(client, db, clock, setting):
    store, _, old, sale = note_sale(db, clock, client)
    settings(db, clock, store, store_credit_refunds=setting)
    assert limits(client, sale) == open_(0, store_credit=1000)
    needs_approval(refund(client, sale, ONE, approval=None), 0, store_credit=1000)
    # whatever the setting says; a new note, as the old one's code is unknown
    note = note_of(db, ok(refund(client, sale, ONE, method="store_credit"))["id"])
    assert note.id != old.id
    assert (note.kind, note.balance_minor, old.balance_minor) == ("store_credit", 500, 0)
    assert limits(client, sale) == open_(0, store_credit=500)
    ok(refund(client, sale, ONE, method="store_credit"))
    assert limits(client, sale) == open_(0)


def test_store_credit_capped_at_what_was_paid_that_way(client, db, clock):
    store, _, _ = credited(db, clock, client)
    p = product(db, clock, store, "SOAP", "5.00")
    note = note_of(db, ok(no_receipt(client, p, 1))["id"])
    sale = sell(client, p, 3, [credit(note.code, 500), cash(1000)])
    assert limits(client, sale) == open_(1000, store_credit=500)
    two = [(0, 2, "sellable")]
    e = err(refund(client, sale, two, method="store_credit"), 409, "refund_over_tender")
    assert e["details"] == {"method": "store_credit", "available_minor": 500}
    # "always": not capped, so all of the goods may go to a note
    settings(db, clock, store, store_credit_refunds="always")
    assert limits(client, sale) == open_(1000, store_credit=1500)
    ok(refund(client, sale, two, method="store_credit"))
    assert limits(client, sale) == open_(1000, store_credit=500)


def test_gift_card_sale_cash_needs_approval(client, db, clock):
    store, till, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "5.00")
    sell_load(client, CARD_A, 1000)
    sale = sell(client, p, 2, [gift(CARD_A, 1000)])
    assert limits(client, sale) == open_(0, gift_card=1000)
    # asked for by name before refunds.issue, so the supervisor sees what they approve
    needs_approval(refund(client, sale, ONE, approval=None), 0, gift_card=1000)
    # a supervisor whose role lacks it is asked for someone who may
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    needs_approval(refund(client, sale, ONE), 0, gift_card=1000)
    nothing_returned(db, till, numbers=3)
    # back to the card needs no such permission
    ok(refund(client, sale, ONE, method="gift_card", code=CARD_A))
    assert limits(client, sale) == open_(0, gift_card=500)
    ok(refund(client, sale, ONE, approval=MAX))


def test_split_sale_allows_cash_up_to_the_cash_part(client, db, clock):
    _, _, sale = gift_split(db, clock, client)
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    assert limits(client, sale) == open_(1000, gift_card=2000)
    needs_approval(refund(client, sale, [(0, 2, "sellable")]), 1000, gift_card=2000)
    ok(refund(client, sale, ONE))  # exactly the cash part
    assert limits(client, sale) == open_(0, gift_card=2000)
    needs_approval(refund(client, sale, ONE), 0, gift_card=2000)
    ok(refund(client, sale, [(0, 2, "sellable")], method="gift_card", code=CARD_A))
    assert limits(client, sale) == open_(0)


@pytest.mark.parametrize("status", ["lost", "blocked", "expired"])
def test_supervisor_approves_cash_when_the_card_is_lost(client, db, clock, status):
    _, _, sale = gift_split(db, clock, client)
    if status == "blocked":
        db.execute(text("update stored_value_accounts set status = 'blocked'"))
    elif status == "expired":
        db.execute(text("update stored_value_accounts set expires_at = :n"), {"n": clock.now()})
    db.expire_all()
    # a blocked or expired card cannot take money back, so it is not offered
    methods = {"gift_card": 2000} if status == "lost" else {}
    assert limits(client, sale) == open_(1000, **methods)
    lines = [(0, 3, "sellable")]
    needs_approval(refund(client, sale, lines, approval=None), 1000, **methods)
    out = ok(refund(client, sale, lines, approval=SUE))
    sue = db.scalar(text("select id from users where username = 'sue'"))
    assert (out["method"], out["refund_minor"], out["approved_by"]) == ("cash", 3000, str(sue))
    paid = db.scalar(select(DrawerEntry.amount_minor).where(DrawerEntry.kind == "refund"))
    assert paid == -3000


def test_one_usable_card_of_two_keeps_the_method_open(client, db, clock):
    store, _, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "10.00")
    sell_load(client, CARD_A, 1000)
    sell_load(client, CARD_B, 1000)
    sale = sell(client, p, 2, [gift(CARD_A, 1000), gift(CARD_B, 1000)])
    block = text("update stored_value_accounts set status = 'blocked' where code = :c")
    db.execute(block, {"c": CARD_A})
    assert limits(client, sale) == open_(0, gift_card=2000)
    db.execute(block, {"c": CARD_B})
    assert limits(client, sale) == open_(0)


def test_repeated_partial_returns_cannot_pass_the_cash_limit(client, db, clock):
    store, _, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "SOAP", "4.00")
    sell_load(client, CARD_A, 5000)
    sale = sell(client, p, 6, [gift(CARD_A, 1400), cash(1000)])  # 24.00
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    assert ok(refund(client, sale, ONE))["refund_minor"] == 400
    ok(refund(client, sale, ONE))
    assert limits(client, sale) == open_(200, gift_card=1400)
    needs_approval(refund(client, sale, ONE), 200, gift_card=1400)
    # a manager approves cash above the limit: it counts, and the limit stays at 0
    ok(refund(client, sale, ONE, approval=MAX))
    assert limits(client, sale) == open_(0, gift_card=1200)  # 12.00 of goods are left
    ok(refund(client, sale, ONE, method="gift_card", code=CARD_A))
    assert limits(client, sale) == open_(0, gift_card=800)  # and never grows back
    needs_approval(refund(client, sale, ONE), 0, gift_card=800)


def test_card_refunds_use_up_the_cash_part(client, db, clock):
    store, _, _ = credited(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "10.00")
    sell_load(client, CARD_A, 5000)
    sale = sell(client, p, 3, [gift(CARD_A, 2000), card(1000, "AUTH-1")])
    assert limits(client, sale) == open_(1000, gift_card=2000)
    ok(refund(client, sale, ONE, method="card", reference="R1"))
    assert limits(client, sale) == open_(0, gift_card=2000)
    needs_approval(refund(client, sale, ONE, approval=None), 0, gift_card=2000)


def test_cash_only_sale_unchanged(client, db, clock):
    store, _, _ = credited(db, clock, client)
    p = product(db, clock, store, "SOAP", "5.00")
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    sale = sell(client, p, 2, [cash(1000)])
    assert limits(client, sale) == {"cash_max_minor": None, "methods": []}
    e = err(refund(client, sale, ONE, approval=None), 403, "approval_required")
    assert e["details"] == {"permission": "refunds.issue"}
    err(refund(client, sale, ONE, method="store_credit"), 422, "method_not_allowed")
    ok(refund(client, sale, ONE))
    # a sale paid by bank card may still be refunded in cash, and so may a no-receipt return
    sale = sell(client, p, 1, [card(500, "AUTH-1")])
    assert limits(client, sale)["cash_max_minor"] is None
    ok(refund(client, sale, ONE))
    ok(no_receipt(client, p, 1, method="cash"))


def test_large_and_credit_as_cash_need_one_approver_with_both(client, db, clock):
    store, till, sale = gift_split(db, clock, client)
    settings(db, clock, store, refund_limit_minor=1500)
    lines = [(0, 2, "sellable")]
    # the credit part is named first, then the supervisor (who may do that) is escalated
    needs_approval(refund(client, sale, lines, approval=None), 1000, gift_card=2000)
    e = err(refund(client, sale, lines, approval=SUE), 403, "approval_required")
    assert e["details"] == {"permission": "refunds.large"}
    # someone with refunds.large but not the other is refused too
    db.add_all(
        RolePermission(role_code="stock_clerk", permission=p)
        for p in ("refunds.issue", "refunds.large")
    )
    make_pin_user(db, clock, store, role_code="stock_clerk", username="aud")
    aud = {"username": "aud", "pin": "4821"}
    needs_approval(refund(client, sale, lines, approval=aud), 1000, gift_card=2000)
    nothing_returned(db, till, numbers=3)
    out = ok(refund(client, sale, lines, approval=MAX))  # a manager holds both
    manager = db.scalar(text("select id from users where username = 'max'"))
    assert out["approved_by"] == str(manager)


def test_points_sale_and_a_deleted_member(client, db, clock):
    store, _, _ = credited(
        db, clock, client, tenders=[*TENDERS, POINTS_TENDER], loyalty_enabled=True
    )
    p = product(db, clock, store, "TOWEL", "3.00")
    member = enrol(client, phone="07700900123")
    give(db, clock, store, member["id"], 300)
    attach(client, member["id"])
    sale = sell(client, p, 2, [pts(300), cash(300)])
    assert limits(client, sale) == open_(300, points=300)
    ok(refund(client, sale, ONE))
    needs_approval(refund(client, sale, ONE, approval=None), 0, points=300)
    customers.delete_customer(system_ctx(db, clock, store.id), UUID(member["id"]), "asked")
    db.expire_all()
    assert limits(client, sale) == open_(0)
    err(refund(client, sale, ONE, method="points"), 422, "method_not_allowed")
    needs_approval(refund(client, sale, ONE, approval=None), 0)
    ok(refund(client, sale, ONE))  # cash, approved


def test_free_lines_and_card_loads_in_the_sale(client, db, clock):
    store, _, _ = credited(db, clock, client)
    register(db, clock, store)
    towel = product(db, clock, store, "TOWEL", "5.00")
    gum = product(db, clock, store, "GUM", "1.00")
    promo(db, clock, store, "percent_off", products=[gum], percent_bp=10000)
    sell_load(client, CARD_A, 1000)
    # 2 towels (one by gift card), a free gum and 7.00 loaded on another card, paid in cash
    add(client, towel, 2)
    add(client, gum)
    b = loaded(client, CARD_B, 700)
    sale = ok(complete(client, b, [gift(CARD_A, 500), cash(1200)]))
    assert (sale["total_minor"], sale["card_loads_minor"]) == (1700, 700)
    # the load is not goods, so its cash is not part of what may come back
    assert limits(client, sale) == open_(500, gift_card=500)
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    ok(refund(client, sale, ONE))
    needs_approval(refund(client, sale, ONE), 0, gift_card=500)
    free = ok(refund(client, sale, [(1, 1, "sellable")]))  # 0.00 is never above the limit
    assert free["refund_minor"] == 0


def test_limit_is_before_cash_rounding(client, db, clock):
    store, _, _ = credited(db, clock, client, cash_rounding_minor=25)
    register(db, clock, store)
    p = product(db, clock, store, "ODD", "5.10")
    sell_load(client, CARD_A, 1000)
    sale = sell(client, p, 2, [gift(CARD_A, 510), cash(500)])  # 5.10 rounded to 5.00
    drop_permission(db, "supervisor", CREDIT_AS_CASH)
    assert limits(client, sale) == open_(510, gift_card=510)
    out = ok(refund(client, sale, ONE))
    assert (out["refund_minor"], out["cash_rounding_minor"]) == (510, -10)
    assert limits(client, sale) == open_(0, gift_card=510)


def test_method_removed_from_the_settings_is_not_open(client, db, clock):
    store, _, _, sale = note_sale(db, clock, client)
    tenders = [t for t in TENDERS if t["code"] != "store_credit"]
    settings(db, clock, store, tenders=tenders)
    assert limits(client, sale) == open_(0)  # still a credit sale
    err(refund(client, sale, ONE, method="store_credit"), 422, "method_not_allowed")
    needs_approval(refund(client, sale, ONE, approval=None), 0)


def test_replay_answers_the_stored_cash_refund(client, db, clock):
    _, _, sale = gift_split(db, clock, client)
    key = uuid4()
    first = ok(refund(client, sale, [(0, 3, "sellable")], key=key))
    again = refund(client, sale, [(0, 3, "sellable")], key=key, approval=None)
    assert (again.status_code, again.json()["id"]) == (200, first["id"])


def test_two_tills_cannot_both_take_the_cash_part(app_engine, owner_engine, clock):
    """Both pass the unlocked check (1.00 of cash is left), then meet at the sale's lock."""
    store_id = None
    skus = ("RPAID-A",)
    try:
        store_id, who, baskets, ctx_for, member_id = _world(app_engine, clock, "RPAID", 200)

        def till_ctx(session, i) -> Ctx:
            may = frozenset({"till.sell", "refunds.issue"})
            return replace(ctx_for(session, i), permissions=may)

        with Session(app_engine) as s:  # 3 x 1.00: 2.00 in points, 1.00 in cash
            ctx = ctx_for(s, 0)
            (line,) = basket_service.lines_of(s, baskets[0])
            basket_service.add_product(ctx, line.product_id, 2)
            sale, _ = sale_service.complete_basket(
                ctx,
                basket_id=baskets[0],
                idempotency_key=uuid4(),
                tenders=[
                    TenderBody(method="points", amount_minor=200),
                    TenderBody(method="cash", amount_minor=100),
                ],
                expected_total_minor=300,
            )
            s.commit()
            sale_id = sale.id
            # one line of 1 and one of 2: each till returns one unit of the second
            line_id = sale_service.lines_of_sale(ctx, sale_id)[1].id
        barrier = threading.Barrier(2, timeout=10)
        real_shift = return_service.require_own_shift

        def meet(*args, **kw):
            barrier.wait()  # both are past the preview and its approval check
            return real_shift(*args, **kw)

        results: dict[int, tuple] = {}

        def racer(i):
            try:
                with Session(app_engine) as session:
                    ret, _ = return_service.create_return(
                        till_ctx(session, i),
                        ReturnBody(
                            idempotency_key=uuid4(),
                            sale_id=sale_id,
                            lines=[
                                {"sale_line_id": line_id, "quantity": 1, "disposition": "sellable"}
                            ],
                            method="cash",
                        ),
                    )
                    session.commit()
                    results[i] = ("ok", ret.id)
            except DomainError as exc:
                results[i] = ("error", exc.status, exc.code, exc.details)
            except Exception as exc:  # noqa: BLE001
                results[i] = ("crash", repr(exc))

        with patch.object(return_service, "require_own_shift", meet):
            threads = [threading.Thread(target=racer, args=(i,), daemon=True) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
                assert not t.is_alive(), "a return hung"
        outcomes = sorted(results.values(), key=lambda o: o[0])
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        details = {"permission": CREDIT_AS_CASH, **open_(0, points=200)}
        assert outcomes[0][1:] == (403, "approval_required", details)
        with Session(app_engine) as check:
            paid = select(func.count()).where(Return.store_id == store_id, Return.is_cash)
            assert check.scalar(paid) == 1
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
