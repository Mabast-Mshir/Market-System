from datetime import date
from unittest.mock import patch
from uuid import uuid4

import pytest
from factories import (
    device,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    open_shift_api,
    set_price,
    sign_in,
    system_ctx,
)
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit.models import AuditLog
from supermarket.checkout import sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale, SaleLine, SalePayment
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.checkout.tills_models import TillCounter
from supermarket.pricing import tax_service
from supermarket.shifts.models import DrawerEntry
from supermarket.stock.models import StockBalance, StockMovement

DENOMS = [250, 500, 1000, 5000, 10000]


def setup(db, clock, client, *, store_overrides=None, **settings):
    store = make_store(db, clock, **(store_overrides or {}))
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(denominations=DENOMS, **settings)
    )
    till, token = make_till(db, clock, store)
    cashier = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    device(client, token)
    sign_in(client, "amal")
    open_shift_api(client)
    return store, till, cashier


def product(db, clock, store, sku, price, *, unit_type="each"):
    p = make_product(db, clock, store, sku=sku, unit_type=unit_type)
    set_price(db, clock, store, p, price)
    return p


def add(client, p, quantity=None):
    r = client.post(
        "/api/baskets/current/lines", json={"product_id": str(p.id), "quantity": quantity}
    )
    assert r.status_code == 200, r.text
    return r.json()


def complete(client, basket, tenders, key=None, expected=None):
    """Complete a basket. `expected` (the total the till shows) defaults to the till's current
    basket total, read first; without a current basket, the given basket's total."""
    if expected is None:
        r = client.get("/api/baskets/current")
        shown = r.json() if r.status_code == 200 else None
        if shown is None and isinstance(basket, dict):
            shown = basket
        expected = shown["totals"]["total_minor"] if shown else 0
    return client.post(
        "/api/baskets/current/complete",
        json={
            "basket_id": basket["id"] if isinstance(basket, dict) else str(basket),
            "idempotency_key": str(key or uuid4()),
            "tenders": tenders,
            "expected_total_minor": expected,
        },
    )


def cash(amount):
    return {"method": "cash", "amount_minor": amount}


def card(amount, ref="AUTH-1"):
    return {"method": "card", "amount_minor": amount, "reference": ref}


def err(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code, r.text
    return r.json()["error"]


def balance(db, p):
    row = db.scalar(select(StockBalance).where(StockBalance.product_id == p.id))
    return row.quantity if row else 0


def counter(db, till):
    return db.get(TillCounter, till.id).next_receipt_number


def nothing_written(db, till, p, basket_id):
    assert db.scalar(select(Sale.id)) is None
    assert db.scalar(select(SaleLine.id)) is None
    assert db.scalar(select(SalePayment.id)) is None
    assert counter(db, till) == 1
    assert db.scalar(select(StockMovement.id).where(StockMovement.movement_type == "sold")) is None
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "sale")) is None
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "sale.complete")) is None
    db.expire_all()
    basket = db.get(Basket, basket_id)
    assert basket.status == "open" and basket.sale_id is None


def test_cash_sale_writes_everything_once(client, db, clock):
    store, till, cashier = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p, 2)
    r = complete(client, b, [cash(1000)])
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["receipt_code"] == "T1-000001" and out["receipt_number"] == 1
    assert (out["amount_minor"], out["total_minor"], out["tax_minor"]) == (500, 500, 65)
    assert (out["cash_tendered_minor"], out["change_minor"], out["cash_rounding_minor"]) == (
        1000,
        500,
        0,
    )
    assert out["business_day"] == date(2026, 12, 18).isoformat()
    assert out["cashier_id"] == str(cashier.id) and out["till_id"] == str(till.id)
    (line,) = out["lines"]
    assert (line["sku"], line["quantity"], line["amount_minor"], line["tax_minor"]) == (
        "MILK",
        2,
        500,
        65,
    )
    # cash payment row records the cash applied, not the cash tendered
    (pay,) = out["payments"]
    assert (pay["method"], pay["is_cash"], pay["amount_minor"]) == ("cash", True, 500)
    assert len(db.scalars(select(Sale)).all()) == 1
    assert balance(db, p) == -2
    mv = db.scalars(select(StockMovement)).all()
    assert [(m.movement_type, m.quantity_delta, m.reference_type) for m in mv] == [
        ("sold", -2, "sale")
    ]
    assert str(mv[0].reference_id) == out["id"]
    sale_entries = db.scalars(select(DrawerEntry).where(DrawerEntry.kind == "sale")).all()
    assert [(e.amount_minor, e.reference_type) for e in sale_entries] == [(500, "sale")]
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "sale.complete")).all()
    assert len(audit) == 1 and audit[0].after["receipt_code"] == "T1-000001"
    assert audit[0].after["total_minor"] == 500
    basket = db.get(Basket, b["id"])
    db.refresh(basket)
    assert basket.status == "completed" and str(basket.sale_id) == out["id"]
    assert client.get("/api/baskets/current").json() is None
    assert client.get(f"/api/sales/{out['id']}").json()["receipt_code"] == "T1-000001"
    found = client.post("/api/sales/lookup", json={"receipt_code": "T1-000001"})
    assert (found.status_code, found.json()["id"]) == (200, out["id"])
    err(client.post("/api/sales/lookup", json={"receipt_code": "T1-999999"}), 404, "not_found")
    # the code never goes in the path: a credit note scanned by mistake would be logged
    assert client.get("/api/sales/by-receipt/T1-000001").status_code == 404


def test_receipt_numbers_sequential_per_till_no_gaps(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    err(complete(client, b, [cash(100)]), 422, "underpaid")
    assert counter(db, till) == 1
    assert complete(client, b, [cash(250)]).json()["receipt_code"] == "T1-000001"
    b2 = add(client, p)
    err(complete(client, b2, [card(100)]), 422, "underpaid")
    err(complete(client, b2, [card(250, "x" * 41)]), 422, "reference_invalid")
    assert counter(db, till) == 2
    assert complete(client, b2, [card(250)]).json()["receipt_code"] == "T1-000002"
    assert counter(db, till) == 3


def test_split_tender_with_change_and_iqd_rounding(client, db, clock):
    store, till, _ = setup(
        db,
        clock,
        client,
        store_overrides={"currency_code": "IQD", "currency_exponent": 0, "code": "IQ"},
        cash_rounding_minor=250,
    )
    p = product(db, clock, store, "TEA", "1130")
    b = add(client, p)
    r = complete(client, b, [card(500), cash(1000)])
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["total_minor"] == 1130  # rounding is never folded into the total
    assert (out["change_minor"], out["cash_rounding_minor"]) == (250, 120)
    assert out["cash_tendered_minor"] == 1000
    pays = {x["method"]: x for x in out["payments"]}
    assert pays["card"]["amount_minor"] == 500 and pays["card"]["reference"] == "AUTH-1"
    assert pays["cash"]["amount_minor"] == 750  # applied after rounding (630 -> 750)
    assert sum(x["amount_minor"] for x in out["payments"]) == (
        out["total_minor"] + out["cash_rounding_minor"]
    )
    entry = db.scalars(select(DrawerEntry).where(DrawerEntry.kind == "sale")).one()
    assert entry.amount_minor == 750


def test_card_number_reference_rejected_and_nothing_written(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    err(complete(client, b, [card(250, "4111 1111 1111 1111")]), 422, "card_number")
    nothing_written(db, till, p, b["id"])
    kept = str(db.scalars(select(AuditLog.after)).all()).replace(" ", "")
    assert "4111111111111111" not in kept


def test_tender_and_basket_validation_errors(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    err(complete(client, uuid4(), [cash(250)]), 409, "basket_changed")  # no open basket
    b = add(client, p)
    err(complete(client, uuid4(), [cash(250)]), 409, "basket_changed")  # another basket id
    err(complete(client, b, [{"method": "voucher", "amount_minor": 250}]), 422, "tender_unknown")
    err(complete(client, b, [{"method": "card", "amount_minor": 250}]), 422, "reference_required")
    err(complete(client, b, []), 422, "no_tenders")
    err(complete(client, b, [card(300)]), 422, "non_cash_over_total")
    err(complete(client, b, [cash(250), cash(0)]), 422, "amount_invalid")
    nothing_written(db, till, p, b["id"])
    # a basket whose only line was voided is empty
    line = b["lines"][0]
    client.post(f"/api/baskets/current/lines/{line['id']}/void", json={})
    err(complete(client, b, [cash(250)]), 422, "basket_empty")
    nothing_written(db, till, p, b["id"])


def test_replay_same_key_returns_same_sale_200(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    key = uuid4()
    first = complete(client, b, [cash(250)], key)
    assert first.status_code == 201
    again = complete(client, b, [cash(250)], key)
    assert again.status_code == 200 and again.json() == first.json()
    # still a replay when the till has since opened a new basket
    b2 = add(client, p)
    assert complete(client, b, [cash(250)], key).status_code == 200
    assert client.get("/api/baskets/current").json()["id"] == b2["id"]
    assert len(db.scalars(select(Sale)).all()) == 1 and balance(db, p) == -1
    assert counter(db, till) == 2


def test_same_key_and_basket_with_other_payments_409(client, db, clock):
    """The first answer was lost, and the cashier typed the payments again, in another way: the
    basket is paid as it was the first time, and the till is told so, not shown a sale that does
    not match the money in the cashier's hand."""
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    key = uuid4()
    first = complete(client, b, [cash(1000)], key).json()
    for other in ([cash(500)], [card(250)], [cash(50), card(200)]):
        details = err(complete(client, b, other, key), 409, "idempotency_conflict")["details"]
        assert details == {"sale_id": first["id"], "receipt_code": "T1-000001"}
    assert len(db.scalars(select(Sale)).all()) == 1 and counter(db, till) == 2


def test_same_payments_typed_in_another_way_replay(client, db, clock):
    """What does not change how the basket is paid: the order of the payments, cash in two parts,
    blanks around a reference, and the total that the till showed."""
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p, 2)
    key = uuid4()
    first = complete(client, b, [card(200, "A1"), cash(500)], key)
    assert first.status_code == 201, first.text
    again = complete(client, b, [cash(250), card(200, " A1 "), cash(250)], key, expected=999)
    assert again.status_code == 200 and again.json() == first.json()
    err(complete(client, b, [card(200, "A2"), cash(500)], key), 409, "idempotency_conflict")


def test_a_sale_from_before_the_hash_replays_whatever_is_sent(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    key = uuid4()
    with patch.object(sale_service, "_payments_hash", lambda *args: None):
        first = complete(client, b, [cash(1000)], key).json()
    again = complete(client, b, [cash(500)], key)
    assert again.status_code == 200 and again.json() == first


def test_key_reused_for_other_basket_409(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    key = uuid4()
    assert complete(client, add(client, p), [cash(250)], key).status_code == 201
    b2 = add(client, p)
    err(complete(client, b2, [cash(250)], key), 409, "idempotency_conflict")
    assert len(db.scalars(select(Sale)).all()) == 1
    db.expire_all()
    assert db.get(Basket, b2["id"]).status == "open"


def test_sale_allowed_when_stock_goes_negative(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    assert balance(db, p) == 0
    assert complete(client, add(client, p, 3), [cash(1000)]).status_code == 201
    assert balance(db, p) == -3


def test_weighed_line_sells_grams(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "CHEESE", "12.00", unit_type="weight")
    b = add(client, p, 250)  # 250 g at 12.00/kg
    out = complete(client, b, [cash(300)]).json()
    assert out["lines"][0]["amount_minor"] == 300 and balance(db, p) == -250


def test_sale_lines_keep_values_after_price_and_tax_change(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    out = complete(client, add(client, p, 2), [cash(500)]).json()
    set_price(db, clock, store, p, "9.99")
    tax_service.schedule_rate(system_ctx(db, clock), "STD", rate_percent="20", effective_from=None)
    again = client.get(f"/api/sales/{out['id']}").json()
    assert again == out
    (line,) = again["lines"]
    assert (line["unit_price_minor"], line["tax_rate_bp"], line["tax_minor"]) == (250, 1500, 65)


def test_tax_exclusive_store_total_adds_tax(client, db, clock):
    store, till, _ = setup(db, clock, client, store_overrides={"prices_include_tax": False})
    a = product(db, clock, store, "A", "1.01")
    c = product(db, clock, store, "C", "2.03")
    add(client, a)
    b = add(client, c)
    out = complete(client, b, [cash(1000)]).json()
    # 101 * 15% = 15.15 -> 15; 203 * 15% = 30.45 -> 30
    assert [ln["tax_minor"] for ln in out["lines"]] == [15, 30]
    assert (out["amount_minor"], out["tax_minor"], out["total_minor"]) == (304, 45, 349)
    assert out["change_minor"] == 1000 - 349
    # the invariant: line taxes add up to the sale tax
    assert sum(ln["tax_minor"] for ln in out["lines"]) == out["tax_minor"]


def test_discount_comes_from_original_price(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    b = add(client, p, 2)
    r = client.post(
        f"/api/baskets/current/lines/{b['lines'][0]['id']}/override",
        json={
            "unit_price_minor": 200,
            "reason": "damaged box",
            "approval": {"username": "sue", "pin": "4821"},
        },
    )
    assert r.status_code == 200, r.text
    out = complete(client, b, [cash(400)]).json()
    (line,) = out["lines"]
    assert (line["amount_minor"], line["discount_minor"], line["price_source"]) == (
        400,
        100,
        "override",
    )
    assert out["discount_minor"] == 100


@pytest.mark.parametrize("table", ["sales", "sale_lines", "sale_payments", "sale_discounts"])
@pytest.mark.parametrize("verb", ["update {t} set id = id", "delete from {t}", "truncate {t}"])
def test_sales_tables_insert_only_for_sm_app(db, table, verb):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(verb.format(t=table)))


def test_failure_mid_transaction_leaves_basket_open(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    q = product(db, clock, store, "BREAD", "1.00")
    add(client, p)
    b = add(client, q)
    real = sale_service.record_movement
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the first movement was written, then this one fails
            raise RuntimeError("boom")
        return real(*args, **kwargs)

    with patch("supermarket.checkout.sale_service.record_movement", flaky):
        c = TestClient(client.app, raise_server_exceptions=False, cookies=client.cookies)
        r = complete(c, b, [cash(500)])
    assert r.status_code == 500
    assert calls == [1, 1]
    nothing_written(db, till, p, b["id"])
    assert balance(db, p) == 0 and balance(db, q) == 0
    assert len(client.get("/api/baskets/current").json()["lines"]) == 2
    # and the till can still complete afterwards, taking receipt number 1
    assert complete(client, b, [cash(500)]).json()["receipt_code"] == "T1-000001"


def second_till(db, clock, client, store, code="T2", username="bob"):
    _, token = make_till(db, clock, store, code=code)
    make_pin_user(db, clock, store, role_code="cashier", username=username)
    c = TestClient(client.app)
    device(c, token)
    sign_in(c, username)
    open_shift_api(c)
    return c


def test_tender_sum_over_max_refused_and_tender_list_capped(client, db, clock):
    from supermarket.core.money import MAX_AMOUNT_MINOR

    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    err(
        complete(client, b, [cash(MAX_AMOUNT_MINOR), cash(MAX_AMOUNT_MINOR)]),
        422,
        "amount_invalid",
    )
    nothing_written(db, till, p, b["id"])
    r = complete(client, b, [card(25, f"R{i}") for i in range(11)])
    assert r.status_code == 422, r.text  # more than 10 tenders: refused by the request model
    nothing_written(db, till, p, b["id"])
    assert complete(client, b, [card(25, f"R{i}") for i in range(10)]).status_code == 201


def test_replay_after_shift_closed_returns_stored_sale(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p)
    key = uuid4()
    first = complete(client, b, [cash(250)], key)
    assert first.status_code == 201
    r = client.post("/api/shifts/current/close", json={"counts": {"250": 1}})
    assert r.status_code == 200, r.text
    again = complete(client, b, [cash(250)], key)
    assert again.status_code == 200 and again.json() == first.json()
    # a different basket with the key is still a conflict, shift or no shift
    err(complete(client, uuid4(), [cash(250)], key), 409, "idempotency_conflict")


def test_key_collision_at_insert_gives_409_not_500(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    key = uuid4()
    assert complete(client, add(client, p), [cash(250)], key).status_code == 201
    other = second_till(db, clock, client, store)
    b2 = add(other, p)
    real = sale_service._by_key
    calls = []

    def blind(ctx, k):  # both pre-insert lookups miss, as if the other sale were uncommitted
        calls.append(1)
        return None if len(calls) <= 2 else real(ctx, k)

    with patch("supermarket.checkout.sale_service._by_key", blind):
        r = complete(other, b2, [cash(250)], key)
    err(r, 409, "idempotency_conflict")
    assert len(calls) == 3  # the insert really ran into the unique index
    assert len(db.scalars(select(Sale)).all()) == 1
    db.expire_all()
    assert db.get(Basket, b2["id"]).status == "open"
