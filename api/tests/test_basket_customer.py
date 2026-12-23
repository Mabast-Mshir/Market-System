"""Attaching a member to the till's basket: by scanning a member card or by choosing one."""

from uuid import uuid4

from sqlalchemy import select
from test_basket_promotions import current, promo
from test_customers import attach, enrol
from test_sales import add, cash, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale
from supermarket.checkout.settings_service import get_checkout_settings


def scan(client, code):
    r = client.post("/api/baskets/current/scan", json={"code": code})
    assert r.status_code == 200, r.text
    return r.json()


def audits(db, action):
    db.expire_all()
    return db.scalars(
        select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.occurred_at)
    ).all()


def test_scan_member_card_attaches_and_prices_members_only_promotion(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, members_only=True)
    c = enrol(client, phone="0790 123 4567", card_code="MEMBER77")
    b = add(client, p)
    assert (b["customer"], b["discount_minor"], b["totals"]["total_minor"]) == (None, 0, 200)
    b = scan(client, "member77")
    assert b["customer"] == {
        "id": c["id"],
        "name": "Layla Hassan",
        "phone_last4": "4567",
        "points_balance": None,
    }
    assert (b["discount_minor"], b["totals"]["total_minor"]) == (20, 180)
    assert len(b["lines"]) == 1  # the card is not a line
    (row,) = audits(db, "basket.customer_attach")
    assert row.after == {"customer_id": c["id"]} and row.entity_id == b["id"]
    # the sale is priced for the member and keeps the customer
    r = complete(client, b, [cash(180)])
    assert r.status_code == 201, r.text
    assert r.json()["total_minor"] == 180
    assert str(db.get(Sale, r.json()["id"]).customer_id) == c["id"]


def test_scan_card_with_no_basket_opens_one(client, db, clock):
    setup(db, clock, client)
    c = enrol(client, card_code="MEMBER77")
    b = scan(client, "MEMBER77")
    assert b["customer"]["id"] == c["id"] and b["lines"] == []
    assert current(client)["id"] == b["id"]


def test_scanning_another_card_replaces_the_member(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    a = enrol(client, card_code="MEMBER01")
    b2 = enrol(client, name="Omar", card_code="MEMBER02")
    add(client, p)
    scan(client, "MEMBER01")
    b = scan(client, "MEMBER02")
    assert b["customer"]["id"] == b2["id"]
    rows = audits(db, "basket.customer_attach")
    assert [r.after for r in rows] == [{"customer_id": a["id"]}, {"customer_id": b2["id"]}]
    assert rows[1].before == {"customer_id": a["id"]}
    scan(client, "MEMBER02")  # the same member again changes nothing
    assert len(audits(db, "basket.customer_attach")) == 2


def test_attach_and_detach_endpoints(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, members_only=True)
    c = enrol(client, phone="07700900123")
    err(client.delete("/api/baskets/current/customer"), 404, "not_found")
    b = attach(client, c["id"])  # opens a basket
    assert b["customer"]["id"] == c["id"]
    b = add(client, p)
    assert b["totals"]["total_minor"] == 180
    r = client.delete("/api/baskets/current/customer")
    assert r.status_code == 200, r.text
    assert r.json()["customer"] is None and r.json()["totals"]["total_minor"] == 200
    (row,) = audits(db, "basket.customer_detach")
    assert row.before == {"customer_id": c["id"]}
    r = client.post(
        "/api/baskets/current/customer",
        json={"customer_id": "00000000-0000-7000-8000-000000000000"},
    )
    err(r, 404, "not_found")


def test_suspend_and_resume_keep_the_member(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, members_only=True)
    c = enrol(client, card_code="MEMBER77")
    add(client, p)
    b = scan(client, "MEMBER77")
    r = client.post("/api/baskets/current/suspend")
    assert r.status_code == 200, r.text
    assert r.json()["customer"]["id"] == c["id"]
    (suspended,) = audits(db, "basket.suspend")
    assert suspended.after["customer_id"] == c["id"]
    assert suspended.after["total_minor"] == 180  # priced for the member
    r = client.post(f"/api/baskets/{b['id']}/resume")
    assert r.status_code == 200, r.text
    assert r.json()["customer"]["id"] == c["id"]
    (resumed,) = audits(db, "basket.resume")
    assert resumed.after["customer_id"] == c["id"]
    assert str(db.get(Basket, b["id"]).customer_id) == c["id"]


def test_sale_without_a_member_has_no_customer(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    r = complete(client, add(client, p), [cash(200)])
    assert r.status_code == 201, r.text
    assert db.get(Sale, r.json()["id"]).customer_id is None


def test_deleted_member_on_open_basket_counts_as_absent(client, db, clock, client_as):
    """R21: deleting a customer attached to an open basket takes the member off it."""
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, members_only=True)
    c = enrol(client, card_code="MEMBER77")
    add(client, p)
    shown = scan(client, "MEMBER77")
    assert shown["totals"]["total_minor"] == 180
    manager = client_as("manager")
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked"})
    assert r.status_code == 200, r.text
    b = current(client)
    assert b["customer"] is None
    assert (b["discount_minor"], b["totals"]["total_minor"]) == (0, 200)
    e = err(complete(client, shown, [cash(200)], expected=180), 409, "total_changed")
    assert e["details"] == {"total_minor": 200}
    r = complete(client, b, [cash(200)])
    assert r.status_code == 201, r.text
    assert db.get(Sale, r.json()["id"]).customer_id is None
    (done,) = audits(db, "sale.complete")
    assert done.after["customer_id"] is None


def test_basket_customer_shows_the_points_balance_only_while_loyalty_is_on(
    client, db, clock, client_as
):
    store, _, _ = setup(db, clock, client)
    c = enrol(client, phone="07700900123")
    b = attach(client, c["id"])
    assert b["customer"]["points_balance"] is None  # loyalty is off
    cfg = get_checkout_settings(db, store.id)
    cfg.loyalty_enabled = True
    db.commit()
    assert current(client)["customer"]["points_balance"] == 0  # no account yet
    r = client_as("manager").post(
        f"/api/customers/{c['id']}/points/adjust",
        json={"points": 250, "reason": "goodwill", "idempotency_key": str(uuid4())},
    )
    assert r.status_code == 201, r.text
    assert current(client)["customer"]["points_balance"] == 250
    # the till's own customer lookup and enrolment never carry a balance
    r = client.post("/api/till/customers/lookup", json={"phone": "07700900123"})
    assert "points_balance" not in r.json()[0]
