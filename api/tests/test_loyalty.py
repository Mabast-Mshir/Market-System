"""Loyalty points: earning on a member's sale, redemption as a tender, reversal on returns,
expiry, deletion and the ledger check."""

import threading
from datetime import date, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from factories import (
    assert_purged,
    assert_replay,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    purge_store,
    set_price,
    system_ctx,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session
from test_basket_promotions import promo
from test_customers import attach, enrol
from test_ops_jobs import RolledBackEngine
from test_returns import refund, staff
from test_sales import add, cash, complete, err, nothing_written, product, setup
from test_z_report import check_identity

from supermarket.audit.models import AuditLog
from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale, SalePayment
from supermarket.checkout.sale_service import ManualSaleBody, TenderBody
from supermarket.checkout.settings_models import DEFAULT_TENDERS
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    get_checkout_settings,
    update_checkout_settings,
)
from supermarket.checkout.tills_models import TillCounter
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import Conflict, DomainError, ValidationFailed
from supermarket.customers import loyalty
from supermarket.customers import service as customers
from supermarket.customers.models import LoyaltyAccount, LoyaltyEntry
from supermarket.fiscal import active_module
from supermarket.ops import jobs
from supermarket.reports.z_report import z_report
from supermarket.returns.models import Return
from supermarket.shifts.service import open_shift
from supermarket.stock.models import StockMovement

POINTS_TENDER = {"code": "points", "kind": "points", "label": {"en": "Points", "ar": "نقاط"}}
TENDERS = [*DEFAULT_TENDERS, POINTS_TENDER]


def loyal(db, clock, client, **settings):
    """A store with loyalty on (1 point per 1.00, 100 points worth 1.00) and a points tender."""
    settings.setdefault("loyalty_enabled", True)
    return setup(db, clock, client, tenders=TENDERS, **settings)


def pts(amount):
    return {"method": "points", "amount_minor": amount}


def give(db, clock, store, customer_id, points, reason="opening balance"):
    ctx = system_ctx(db, clock, store.id)
    return loyalty.adjust_points(ctx, UUID(customer_id), points, reason, uuid4())[0]


def account(db, customer_id):
    db.expire_all()
    return db.get(LoyaltyAccount, UUID(customer_id))


def entries(db, customer_id):
    db.expire_all()
    return [
        (e.kind, e.points, e.balance_after)
        for e in db.scalars(
            select(LoyaltyEntry)
            .where(LoyaltyEntry.customer_id == UUID(customer_id))
            .order_by(LoyaltyEntry.created_at, LoyaltyEntry.id)
        )
    ]


def sell(client, p, quantity, tenders, customer=None):
    if customer is not None:
        attach(client, customer["id"])
    b = add(client, p, quantity)
    r = complete(client, b, tenders)
    assert r.status_code == 201, r.text
    return r.json()


def test_sale_earns_points_on_goods_minus_points_tender(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    p = product(db, clock, store, "OIL", "12.50")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000)  # 12.50 -> 11.25
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 500)
    sale = sell(client, p, 1, [pts(300), cash(825)], c)
    assert sale["total_minor"] == 1125 and sale["change_minor"] == 0
    # earned on 11.25 - 3.00 = 8.25 -> 8 points (floored)
    assert entries(db, c["id"]) == [
        ("adjusted", 500, 500),
        ("redeemed", -300, 200),
        ("earned", 8, 208),
    ]
    acct = account(db, c["id"])
    assert acct.balance == 208 and acct.last_activity_at == clock.now()
    rows = db.scalars(select(LoyaltyEntry).where(LoyaltyEntry.sale_id == UUID(sale["id"]))).all()
    assert {r.kind for r in rows} == {"redeemed", "earned"}
    pay = db.scalar(
        select(SalePayment).where(
            SalePayment.sale_id == UUID(sale["id"]), SalePayment.method == "points"
        )
    )
    assert (pay.amount_minor, pay.is_cash, pay.reference) == (300, False, "300 pts")
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "sale.complete"))
    assert audit.after["points"] == {"redeemed": 300, "earned": 8}
    # no member: nothing earned, no account made
    other = sell(client, p, 1, [cash(1125)])
    assert db.scalar(select(LoyaltyEntry).where(LoyaltyEntry.sale_id == UUID(other["id"]))) is None
    # loyalty off: a member's sale earns nothing
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(loyalty_enabled=False)
    )
    sell(client, p, 1, [cash(1125)], c)
    assert account(db, c["id"]).balance == 208


def test_points_tender_needs_member_and_balance(client, db, clock):
    # 100 points buy 5.00 (1 point = 0.05); at least 50 points per use
    store, till, _ = loyal(db, clock, client, redeem_value_minor=500, min_redeem_points=50)
    p = product(db, clock, store, "RICE", "10.00")
    b = add(client, p, 1)
    err(complete(client, b, [pts(500), cash(500)]), 422, "customer_required")
    c = enrol(client, phone="07700900123")
    attach(client, c["id"])
    err(complete(client, b, [pts(251), cash(749)]), 422, "points_amount_invalid")
    err(complete(client, b, [pts(200), cash(800)]), 422, "points_below_minimum")
    err(complete(client, b, [pts(1500)]), 422, "non_cash_over_total")  # no change on points
    # no account yet: balance 0
    e = err(complete(client, b, [pts(500), cash(500)]), 409, "points_insufficient")
    assert e["details"] == {"balance": 0}
    nothing_written(db, till, p, UUID(b["id"]))
    assert account(db, c["id"]) is None  # the lazily made account was rolled back
    give(db, clock, store, c["id"], 60)
    e = err(complete(client, b, [pts(500), cash(500)]), 409, "points_insufficient")
    assert e["details"] == {"balance": 60}
    give(db, clock, store, c["id"], 40)
    r = complete(client, b, [pts(500), cash(500)])
    assert r.status_code == 201, r.text
    # spent 100, earned on 10.00 - 5.00 = 5 points
    assert account(db, c["id"]).balance == 5
    # loyalty switched off: points cannot be spent
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(loyalty_enabled=False)
    )
    attach(client, c["id"])
    b = add(client, p, 1)
    err(complete(client, b, [pts(500), cash(500)]), 422, "loyalty_disabled")
    # a member deleted while on the basket counts as absent (R21)
    customers.delete_customer(system_ctx(db, clock, store.id), UUID(c["id"]), "asked")
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(loyalty_enabled=True)
    )
    err(complete(client, b, [pts(500), cash(500)]), 422, "customer_required")


def test_manual_sale_refuses_points(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    update_checkout_settings(ctx, CheckoutSettingsPatch(tenders=TENDERS, loyalty_enabled=True))
    p = make_product(db, clock, store, sku="TEA")
    body = ManualSaleBody(
        idempotency_key=uuid4(),
        occurred_at=clock.now(),
        lines=[{"product_id": p.id, "quantity": 1, "unit_price_minor": 100}],
        tenders=[TenderBody(method="points", amount_minor=100)],
        note="paper slip 12",
    )
    with pytest.raises(ValidationFailed) as e:
        sale_service.create_manual_sale(ctx, body)
    assert e.value.code == "customer_required"  # R7: no loyalty on manual sales


def _world(app_engine, clock, code, opening=100):
    """A committed store with two tills, each with an open shift and a basket holding one 1.00
    product, and the same member on both baskets (`opening` points; 0: no account yet)."""
    with Session(app_engine) as s:
        store = make_store(s, clock, code=code)
        ctx = system_ctx(s, clock, store.id)
        update_checkout_settings(
            ctx,
            CheckoutSettingsPatch(denominations=[100], tenders=TENDERS, loyalty_enabled=True),
        )
        p = make_product(s, clock, store, sku=f"{code}-A")
        set_price(s, clock, store, p, "1.00")
        # a card code too: clearing it on delete changes a key column (fix round 2)
        member = customers.create_customer(
            ctx, customers.CustomerIn(name="Race", phone="07700900999", card_code=f"{code}CARD")
        )
        if opening:
            loyalty.adjust_points(ctx, member.id, opening, "opening balance", uuid4())
        who = []
        for i in range(2):
            till, _ = make_till(s, clock, store, code=f"T{i + 1}")
            user = make_pin_user(s, clock, store, role_code="cashier", username=f"l{code}{i}")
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

        baskets = []
        for i in range(2):
            open_shift(ctx_for(s, i), opening_float_minor=0, counts=None)
            basket_service.add_product(ctx_for(s, i), p.id, 1)
            baskets.append(basket_service.attach_customer(ctx_for(s, i), member.id).id)
        s.commit()
        return store.id, who, baskets, ctx_for, member.id


def test_concurrent_points_redemption_one_wins(app_engine, owner_engine, clock):
    store_id = None
    skus = ("PTRACE-A",)
    try:
        store_id, who, baskets, ctx_for, member_id = _world(app_engine, clock, "PTRACE")
        barrier = threading.Barrier(2, timeout=10)
        results: dict[int, tuple] = {}

        def racer(i):
            try:
                with Session(app_engine) as session:
                    barrier.wait()
                    sale, _ = sale_service.complete_basket(
                        ctx_for(session, i),
                        basket_id=baskets[i],
                        idempotency_key=uuid4(),
                        tenders=[TenderBody(method="points", amount_minor=100)],
                        expected_total_minor=100,
                    )
                    session.commit()
                    results[i] = ("ok", sale.id)
            except DomainError as exc:
                results[i] = ("error", exc.status, exc.code, exc.details)
            except Exception as exc:  # noqa: BLE001
                results[i] = ("crash", repr(exc))

        threads = [threading.Thread(target=racer, args=(i,), daemon=True) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
            assert not t.is_alive(), "a completion hung"
        outcomes = sorted(results.values(), key=lambda o: o[0])
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        assert outcomes[0][1:] == (409, "points_insufficient", {"balance": 0})
        winner = next(i for i, r in results.items() if r[0] == "ok")
        loser = 1 - winner
        with Session(app_engine) as check:
            sales = check.scalars(select(Sale).where(Sale.store_id == store_id)).all()
            assert [s.id for s in sales] == [results[winner][1]]
            assert check.get(LoyaltyAccount, member_id).balance == 0
            kinds = check.scalars(
                select(LoyaltyEntry.kind)
                .where(LoyaltyEntry.customer_id == member_id)
                .order_by(LoyaltyEntry.created_at, LoyaltyEntry.id)
            ).all()
            assert kinds == ["adjusted", "redeemed"]  # nothing earned: points paid it all
            # the loser wrote nothing: no receipt number, no stock, basket still open
            assert check.get(TillCounter, who[loser][0]).next_receipt_number == 1
            assert check.get(Basket, baskets[loser]).status == "open"
            moves = check.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(StockMovement.store_id == store_id)
            )
            assert moves == 1
            assert loyalty.verify_points_ledger(check.connection()) == []
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))


def test_return_reverses_points_and_can_go_negative(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "SOAP", "3.33")
    q = product(db, clock, store, "GUM", "0.09")
    c = enrol(client, phone="07700900123")
    sale = sell(client, p, 3, [cash(999)], c)  # 9.99 earns 9
    assert account(db, c["id"]).balance == 9
    sell(client, q, 1, [pts(9)], c)  # spend all 9 (earns nothing: points paid it)
    assert account(db, c["id"]).balance == 0
    for expected_balance in (-3, -6, -9):  # each unit back takes floor(9 * 333 / 999) = 3
        r = refund(client, sale, [(0, 1, "sellable")])
        assert r.status_code == 201, r.text
        assert account(db, c["id"]).balance == expected_balance
    reversed_ = db.scalars(select(LoyaltyEntry).where(LoyaltyEntry.kind == "reversed")).all()
    assert sum(e.points for e in reversed_) == -9  # exactly what the sale earned
    assert all(e.return_id is not None for e in reversed_)
    ret = db.scalar(select(AuditLog).where(AuditLog.action == "refund.issue"))
    assert ret.after["points"] == {"reversed": 3, "refunded": 0}
    # a negative balance cannot be spent
    attach(client, c["id"])
    b = add(client, q, 1)
    e = err(complete(client, b, [pts(9)]), 409, "points_insufficient")
    assert e["details"] == {"balance": -9}
    # but the member still earns
    r = complete(client, b, [cash(9)])
    assert r.status_code == 201
    sell(client, p, 1, [cash(333)], c)
    assert account(db, c["id"]).balance == -6
    # an adjustment may lift a negative balance, but never take one lower (R25)
    give(db, clock, store, c["id"], 2)
    with pytest.raises(Conflict) as exc:
        give(db, clock, store, c["id"], -1)
    assert (exc.value.code, exc.value.details) == ("points_insufficient", {"balance": -4})


def test_refund_to_points_only_when_sale_used_points(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "TOWEL", "3.00")
    c = enrol(client, phone="07700900123")
    cash_sale = sell(client, p, 1, [cash(300)], c)
    err(refund(client, cash_sale, [(0, 1, "sellable")], method="points"), 422, "method_not_allowed")
    give(db, clock, store, c["id"], 300 - 3)  # 300 with what the cash sale earned
    sale = sell(client, p, 2, [pts(300), cash(300)], c)  # earns 3 on 6.00 - 3.00
    assert account(db, c["id"]).balance == 3
    r = refund(client, sale, [(0, 1, "sellable")], method="points", reference="ignored")
    assert r.status_code == 201, r.text
    ret = db.get(Return, UUID(r.json()["id"]))
    assert (ret.method, ret.is_cash, ret.refund_minor, ret.reference) == (
        "points",
        False,
        300,
        "300 pts",
    )
    # 300 points back; half the goods back reverses floor(3 * 300 / 600) = 1 point
    assert entries(db, c["id"])[-2:] == [("refunded", 300, 303), ("reversed", -1, 302)]
    # the points tender is used up: the existing per-tender cap applies
    e = err(refund(client, sale, [(0, 1, "sellable")], method="points"), 409, "refund_over_tender")
    assert e["details"] == {"method": "points", "available_minor": 0}
    r = refund(client, sale, [(0, 1, "sellable")])
    assert r.status_code == 201, r.text
    assert account(db, c["id"]).balance == 300  # the last 2 earned points reversed
    assert loyalty.verify_points_ledger(db.connection()) == []


def test_refund_of_a_free_line_to_points_writes_no_points(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    staff(db, clock, store)
    towel = product(db, clock, store, "TOWEL", "3.00")
    gum = product(db, clock, store, "GUM", "1.00")
    promo(db, clock, store, "percent_off", products=[gum], percent_bp=10000)
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 300)
    attach(client, c["id"])
    add(client, towel)
    sale = complete(client, add(client, gum), [pts(300)]).json()
    before = entries(db, c["id"])
    r = refund(client, sale, [(1, 1, "sellable")], method="points")
    assert r.status_code == 201, r.text
    assert (r.json()["refund_minor"], r.json()["reference"]) == (0, "0 pts")
    assert entries(db, c["id"]) == before


def test_z_identity_holds_with_points_tender_and_refund(client, db, clock):
    store, till, _ = loyal(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "JAM", "2.50")
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 1000)
    sale = sell(client, p, 2, [pts(250), cash(250)], c)  # earns 2 on 5.00 - 2.50
    assert refund(client, sale, [(0, 1, "sellable")], method="points").status_code == 201
    report = z_report(db, store.id, date(2026, 12, 18), None)
    check_identity(report)
    by_method = {t.method: t for t in report.tenders}
    assert (by_method["points"].sales_minor, by_method["points"].refunds_minor) == (250, 250)
    assert by_method["points"].net_minor == 0
    # half back: floor(2 * 250 / 500) = 1 reversed
    assert report.loyalty.model_dump() == {
        "points_earned": 2,
        "points_redeemed": 250,
        "points_reversed": 1,
    }
    till_report = z_report(db, store.id, date(2026, 12, 18), till.id)
    check_identity(till_report)
    assert till_report.loyalty == report.loyalty


def test_expiry_job_expires_inactive_balances(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    update_checkout_settings(ctx, CheckoutSettingsPatch(points_expiry_months=6))
    never = make_store(db, clock, code="NEVER")  # points never expire here
    now = clock.now()

    def member(at, points, store_id=store.id, phone="07700900111"):
        clock.set(at)
        c = customers.create_customer(
            system_ctx(db, clock, store_id), customers.CustomerIn(name="M", phone=phone)
        )
        if points:
            loyalty.adjust_points(system_ctx(db, clock, store_id), c.id, points, "opening", uuid4())
        clock.set(now)
        return c.id

    active = member(now - timedelta(days=30), 50)
    stale = member(now - timedelta(days=200), 30, phone="07700900222")
    edge = member(now.replace(month=6), 20, phone="07700900333")  # exactly 6 months: kept
    empty = member(now - timedelta(days=400), 0, phone="07700900444")
    elsewhere = member(now - timedelta(days=400), 40, never.id, "07700900555")

    engine = RolledBackEngine(db.connection())
    detail = jobs.job_loyalty_expiry(engine, clock)
    assert detail == {"expired_accounts": 1, "expired_points": 30}
    db.expire_all()
    assert db.get(LoyaltyAccount, stale).balance == 0
    assert [(e.kind, e.points, e.balance_after) for e in _entries(db, stale)][-1] == (
        "expired",
        -30,
        0,
    )
    for kept, balance in ((active, 50), (edge, 20), (elsewhere, 40)):
        assert db.get(LoyaltyAccount, kept).balance == balance
    assert db.get(LoyaltyAccount, empty) is None
    # idempotent: a second run expires nothing more
    assert jobs.job_loyalty_expiry(engine, clock) == {"expired_accounts": 0, "expired_points": 0}
    assert len([e for e in _entries(db, stale) if e.kind == "expired"]) == 1
    # a day later the 6-month-old balance is past the cut-off too
    clock.advance(timedelta(days=1))
    assert jobs.job_loyalty_expiry(engine, clock)["expired_accounts"] == 1  # edge now stale
    assert db.get(LoyaltyAccount, edge).balance == 0


def _entries(db, customer_id):
    db.expire_all()
    return db.scalars(
        select(LoyaltyEntry)
        .where(LoyaltyEntry.customer_id == customer_id)
        .order_by(LoyaltyEntry.created_at, LoyaltyEntry.id)
    ).all()


def test_expiry_job_is_scheduled_daily_at_0130():
    spec = jobs.JOB_SCHEDULE["loyalty_expiry"]
    assert spec.cron == {"hour": 1, "minute": 30}
    assert spec.stale_after == timedelta(hours=36)


def test_verify_ledger_detects_points_mismatch(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    c = customers.create_customer(ctx, customers.CustomerIn(name="M", phone="07700900111"))
    loyalty.adjust_points(ctx, c.id, 70, "opening", uuid4())
    engine = RolledBackEngine(db.connection())
    assert loyalty.verify_points_ledger(db.connection()) == []
    assert jobs.job_verify_ledger(engine) == {
        "mismatches": 0,
        "batch_mismatches": 0,
        "points_mismatches": 0,
        "stored_value_mismatches": 0,
    }
    db.execute(text("update loyalty_accounts set balance = balance + 5"))
    assert loyalty.verify_points_ledger(db.connection()) == [loyalty.PointsMismatch(c.id, 75, 70)]
    with pytest.raises(RuntimeError, match="1 points balance"):
        jobs.job_verify_ledger(engine)


def test_delete_expires_balance(client, db, clock, client_as):
    store, _, _ = loyal(db, clock, client)
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 120)
    manager = client_as("manager")
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked"})
    assert r.status_code == 200, r.text
    assert entries(db, c["id"]) == [("adjusted", 120, 120), ("expired", -120, 0)]
    row = db.scalar(select(AuditLog).where(AuditLog.action == "customer.delete"))
    assert row.after["points_expired"] == 120
    # a member with no points: deleting writes no entry
    d = enrol(client, phone="07700900456")
    assert manager.post(f"/api/customers/{d['id']}/delete", json={"reason": "x"}).status_code == 200
    assert entries(db, d["id"]) == []
    # a deleted member's points cannot be adjusted
    e = err(
        manager.post(
            f"/api/customers/{c['id']}/points/adjust",
            json={"points": 5, "reason": "goodwill", "idempotency_key": str(uuid4())},
        ),
        409,
        "customer_deleted",
    )
    assert e


def test_adjust_view_and_export_points(client, db, clock, client_as):
    store, _, _ = loyal(db, clock, client)
    p = product(db, clock, store, "BREAD", "2.00")
    c = enrol(client, phone="07700900123")
    sell(client, p, 1, [cash(200)], c)  # earns 2
    manager = client_as("manager")
    url = f"/api/customers/{c['id']}/points"

    def adj(points, reason="typo", key=None, as_=manager):
        body = {"points": points, "reason": reason, "idempotency_key": str(key or uuid4())}
        return as_.post(f"{url}/adjust", json=body)

    for bad in (0, True):
        assert adj(bad).status_code == 422
    assert manager.post(f"{url}/adjust", json={"points": 5, "reason": "x"}).status_code == 422
    err(adj(5, " "), 422, "reason_invalid")
    err(adj(5, "4111 1111 1111 1111"), 422, "card_number")
    # never below zero
    e = err(adj(-3), 409, "points_insufficient")
    assert e["details"] == {"balance": 2}
    key = uuid4()
    r = adj(-1, key=key)
    assert r.status_code == 201, r.text
    assert (r.json()["kind"], r.json()["points"], r.json()["balance_after"]) == ("adjusted", -1, 1)
    # a retry with the key returns the stored entry; nothing is written twice
    again = adj(-1, key=key)
    assert again.status_code == 200
    assert_replay(again.json(), r.json())
    err(adj(-2, key=key), 409, "idempotency_conflict")
    err(adj(-1, "another reason", key=key), 409, "idempotency_conflict")
    assert adj(-1, " typo ", key=key).status_code == 200  # the cleaned reason matches
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "loyalty.adjust")).all()) == 1
    row = db.scalar(select(AuditLog).where(AuditLog.action == "loyalty.adjust"))
    assert (row.entity_id, row.before, row.after, row.reason) == (
        c["id"],
        {"balance": 2},
        {"balance": 1, "points": -1},
        "typo",
    )
    entry = db.scalar(select(LoyaltyEntry).where(LoyaltyEntry.kind == "adjusted"))
    assert entry.created_by is not None and entry.reason == "typo"
    page = manager.get(url).json()
    assert page["balance"] == 1 and page["next_cursor"] is None
    assert [(e["kind"], e["points"]) for e in page["entries"]] == [("adjusted", -1), ("earned", 2)]
    first = loyalty.points_page(system_ctx(db, clock, store.id), UUID(c["id"]), None, limit=1)
    assert [e.kind for e in first.items] == ["adjusted"] and first.next_cursor
    second = manager.get(url, params={"cursor": first.next_cursor}).json()
    assert [e["kind"] for e in second["entries"]] == ["earned"]
    assert second["next_cursor"] is None
    # the till cannot adjust or read the ledger
    assert adj(5, as_=client).status_code == 403
    assert client.get(url).status_code == 403
    exported = manager.post(f"/api/customers/{c['id']}/export").json()
    assert [(e["kind"], e["points"], e["balance_after"]) for e in exported["points_ledger"]] == [
        ("earned", 2, 2),
        ("adjusted", -1, 1),
    ]


def test_receipt_shows_points(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    p = product(db, clock, store, "OIL", "12.50")
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 500)
    sale = sell(client, p, 1, [pts(300), cash(950)], c)
    doc = client.get(f"/api/sales/{sale['id']}/receipt").json()
    assert doc["loyalty"] == {"points_earned": 9, "points_redeemed": 300, "balance": 209}
    points_pay = next(x for x in doc["payments"] if x["method"] == "points")
    assert (points_pay["label"], points_pay["amount_minor"], points_pay["reference"]) == (
        "Points",
        300,
        "300 pts",
    )
    # a reprint later still shows what this sale did
    give(db, clock, store, c["id"], 50)
    again = active_module().sale_receipt(db, UUID(sale["id"]), copy=True)
    assert again.loyalty is not None and again.loyalty.balance == 209
    plain = sell(client, p, 1, [cash(1250)])
    assert active_module().sale_receipt(db, UUID(plain["id"]), copy=True).loyalty is None


def test_loyalty_settings_validated(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    cfg = get_checkout_settings(db, store.id)
    # defaults scale with the currency: 1 point per unit, 100 points worth 1 unit
    assert (cfg.loyalty_enabled, cfg.earn_points, cfg.earn_per_minor) == (False, 1, 100)
    assert (cfg.redeem_points, cfg.redeem_value_minor, cfg.min_redeem_points) == (100, 100, 0)
    assert cfg.points_expiry_months == 0
    three = make_store(db, clock, code="KWD", currency_exponent=3)
    cfg3 = get_checkout_settings(db, three.id)
    assert (cfg3.earn_per_minor, cfg3.redeem_value_minor) == (1000, 1000)
    bad_rates = [
        {"earn_points": 0},
        {"earn_points": 1001},
        {"earn_per_minor": 0},
        {"redeem_points": 0},
        {"redeem_value_minor": 0},
        {"redeem_value_minor": 2**53},
        {"min_redeem_points": -1},
    ]
    for bad in bad_rates:
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(**bad))
        assert e.value.code == "loyalty_rate_invalid", bad
    for months in (-1, 121):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(points_expiry_months=months))
        assert e.value.code == "points_expiry_invalid"
    renamed = {**POINTS_TENDER, "code": "loyalty"}
    for tenders in (
        [*DEFAULT_TENDERS, POINTS_TENDER, {**POINTS_TENDER, "code": "points2"}],
        [*DEFAULT_TENDERS, renamed],
        [*DEFAULT_TENDERS, {**POINTS_TENDER, "kind": "recorded"}],
        [*DEFAULT_TENDERS, {**POINTS_TENDER, "requires_reference": True}],
    ):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(tenders=tenders))
        assert e.value.code == "tender_points_invalid", tenders
    row = update_checkout_settings(
        ctx,
        CheckoutSettingsPatch(
            tenders=TENDERS,
            loyalty_enabled=True,
            earn_points=2,
            earn_per_minor=500,
            points_expiry_months=120,
        ),
    )
    assert (row.loyalty_enabled, row.earn_points, row.earn_per_minor) == (True, 2, 500)
    # the database holds the same ranges
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text("update checkout_settings set points_expiry_months = 121"))


@pytest.mark.parametrize("table", ["loyalty_entries", "loyalty_accounts"])
@pytest.mark.parametrize("verb", ["delete from {t}", "truncate {t}"])
def test_loyalty_tables_cannot_be_deleted_by_sm_app(db, table, verb):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(verb.format(t=table)))


@pytest.mark.parametrize(
    "sql",
    [
        "update loyalty_entries set points = points",
        "update loyalty_accounts set customer_id = customer_id",
    ],
)
def test_loyalty_rows_are_insert_only_where_they_must_be(db, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def _deleted_under_the_lock(db):
    """Patch lock_account so the member is deleted (as a committed deletion would look) right
    after the return takes the account lock."""
    real = loyalty.lock_account

    def lock_then_delete(session, customer_id, now):
        acct = real(session, customer_id, now)
        session.execute(
            text(
                "update customers set name = null, phone = null, phone_digits = null, "
                "email = null, card_code = null, marketing_consent = false, "
                "email_receipts = false, deleted_at = now() where id = :c"
            ),
            {"c": customer_id},
        )
        return acct

    return patch.object(loyalty, "lock_account", lock_then_delete)


def test_return_rechecks_member_deletion_under_the_lock(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "TOWEL", "3.00")
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 300)
    sale = sell(client, p, 2, [pts(300), cash(300)], c)  # earns 3
    before = entries(db, c["id"])
    with _deleted_under_the_lock(db):
        err(refund(client, sale, [(0, 1, "sellable")], method="points"), 422, "method_not_allowed")
    db.expire_all()
    assert db.scalar(select(Return.id)) is None
    with _deleted_under_the_lock(db):
        r = refund(client, sale, [(0, 1, "sellable")])
    assert r.status_code == 201, r.text
    assert entries(db, c["id"]) == before  # a deleted member: nothing reversed


def test_replayed_points_sale_and_refund_write_no_second_entries(client, db, clock):
    store, _, _ = loyal(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "TOWEL", "3.00")
    c = enrol(client, phone="07700900123")
    give(db, clock, store, c["id"], 300)
    attach(client, c["id"])
    b = add(client, p, 2)
    key = uuid4()
    first = complete(client, b, [pts(300), cash(300)], key=key)
    assert first.status_code == 201, first.text
    again = complete(client, b, [pts(300), cash(300)], key=key, expected=600)
    assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
    after_sale = entries(db, c["id"])
    assert [k for k, *_ in after_sale] == ["adjusted", "redeemed", "earned"]
    rkey = uuid4()
    r1 = refund(client, first.json(), [(0, 1, "sellable")], method="points", key=rkey)
    assert r1.status_code == 201, r1.text
    r2 = refund(client, first.json(), [(0, 1, "sellable")], method="points", key=rkey)
    assert (r2.status_code, r2.json()["id"]) == (200, r1.json()["id"])
    assert [k for k, *_ in entries(db, c["id"])] == [
        "adjusted",
        "redeemed",
        "earned",
        "refunded",
        "reversed",
    ]


def _wait_until_blocked(app_engine, pid, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    with app_engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                text("select wait_event_type from pg_stat_activity where pid = :p"), {"p": pid}
            ).scalar()
            if waiting == "Lock":
                return
            conn.rollback()
            time.sleep(0.05)
    raise AssertionError("the other transaction never waited for a lock")


@pytest.mark.parametrize(
    "first, action, opening",
    [
        ("sale", "delete", 100),
        ("sale", "adjust", 100),
        ("sale", "delete", 0),  # the member's first sale: its account is not visible yet
        ("writer", "delete", 0),
        ("writer", "delete", 100),
    ],
)
def test_sale_and_customer_writes_do_not_deadlock_or_lose_points(
    app_engine, owner_engine, clock, first, action, opening
):
    """A member sale locks the points account, then its insert takes a key share on the
    customer row (the foreign key). A delete or adjust of the same member locks the customer
    row, then the account. With FOR NO KEY UPDATE on the customer both finish (R27), whichever
    (`first`) has the account when the other comes, and a deleted member keeps no points."""
    store_id = None
    code = f"PTDL{first[0]}{action[0]}{opening}".upper()
    skus = (f"{code}-A",)
    try:
        store_id, who, baskets, ctx_for, member_id = _world(app_engine, clock, code, opening)
        first_locked = threading.Event()
        let_first_go = threading.Event()
        second_pid: list[int] = []
        results: dict[str, tuple] = {}
        real_lock = loyalty.lock_account

        def lock_and_pause(session, customer_id, now):
            acct = real_lock(session, customer_id, now)
            if threading.current_thread().name == first:
                first_locked.set()
                assert let_first_go.wait(15)
            return acct

        def begin(session):
            if threading.current_thread().name != first:
                assert first_locked.wait(15)
                second_pid.append(session.execute(text("select pg_backend_pid()")).scalar())

        def sale():
            try:
                with Session(app_engine) as session:
                    begin(session)
                    s, _ = sale_service.complete_basket(
                        ctx_for(session, 0),
                        basket_id=baskets[0],
                        idempotency_key=uuid4(),
                        tenders=[TenderBody(method="cash", amount_minor=100)],
                        expected_total_minor=100,
                    )
                    session.commit()
                    results["sale"] = ("ok", s.id)
            except Exception as exc:  # noqa: BLE001
                results["sale"] = ("crash", repr(exc))

        def writer():
            try:
                with Session(app_engine) as session:
                    begin(session)
                    ctx = system_ctx(session, clock, store_id)
                    if action == "delete":
                        customers.delete_customer(ctx, member_id, "asked")
                    else:
                        loyalty.adjust_points(ctx, member_id, 5, "goodwill", uuid4())
                    session.commit()
                    results["writer"] = ("ok",)
            except Exception as exc:  # noqa: BLE001
                results["writer"] = ("crash", repr(exc))

        with patch.object(loyalty, "lock_account", lock_and_pause):
            threads = [
                threading.Thread(target=sale, name="sale", daemon=True),
                threading.Thread(target=writer, name="writer", daemon=True),
            ]
            for t in threads:
                t.start()
            assert first_locked.wait(15)
            while not second_pid:
                threading.Event().wait(0.02)
            _wait_until_blocked(app_engine, second_pid[0])
            let_first_go.set()
            for t in threads:
                t.join(30)
                assert not t.is_alive(), "a transaction hung"
        assert results == {"sale": ("ok", results["sale"][1]), "writer": ("ok",)}, results
        with Session(app_engine) as check:
            balance = check.get(LoyaltyAccount, member_id).balance
            assert balance == (0 if action == "delete" else opening + 1 + 5)
            assert loyalty.verify_points_ledger(check.connection()) == []
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))
