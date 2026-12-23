"""Promotions at completion: net amounts, discount rows, the total check, receipts, returns, Z."""

from datetime import date, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from factories import make_pin_user, make_till, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from test_basket_promotions import SUE, promo
from test_returns import balance, refund, staff
from test_sales import add, cash, complete, err, nothing_written, product, setup
from test_z_report import check_identity

from supermarket.audit.models import AuditLog
from supermarket.checkout import sale_service
from supermarket.checkout.sale_models import Sale, SaleDiscount
from supermarket.fiscal import active_module
from supermarket.pricing import promotion_service as promos
from supermarket.reports.z_report import z_report
from supermarket.shifts.models import DrawerEntry

DAY = date(2026, 12, 18)


def discounts(db):
    return db.scalars(select(SaleDiscount).order_by(SaleDiscount.id)).all()


def test_completion_stores_net_amounts_and_discount_rows(client, db, clock):
    store, _, _ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    soda = product(db, clock, store, "SODA", "1.99")
    milk = product(db, clock, store, "MILK", "2.50")
    three = promo(
        db,
        clock,
        store,
        "x_for_price",
        products=[soda],
        name={"en": "3 for 5.00"},
        x=3,
        price_minor=500,
    )
    add(client, soda, 3)
    b = add(client, milk)
    r = client.post(
        f"/api/baskets/current/lines/{b['lines'][1]['id']}/override",
        json={"unit_price_minor": 200, "reason": "dented", "approval": SUE},
    )
    assert r.status_code == 200, r.text
    assert r.json()["totals"]["total_minor"] == 700
    r = complete(client, b, [cash(700)], expected=700)
    assert r.status_code == 201, r.text
    sale = r.json()
    s_line, m_line = sale["lines"]
    # the multibuy line is stored at its net amount, its tax computed on that net: 15% in 500
    assert (s_line["amount_minor"], s_line["discount_minor"], s_line["tax_minor"]) == (500, 97, 65)
    assert (s_line["unit_price_minor"], s_line["price_source"]) == (199, "price")
    assert (m_line["amount_minor"], m_line["discount_minor"], m_line["tax_minor"]) == (200, 50, 26)
    assert (sale["amount_minor"], sale["tax_minor"], sale["total_minor"]) == (700, 91, 700)
    assert sale["discount_minor"] == 147
    rows = discounts(db)
    assert [
        (str(d.sale_id), str(d.sale_line_id), d.promotion_id, d.name, d.kind, d.discount_minor)
        for d in rows
    ] == [(sale["id"], s_line["id"], three.id, {"en": "3 for 5.00"}, "x_for_price", 97)]
    override_discount = 50
    assert sum(d.discount_minor for d in rows) == sale["discount_minor"] - override_discount
    after = db.scalar(select(AuditLog.after).where(AuditLog.action == "sale.complete"))
    assert after["promotions"] == [{"promotion_id": str(three.id), "saving_minor": 97}]
    assert after["discount_minor"] == 147


def test_threshold_gives_a_discount_row_per_line(client, db, clock):
    store, _, _ = setup(db, clock, client)
    a = product(db, clock, store, "A", "10.00")
    b_ = product(db, clock, store, "B", "30.00")
    promo(db, clock, store, "basket_threshold", min_spend_minor=2000, amount_minor=400)
    add(client, a)
    b = add(client, b_)
    assert b["totals"]["total_minor"] == 3600
    sale = complete(client, b, [cash(3600)]).json()
    assert [ln["amount_minor"] for ln in sale["lines"]] == [900, 2700]
    rows = discounts(db)
    assert [(str(d.sale_line_id), d.discount_minor) for d in rows] == [
        (sale["lines"][0]["id"], 100),
        (sale["lines"][1]["id"], 300),
    ]


def test_completion_requires_expected_total(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    b = add(client, p)
    r = client.post(
        "/api/baskets/current/complete",
        json={"basket_id": b["id"], "idempotency_key": str(uuid4()), "tenders": [cash(200)]},
    )
    assert r.status_code == 422, r.text


def test_promotion_ended_before_payment_gives_total_changed(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    # the promotion ends at 18:00; the item is scanned at 17:58 and paid for at 18:01
    promo(
        db,
        clock,
        store,
        "amount_off",
        products=[p],
        amount_minor=50,
        ends_at=clock.now() + timedelta(minutes=2),
    )
    b = add(client, p)
    assert b["totals"]["total_minor"] == 150
    clock.advance(timedelta(minutes=3))
    key = uuid4()
    r = complete(client, b, [cash(150)], key=key, expected=150)
    e = err(r, 409, "total_changed")
    assert e["details"] == {"total_minor": 200}
    nothing_written(db, till, p, UUID(b["id"]))
    r = complete(client, b, [cash(200)], key=key, expected=200)
    assert r.status_code == 201, r.text
    assert (r.json()["total_minor"], r.json()["discount_minor"]) == (200, 0)
    assert discounts(db) == []


def test_single_returns_after_multibuy_and_threshold_sum_to_net_paid(client, db, clock):
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    soda = product(db, clock, store, "SODA", "1.99")
    bread = product(db, clock, store, "BREAD", "2.00")
    promo(db, clock, store, "x_for_price", products=[soda], x=3, price_minor=500)
    promo(db, clock, store, "basket_threshold", min_spend_minor=2000, amount_minor=200)
    add(client, soda, 3)
    b = add(client, bread, 8)
    # 500 + 1600 = 2100 meets 20.00: 2.00 off split 500:1600 -> 48 and 152
    assert [ln["net_minor"] for ln in b["lines"]] == [452, 1448]
    assert b["totals"]["total_minor"] == 1900
    sale = complete(client, b, [cash(1900)]).json()
    nets = [ln["amount_minor"] for ln in sale["lines"]]
    assert nets == [452, 1448]
    assert len(discounts(db)) == 3  # the multibuy row, then the threshold row for each line
    refunds = {0: [], 1: []}
    for index, quantity in ((0, 3), (1, 8)):
        for _ in range(quantity):
            r = refund(client, sale, [(index, 1, "sellable")])
            assert r.status_code == 201, r.text
            refunds[index].append(r.json()["refund_minor"])
    assert [sum(refunds[0]), sum(refunds[1])] == nets
    assert all(x <= nets[0] for x in refunds[0]) and all(x <= nets[1] for x in refunds[1])
    assert sum(refunds[0]) + sum(refunds[1]) == sale["total_minor"]


def test_returning_one_of_a_buy_one_get_one_pair_refunds_about_half(client, db, clock):
    """R43: the saving is shared by the bundle, so no line refunds as if nothing were free."""
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    soda = product(db, clock, store, "SODA", "1.99")
    promo(db, clock, store, "buy_x_get_y", products=[soda], x=1, y=1, percent_bp=10000)

    def sold(*quantities):
        for quantity in quantities:
            b = add(client, soda, quantity)
        assert b["totals"]["total_minor"] == 199
        r = complete(client, b, [cash(199)])
        assert r.status_code == 201, r.text
        return r.json()

    def refunded(sale, lines):
        r = refund(client, sale, [(index, quantity, "sellable") for index, quantity in lines])
        assert r.status_code == 201, r.text
        return r.json()["refund_minor"]

    # rung up as two lines, or as one line of 2: 0.99 and 1.00, together what was paid
    two = sold(1, 1)
    assert [refunded(two, [(0, 1)]), refunded(two, [(1, 1)])] == [99, 100]
    one = sold(2)
    assert [refunded(one, [(0, 1)]), refunded(one, [(0, 1)])] == [100, 99]
    # both at once
    assert refunded(sold(1, 1), [(0, 1), (1, 1)]) == 199
    assert refunded(sold(2), [(0, 2)]) == 199


def test_a_free_basket_completes_without_a_tender(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    gum = product(db, clock, store, "GUM", "1.00")
    free = promo(db, clock, store, "percent_off", products=[gum], percent_bp=10000)
    b = add(client, gum, 2)
    assert b["totals"]["total_minor"] == 0
    err(complete(client, b, [cash(100)], expected=0), 422, "overpaid")
    r = complete(client, b, [], expected=0)
    assert r.status_code == 201, r.text
    sale = r.json()
    assert (sale["total_minor"], sale["tax_minor"], sale["discount_minor"]) == (0, 0, 200)
    assert (sale["payments"], sale["change_minor"], sale["cash_rounding_minor"]) == ([], 0, 0)
    doc = active_module().sale_receipt(db, UUID(sale["id"]), copy=False)
    assert (doc.total_minor, doc.savings_minor, doc.payments) == (0, 200, [])
    after = db.scalar(select(AuditLog.after).where(AuditLog.action == "sale.complete"))
    assert (after["total_minor"], after["discount_minor"], after["lines"]) == (0, 200, 1)
    assert after["promotions"] == [{"promotion_id": str(free.id), "saving_minor": 200}]
    # the goods left the stock; no money entered the drawer
    assert balance(db, gum) == -2
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "sale")) is None
    z = z_report(db, store.id, DAY, None)
    assert (z.sales.count, z.sales.total_minor, z.cash.sales_minor) == (1, 0, 0)
    check_identity(z)
    # it can come back, for nothing
    r = refund(client, sale, [(0, 2, "sellable")])
    assert (r.status_code, r.json()["refund_minor"]) == (201, 0)
    check_identity(z_report(db, store.id, DAY, None))
    # an empty basket, or a voided line, is still refused
    b = add(client, gum)
    line = b["lines"][0]["id"]
    r = client.post(f"/api/baskets/current/lines/{line}/void", json={"reason": "no"})
    assert r.status_code == 200, r.text
    err(complete(client, b, [], expected=0), 422, "basket_empty")


def test_receipt_lists_promotions_and_savings(client, db, clock):
    store, _, _ = setup(db, clock, client)
    soda = product(db, clock, store, "SODA", "1.99")
    bread = product(db, clock, store, "BREAD", "2.00")
    promo(
        db,
        clock,
        store,
        "x_for_price",
        products=[soda],
        x=3,
        price_minor=500,
        name={"en": "3 for 5.00", "ar": "٣ بـ ٥"},
    )
    promo(
        db,
        clock,
        store,
        "basket_threshold",
        min_spend_minor=2000,
        amount_minor=200,
        name={"en": "Spend 20, save 2"},
    )
    add(client, soda, 3)
    b = add(client, bread, 8)
    sale = complete(client, b, [cash(1900)]).json()
    doc = active_module().sale_receipt(db, UUID(sale["id"]), copy=False)
    assert doc.locale == "en"
    assert [[(x.name, x.discount_minor) for x in ln.promotions] for ln in doc.lines] == [
        [("3 for 5.00", 97), ("Spend 20, save 2", 48)],
        [("Spend 20, save 2", 152)],
    ]
    assert [(x.name, x.saving_minor) for x in doc.promotions] == [
        ("3 for 5.00", 97),
        ("Spend 20, save 2", 200),
    ]
    assert doc.savings_minor == 297
    assert [ln.amount_minor for ln in doc.lines] == [452, 1448]


def test_receipt_names_follow_the_store_locale(client, db, clock):
    store, _, _ = setup(db, clock, client, store_overrides={"default_locale": "ar"})
    soda = product(db, clock, store, "SODA", "2.00")
    promo(
        db,
        clock,
        store,
        "amount_off",
        products=[soda],
        amount_minor=50,
        name={"ar": "خصم", "en": "Discount"},
    )
    b = add(client, soda)
    sale = complete(client, b, [cash(150)]).json()
    doc = active_module().sale_receipt(db, UUID(sale["id"]), copy=False)
    assert [x.name for x in doc.lines[0].promotions] == ["خصم"]
    assert (doc.promotions[0].name, doc.savings_minor) == ("خصم", 50)


def test_z_report_promotions_section(client, db, clock):
    store, till, _ = setup(db, clock, client)
    other, _ = make_till(db, clock, store, code="T2")
    soda = product(db, clock, store, "SODA", "1.99")
    bread = product(db, clock, store, "BREAD", "2.00")
    three = promo(
        db,
        clock,
        store,
        "x_for_price",
        products=[soda],
        x=3,
        price_minor=500,
        name={"en": "3 for 5.00"},
    )
    threshold = promo(
        db,
        clock,
        store,
        "basket_threshold",
        min_spend_minor=2000,
        amount_minor=200,
        name={"en": "Spend 20"},
    )
    add(client, soda, 3)
    b = add(client, bread, 8)
    complete(client, b, [cash(1900)])
    b = add(client, soda, 3)
    complete(client, b, [cash(500)])
    report = z_report(db, store.id, DAY, None)
    assert [p.model_dump() for p in report.promotions] == [
        {
            "promotion_id": threshold.id,
            "name": {"en": "Spend 20"},
            "count_sales": 1,
            "discount_minor": 200,
        },
        {
            "promotion_id": three.id,
            "name": {"en": "3 for 5.00"},
            "count_sales": 2,
            "discount_minor": 194,
        },
    ]
    assert report.sales.discount_minor == 394
    assert z_report(db, store.id, DAY, till.id).promotions == report.promotions
    assert z_report(db, store.id, DAY, other.id).promotions == []
    assert z_report(db, store.id, DAY + timedelta(days=1), None).promotions == []


def test_replay_with_same_key_ignores_expected_total(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    off = promo(db, clock, store, "amount_off", products=[p], amount_minor=50)
    b = add(client, p)
    key = uuid4()
    first = complete(client, b, [cash(150)], key=key, expected=150)
    assert first.status_code == 201, first.text
    clock.advance(timedelta(minutes=1))
    promos.end_promotion(system_ctx(db, clock, store.id), off.id)
    again = complete(client, b, [cash(150)], key=key, expected=150)
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert len(discounts(db)) == 1


@pytest.mark.parametrize("verb", ["update {t} set id = id", "delete from {t}", "truncate {t}"])
def test_sale_discounts_insert_only_for_sm_app(db, verb):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(verb.format(t="sale_discounts")))


def test_sale_is_priced_and_stamped_at_one_moment(client, db, clock):
    # The clock moves past the promotion's end right after the basket is priced: the sale must
    # still be stamped with the moment it was priced at, so occurred_at and its discount rows
    # agree (repricing the stored sale at occurred_at gives the same result).
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    ends_at = clock.now() + timedelta(minutes=1)
    off = promo(db, clock, store, "amount_off", products=[p], amount_minor=50, ends_at=ends_at)
    b = add(client, p)
    clock.advance(timedelta(seconds=59))
    real = sale_service.price_lines

    def priced_then_tick(*args, **kwargs):
        out = real(*args, **kwargs)
        clock.advance(timedelta(seconds=2))  # now past ends_at
        return out

    with patch.object(sale_service, "price_lines", priced_then_tick):
        r = complete(client, b, [cash(150)], expected=150)
    assert r.status_code == 201, r.text
    sale = db.get(Sale, UUID(r.json()["id"]))
    assert sale.occurred_at < ends_at
    assert [(d.promotion_id, d.discount_minor) for d in discounts(db)] == [(off.id, 50)]
    after = db.scalar(select(AuditLog.after).where(AuditLog.action == "sale.complete"))
    assert after["occurred_at"] == sale.occurred_at.isoformat()
