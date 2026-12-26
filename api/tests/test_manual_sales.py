from datetime import date, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from conftest import login
from factories import (
    assert_replay,
    make_store,
    make_tax_class,
    make_till,
    make_user,
    sign_in,
    system_ctx,
)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_returns import staff
from test_sales import add, card, cash, complete, err, product, setup
from test_z_report import check_identity

from supermarket.audit.models import AuditLog
from supermarket.checkout.sale_models import Sale, SaleLine, SalePayment
from supermarket.checkout.tills_models import Till, TillCounter
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing import tax_service
from supermarket.pricing.models import TaxClass
from supermarket.reports.z_report import z_report
from supermarket.shifts.models import DrawerEntry, Shift
from supermarket.stock.models import StockBalance, StockMovement
from supermarket.stores.models import StoreCounter


def shop(db, clock, client):
    """A store with a back-office manager signed in by password, and two products."""
    store = make_store(db, clock)
    manager = make_user(db, clock, store, role_code="manager")
    login(client, manager.username)
    milk = product(db, clock, store, "MILK", "2.50")
    # a long-standing 15% rate, so the 14-day window has a rate to find
    std = db.scalar(select(TaxClass).where(TaxClass.code == "STD"))
    tax_service._add_rate(system_ctx(db, clock), std, 1500, clock.now() - timedelta(days=30))
    return store, manager, milk


def entry(p, quantity=2, price=250):
    return {"product_id": str(p.id), "quantity": quantity, "unit_price_minor": price}


def manual_body(clock, p, *, days_ago=1, tenders=None, **extra):
    at = clock.now() - timedelta(days=days_ago)
    return {
        "idempotency_key": str(uuid4()),
        "occurred_at": at.isoformat(),
        "lines": [entry(p)],
        "tenders": tenders or [cash(500)],
        "note": "Slip 17 by Amal",
    } | extra


def post(client, body):
    return client.post("/api/sales/manual", json=body)


def counter_value(db, store):
    db.expire_all()
    row = db.get(StoreCounter, store.id)
    return row.next_manual_number if row else 1


def nothing_written(db, store):
    assert db.scalar(select(Sale.id)) is None
    assert db.scalar(select(SaleLine.id)) is None
    assert db.scalar(select(SalePayment.id)) is None
    assert db.scalar(select(StockMovement.id).where(StockMovement.movement_type == "sold")) is None
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "sale.manual")) is None
    assert counter_value(db, store) == 1


def test_manual_sale_flagged_numbered_and_moves_stock(client, db, clock):
    store, manager, milk = shop(db, clock, client)
    r = post(client, manual_body(clock, milk))
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["is_manual"] is True and out["receipt_code"] == "M-000001"
    assert out["receipt_number"] is None and out["till_id"] is None and out["shift_id"] is None
    assert out["basket_id"] is None and out["manual_note"] == "Slip 17 by Amal"
    assert out["cashier_id"] == str(manager.id)
    assert (out["amount_minor"], out["total_minor"], out["tax_minor"]) == (500, 500, 65)
    assert (out["cash_tendered_minor"], out["change_minor"]) == (500, 0)
    (line,) = out["lines"]
    assert (line["price_source"], line["discount_minor"], line["original_price_minor"]) == (
        "manual",
        0,
        250,
    )
    (pay,) = out["payments"]
    assert (pay["method"], pay["is_cash"], pay["amount_minor"]) == ("cash", True, 500)
    mv = db.scalars(select(StockMovement)).all()
    assert [(m.movement_type, m.quantity_delta, m.reference_type) for m in mv] == [
        ("sold", -2, "sale")
    ]
    assert str(mv[0].reference_id) == out["id"]
    assert db.scalar(select(StockBalance.quantity).where(StockBalance.product_id == milk.id)) == -2
    # no shift, no drawer entry; second sale gets the next number
    assert db.scalar(select(DrawerEntry.id)) is None and db.scalar(select(Shift.id)) is None
    assert post(client, manual_body(clock, milk)).json()["receipt_code"] == "M-000002"
    (a,) = db.scalars(select(AuditLog).where(AuditLog.entity_id == out["id"])).all()
    assert a.action == "sale.manual"
    assert a.after["receipt_code"] == "M-000001" and a.after["total_minor"] == 500
    assert a.after["note"] == "Slip 17 by Amal" and "occurred_at" in a.after


def test_manual_sale_stores_occurred_at_as_given(client, db, clock):
    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk, days_ago=3)
    out = post(client, body).json()
    assert out["occurred_at"].startswith(body["occurred_at"][:19])
    assert out["recorded_at"].startswith(clock.now().isoformat()[:19])


def test_manual_sale_uses_tax_rate_at_occurred_at(client, db, clock):
    store, manager, milk = shop(db, clock, client)
    std = db.scalar(select(TaxClass).where(TaxClass.code == "STD"))
    # 10% was in force from ten days ago; STD went to 15% at the clock's now.
    tax_service._add_rate(system_ctx(db, clock), std, 1000, clock.now() - timedelta(days=10))
    old = post(client, manual_body(clock, milk, days_ago=5)).json()
    assert old["lines"][0]["tax_rate_bp"] == 1000 and old["tax_minor"] == 45
    # a class whose first rate starts now has no rate at an earlier time: refused
    new = make_tax_class(db, clock, code="NEW")
    fresh = product(db, clock, store, "FRESH", "1.00")
    fresh.tax_class_id = new.id
    db.flush()
    db.expire(fresh)
    r = post(client, manual_body(clock, fresh, days_ago=2))
    err(r, 409, "no_tax_rate")
    assert counter_value(db, store) == 2
    assert db.scalar(select(Sale.id).where(Sale.receipt_code == "M-000002")) is None


def test_manual_sale_business_day_from_occurred_at(client, db, clock):
    store, _, milk = shop(db, clock, client)
    # now = 2026-12-18 10:00Z = 13:00 Baghdad. Default cut-off midnight -> local date.
    out = post(client, manual_body(clock, milk, days_ago=3)).json()
    assert out["business_day"] == "2026-12-15"
    # the cut-off is 04:00 local: 22:30Z is 01:30 on the 17th, still business day the 16th
    body = manual_body(clock, milk)
    body["occurred_at"] = "2026-12-16T22:30:00+00:00"
    assert post(client, body).json()["business_day"] == "2026-12-16"
    body = manual_body(clock, milk)
    body["occurred_at"] = "2026-12-17T01:30:00+00:00"  # 04:30 local
    assert post(client, body).json()["business_day"] == "2026-12-17"
    # a non-UTC offset is accepted and stored as the same instant
    body = manual_body(clock, milk)
    body["occurred_at"] = "2026-12-17T09:00:00+03:00"
    assert post(client, body).json()["business_day"] == "2026-12-17"


def test_manual_sale_in_future_or_too_old_refused(client, db, clock):
    store, _, milk = shop(db, clock, client)
    future = manual_body(clock, milk, days_ago=-1)
    err(post(client, future), 422, "occurred_at_out_of_range")
    old = manual_body(clock, milk)
    old["occurred_at"] = (clock.now() - timedelta(days=14, seconds=1)).isoformat()
    err(post(client, old), 422, "occurred_at_out_of_range")
    nothing_written(db, store)
    # the edges are inclusive
    edge = manual_body(clock, milk)
    edge["occurred_at"] = (clock.now() - timedelta(days=14)).isoformat()
    assert post(client, edge).status_code == 201
    now = manual_body(clock, milk)
    now["occurred_at"] = clock.now().isoformat()
    assert post(client, now).status_code == 201


def test_manual_sale_naive_occurred_at_is_422(client, db, clock):
    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk)
    body["occurred_at"] = "2026-12-17T09:00:00"
    assert post(client, body).status_code == 422
    nothing_written(db, store)


def test_manual_sale_appears_in_store_z_manual_section(client, db, clock):
    store, manager, milk = shop(db, clock, client)
    out = post(client, manual_body(clock, milk, tenders=[cash(600)])).json()
    out2 = post(client, manual_body(clock, milk, tenders=[card(500)])).json()
    day = date.fromisoformat(out["business_day"])
    assert out2["business_day"] == out["business_day"]
    report = z_report(db, store.id, day, None)
    assert (report.manual.count, report.manual.total_minor) == (2, 1000)
    assert (report.sales.count, report.sales.total_minor) == (2, 1000)
    check_identity(report)
    assert {t.method: t.sales_minor for t in report.tenders} == {"cash": 500, "card": 500}


def test_manual_sale_with_till_counts_in_that_tills_report(client, db, clock):
    store, manager, milk = shop(db, clock, client)
    till, _ = make_till(db, clock, store)
    body = manual_body(clock, milk, till_id=str(till.id))
    out = post(client, body).json()
    assert out["till_id"] == str(till.id) and out["receipt_number"] is None
    assert db.get(TillCounter, till.id).next_receipt_number == 1
    day = date.fromisoformat(out["business_day"])
    store_r = z_report(db, store.id, day, None)
    till_r = z_report(db, store.id, day, till.id)
    assert store_r.manual.count == 1 and till_r.sales.count == 1
    assert till_r.manual.count == 0  # the manual section is store-wide only
    check_identity(store_r)
    check_identity(till_r)


def test_manual_sale_requires_permission(client, db, clock):
    store = make_store(db, clock)
    cashier = make_user(db, clock, store, role_code="cashier")
    login(client, cashier.username)
    p = product(db, clock, store, "MILK", "2.50")
    r = post(client, manual_body(clock, p))
    assert r.status_code == 403, r.text
    nothing_written(db, store)


def test_manual_sale_refused_in_a_till_session(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sign_in(client, "max")  # a manager's PIN session is cut down to till permissions
    r = post(client, manual_body(clock, p))
    assert r.status_code == 403, r.text
    nothing_written(db, store)


def test_manual_sale_unauthenticated_is_401(client, db, clock):
    store = make_store(db, clock)
    p = product(db, clock, store, "MILK", "2.50")
    assert post(client, manual_body(clock, p)).status_code == 401


def test_manual_sale_replay_returns_the_same_sale(client, db, clock):
    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk)
    first = post(client, body)
    clock.advance(timedelta(minutes=2))
    again = post(client, body)
    assert first.status_code == 201 and again.status_code == 200
    assert_replay(again.json(), first.json())
    assert len(db.scalars(select(Sale)).all()) == 1
    assert len(db.scalars(select(StockMovement)).all()) == 1
    assert counter_value(db, store) == 2


def test_manual_sale_same_key_with_another_slip_is_409(client, db, clock):
    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk)
    first = post(client, body)
    assert first.status_code == 201, first.text
    for change in (
        {"lines": [entry(milk, quantity=1, price=500)]},
        {"lines": [entry(milk, price=300)], "tenders": [cash(600)]},
        {"tenders": [cash(1000)]},
        {"occurred_at": (clock.now() - timedelta(days=2)).isoformat()},
        {"note": "Slip 18 by Amal"},
    ):
        err(post(client, body | change), 409, "idempotency_conflict")
    # the same moment in another time zone is the same slip
    moved = (clock.now() - timedelta(days=1)).astimezone(timezone(timedelta(hours=3))).isoformat()
    again = post(client, body | {"occurred_at": moved, "note": " Slip 17 by Amal "})
    assert again.status_code == 200
    assert_replay(again.json(), first.json())
    assert len(db.scalars(select(Sale)).all()) == 1 and counter_value(db, store) == 2


def test_manual_sale_key_used_by_a_till_sale_is_409(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    key = uuid4()
    r = complete(client, add(client, p, 2), [cash(500)], key=key)
    assert r.status_code == 201, r.text
    client.cookies.clear()
    manager = make_user(db, clock, store, role_code="manager")
    login(client, manager.username)
    body = manual_body(clock, p, idempotency_key=str(key))
    err(post(client, body), 409, "idempotency_conflict")
    assert db.scalar(select(Sale.id).where(Sale.is_manual.is_(True))) is None
    assert counter_value(db, store) == 1


def test_manual_sale_key_used_in_another_store_is_409(client, db, clock):
    store, _, milk = shop(db, clock, client)
    other = make_store(db, clock, code="OTHER")
    key = uuid4()
    body = manual_body(clock, milk, idempotency_key=str(key))
    assert post(client, body).status_code == 201
    other_manager = make_user(db, clock, other, role_code="manager")
    client.post("/api/auth/logout")
    login(client, other_manager.username)
    err(post(client, body), 409, "idempotency_conflict")
    assert counter_value(db, other) == 1


def test_manual_sale_key_race_unique_violation_replays(client, db, clock, monkeypatch):
    from supermarket.checkout import sale_service

    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk)
    first = post(client, body)
    # hide the committed sale from the early lookup: the insert then hits the unique index
    real = sale_service._by_key
    calls = {"n": 0}

    def blind_once(ctx, key):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(ctx, key)

    monkeypatch.setattr(sale_service, "_by_key", blind_once)
    again = post(client, body)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    assert counter_value(db, store) == 2  # the losing attempt consumed no number
    assert len(db.scalars(select(StockMovement)).all()) == 1


def test_manual_sale_card_number_in_note_refused_and_nothing_written(client, db, clock):
    store, _, milk = shop(db, clock, client)
    for note in (
        "paid by card 4111 1111 1111 1111",
        "4111-1111-1111-1111 Amal",
        "4111111111111111",
    ):
        r = post(client, manual_body(clock, milk, note=note))
        err(r, 422, "card_number")
    nothing_written(db, store)
    # a slip number and a time are fine
    ok = post(client, manual_body(clock, milk, note="Slip 20261218 0042, 10:15, approval 123456"))
    assert ok.status_code == 201, ok.text


@pytest.mark.parametrize(
    ("note", "code"), [("", "note_required"), ("   ", "note_required"), ("x" * 501, "note_invalid")]
)
def test_manual_sale_note_required_and_bounded(client, db, clock, note, code):
    store, _, milk = shop(db, clock, client)
    err(post(client, manual_body(clock, milk, note=note)), 422, code)
    nothing_written(db, store)


def test_manual_sale_note_is_trimmed_and_500_allowed(client, db, clock):
    store, _, milk = shop(db, clock, client)
    out = post(client, manual_body(clock, milk, note="  " + "x" * 500 + "  ")).json()
    assert out["manual_note"] == "x" * 500


def test_manual_sale_unknown_or_foreign_till_is_404(client, db, clock):
    store, _, milk = shop(db, clock, client)
    other = make_store(db, clock, code="OTHER")
    foreign, _ = make_till(db, clock, other, "X1")
    for till_id in (uuid4(), foreign.id):
        err(post(client, manual_body(clock, milk, till_id=str(till_id))), 404, "till_not_found")
    nothing_written(db, store)


def test_manual_sale_unknown_product_is_404(client, db, clock):
    store, _, milk = shop(db, clock, client)
    body = manual_body(
        clock, milk, lines=[{"product_id": str(uuid4()), "quantity": 1, "unit_price_minor": 100}]
    )
    assert post(client, body).status_code == 404
    nothing_written(db, store)


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ({"quantity": 0, "unit_price_minor": 250}, "quantity_invalid"),
        ({"quantity": 10_000, "unit_price_minor": 250}, "quantity_invalid"),
        ({"quantity": 1, "unit_price_minor": 0}, "amount_invalid"),
        ({"quantity": 1, "unit_price_minor": -5}, "amount_invalid"),
        ({"quantity": 1, "unit_price_minor": MAX_AMOUNT_MINOR + 1}, "amount_invalid"),
    ],
)
def test_manual_sale_line_bounds(client, db, clock, line, code):
    store, _, milk = shop(db, clock, client)
    body = manual_body(clock, milk, lines=[{"product_id": str(milk.id)} | line])
    err(post(client, body), 422, code)
    nothing_written(db, store)


def test_manual_sale_lines_count_bounds(client, db, clock):
    store, _, milk = shop(db, clock, client)
    assert post(client, manual_body(clock, milk, lines=[])).status_code == 422
    many = manual_body(clock, milk, lines=[entry(milk, 1, 1)] * 201)
    assert post(client, many).status_code == 422
    nothing_written(db, store)


def test_manual_sale_weight_line_rounds_once_and_bounds(client, db, clock):
    store, _, _ = shop(db, clock, client)
    cheese = product(db, clock, store, "CHEESE", "10.00", unit_type="weight")
    body = manual_body(clock, cheese, lines=[entry(cheese, 1250, 999)], tenders=[card(1249, "A1")])
    out = post(client, body).json()
    assert out["amount_minor"] == 1249  # 1250 g * 999 / 1000 = 1248.75
    over = manual_body(clock, cheese, lines=[entry(cheese, 100_001, 100)])
    err(post(client, over), 422, "quantity_invalid")


def test_manual_sale_tenders_settle_like_a_till_sale(client, db, clock):
    store, _, milk = shop(db, clock, client)
    # tender errors write nothing and consume no number
    err(post(client, manual_body(clock, milk, tenders=[cash(400)])), 422, "underpaid")
    err(post(client, manual_body(clock, milk, tenders=[card(500, "")])), 422, "reference_required")
    err(
        post(client, manual_body(clock, milk, tenders=[card(500, "4111 1111 1111 1111")])),
        422,
        "card_number",
    )
    err(
        post(client, manual_body(clock, milk, tenders=[{"method": "gold", "amount_minor": 500}])),
        422,
        "tender_unknown",
    )
    nothing_written(db, store)
    # change is stored; split tender rows
    out = post(client, manual_body(clock, milk, tenders=[cash(300), card(200, "AUTH-9")])).json()
    assert (out["cash_tendered_minor"], out["change_minor"]) == (300, 0)
    out = post(client, manual_body(clock, milk, tenders=[cash(1000)])).json()
    assert (out["cash_tendered_minor"], out["change_minor"]) == (1000, 500)
    assert [(p["method"], p["amount_minor"]) for p in out["payments"]] == [("cash", 500)]


def test_failed_write_consumes_no_number(client, db, clock, monkeypatch):
    from supermarket.checkout import sale_service

    store, _, milk = shop(db, clock, client)
    assert post(client, manual_body(clock, milk)).json()["receipt_code"] == "M-000001"

    def boom(*a, **k):
        raise RuntimeError("stock failed")

    monkeypatch.setattr(sale_service, "_sell_stock", boom)
    with pytest.raises(RuntimeError):
        post(client, manual_body(clock, milk))
    monkeypatch.undo()
    assert counter_value(db, store) == 2
    assert db.scalar(select(Sale.id).where(Sale.receipt_code == "M-000002")) is None
    assert post(client, manual_body(clock, milk)).json()["receipt_code"] == "M-000002"


def test_manual_sale_receipt_has_no_till(client, db, clock):
    store, _, milk = shop(db, clock, client)
    sale = post(client, manual_body(clock, milk, tenders=[card(500, "A-1")])).json()
    r = client.get(f"/api/sales/{sale['id']}/receipt")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["is_manual"] is True and d["till_code"] == ""
    assert d["receipt_code"] == "M-000001" and d["total_minor"] == 500


def test_manual_sale_response_models_and_note_not_in_other_fields(client, db, clock):
    store, _, milk = shop(db, clock, client)
    r = post(client, manual_body(clock, milk))
    assert set(r.json()) >= {"id", "lines", "payments", "is_manual", "manual_note"}
    got = client.get(f"/api/sales/{r.json()['id']}")
    assert got.status_code == 200 and got.json()["is_manual"] is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4111 1111 1111 1111", True),
        ("4111.1111.1111.1111", True),
        ("4111  1111 1111 1111", True),
        ("4111\n1111\n1111 1111", True),
        ("4111/1111/1111/1111", True),
        ("card 4111-1111-1111-1111 paid", True),
        ("ref 9 4111111111111111", True),
        ("slip 20261218 0042", False),
        ("1234 5678 1234 5678", False),
        ("12:30, approval 123456", False),
        ("", False),
    ],
)
def test_contains_card_number(text, expected):
    from supermarket.checkout import rules

    assert rules.contains_card_number(text) is expected


def test_manual_sale_note_over_2000_is_422_at_the_schema(client, db, clock):
    store, _, milk = shop(db, clock, client)
    assert post(client, manual_body(clock, milk, note="x" * 2001)).status_code == 422
    nothing_written(db, store)


def test_till_code_m_is_reserved(client_as, db):
    admin = client_as("admin")
    r = admin.post("/api/tills", json={"code": "M", "name": "x"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "till_code_reserved"
    assert admin.post("/api/tills", json={"code": "M1", "name": "x"}).status_code == 201
    # the database refuses it too, and a PATCH cannot change a code
    till_id = admin.get("/api/tills").json()[0]["id"]
    admin.patch(f"/api/tills/{till_id}", json={"code": "M", "name": "y"})
    assert db.get(Till, UUID(till_id)).code == "M1"
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text("update tills set code = 'M'"))
