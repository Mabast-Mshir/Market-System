"""Promotions in the till's basket: every basket response is priced at the current moment."""

from datetime import timedelta

from factories import make_pin_user, system_ctx
from test_sales import add, product, setup

from supermarket.catalogue import service as catalogue
from supermarket.pricing import promotion_service as promos

SUE = {"username": "sue", "pin": "4821"}


def promo(db, clock, store, kind, *, products=(), categories=(), name=None, **fields):
    """A promotion created through the service, active from now for a week unless told."""
    fields.setdefault("ends_at", clock.now() + timedelta(days=7))
    body = promos.PromotionIn(
        name=name or {"en": kind},
        kind=kind,
        product_ids=[p.id for p in products],
        category_ids=list(categories),
        **fields,
    )
    return promos.create_promotion(system_ctx(db, clock, store.id), body)


def current(client):
    r = client.get("/api/baskets/current")
    assert r.status_code == 200, r.text
    return r.json()


def test_basket_shows_multibuy_saving_and_net_totals(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "1.99")
    three = promo(
        db,
        clock,
        store,
        "x_for_price",
        products=[p],
        name={"en": "3 for 5.00"},
        x=3,
        price_minor=500,
    )
    add(client, p, 2)
    b = add(client, p, 1)  # a second line of the same product: the bundle spans both
    first, second = b["lines"]
    assert [ln["amount_minor"] for ln in b["lines"]] == [398, 199]
    assert sum(ln["promotion_discount_minor"] for ln in b["lines"]) == 97
    assert [ln["net_minor"] for ln in b["lines"]] == [
        398 - first["promotion_discount_minor"],
        199 - second["promotion_discount_minor"],
    ]
    assert all(ln["discount_minor"] == 0 for ln in b["lines"])  # Phase 2 meaning: no override
    assert first["applications"] == [
        {"promotion_id": str(three.id), "discount_minor": first["promotion_discount_minor"]}
    ]
    # 15% inside 500: 65.2 -> 65
    assert b["totals"] == {
        "amount_minor": 500,
        "goods_total_minor": 500,  # no gift card loads
        "tax_minor": 65,
        "total_minor": 500,
        "bands": [{"rate_bp": 1500, "amount_minor": 500, "tax_minor": 65}],
    }
    assert b["discount_minor"] == 97
    assert b["promotions"] == [
        {
            "promotion_id": str(three.id),
            "name": {"en": "3 for 5.00"},
            "kind": "x_for_price",
            "saving_minor": 97,
            "line_ids": [first["id"], second["id"]],
        }
    ]
    assert current(client)["totals"]["total_minor"] == 500


def test_category_promotion_reaches_products_in_subcategories(client, db, clock):
    store, _, _ = setup(db, clock, client)
    ctx = system_ctx(db, clock, store.id)
    dairy = catalogue.create_category(ctx, parent_id=None, name={"en": "Dairy"})
    milk = catalogue.create_category(ctx, parent_id=dairy.id, name={"en": "Milk"})
    p = product(db, clock, store, "MILK", "2.00")
    catalogue.update_product(ctx, p.id, catalogue.ProductPatch(category_id=milk.id))
    promo(db, clock, store, "percent_off", categories=[dairy.id], percent_bp=1000)
    b = add(client, p)
    assert (b["lines"][0]["promotion_discount_minor"], b["totals"]["total_minor"]) == (20, 180)


def test_basket_reprices_when_promotion_starts(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(
        db,
        clock,
        store,
        "amount_off",
        products=[p],
        amount_minor=50,
        starts_at=clock.now() + timedelta(minutes=2),
    )
    b = add(client, p)
    assert (b["discount_minor"], b["totals"]["total_minor"], b["promotions"]) == (0, 200, [])
    clock.advance(timedelta(minutes=3))
    b = current(client)
    assert (b["discount_minor"], b["totals"]["total_minor"]) == (50, 150)
    assert b["lines"][0]["net_minor"] == 150


def test_members_only_needs_member(client, db, clock):
    # No customer is attached, so the members-only promotion does not apply.
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, members_only=True)
    b = add(client, p)
    assert (b["discount_minor"], b["totals"]["total_minor"], b["promotions"]) == (0, 200, [])


def test_override_line_takes_no_item_promotion(client, db, clock):
    store, _, _ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    p = product(db, clock, store, "SODA", "2.00")
    half = promo(db, clock, store, "percent_off", products=[p], percent_bp=5000)
    add(client, p)
    b = add(client, p)
    r = client.post(
        f"/api/baskets/current/lines/{b['lines'][0]['id']}/override",
        json={"unit_price_minor": 180, "reason": "dented", "approval": SUE},
    )
    assert r.status_code == 200, r.text
    overridden, priced = r.json()["lines"]
    assert overridden["price_source"] == "override"
    assert (overridden["discount_minor"], overridden["promotion_discount_minor"]) == (20, 0)
    assert (overridden["net_minor"], overridden["applications"]) == (180, [])
    assert (priced["promotion_discount_minor"], priced["net_minor"]) == (100, 100)
    assert r.json()["totals"]["total_minor"] == 280
    assert [x["line_ids"] for x in r.json()["promotions"]] == [[priced["id"]]]
    assert r.json()["promotions"][0]["promotion_id"] == str(half.id)


def test_voided_line_is_not_priced(client, db, clock):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "1.99")
    promo(db, clock, store, "x_for_price", products=[p], x=3, price_minor=500)
    b = add(client, p, 3)
    assert b["totals"]["total_minor"] == 500
    r = client.post(f"/api/baskets/current/lines/{b['lines'][0]['id']}/void", json={})
    assert r.status_code == 200, r.text
    (line,) = r.json()["lines"]
    assert line["voided_at"] is not None
    assert (line["promotion_discount_minor"], line["net_minor"], line["applications"]) == (
        0,
        597,
        [],
    )
    assert (r.json()["totals"]["total_minor"], r.json()["promotions"]) == (0, [])
