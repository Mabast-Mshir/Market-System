"""I1: no card number gets in through a tender reference or any free-text reason."""

from uuid import uuid4

import pytest
from factories import make_pin_user
from sqlalchemy import select
from test_returns import SUE, refund, sell, staff
from test_sales import add, card, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.checkout.rules import clean_reference

CARDS = ["4111.1111.1111.1111", "auth 4111111111111111", "4111111111111111/123"]


@pytest.mark.parametrize("text", CARDS)
def test_clean_reference_refuses_card_numbers_hidden_in_text(text):
    with pytest.raises(ValueError, match="card_number"):
        clean_reference(text)


@pytest.mark.parametrize("text", CARDS)
def test_sale_reference_with_card_number_is_refused(client, db, clock, text):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p, 2)
    err(complete(client, b, [card(500, text)]), 422, "card_number")


@pytest.mark.parametrize("text", CARDS)
def test_basket_reasons_refuse_card_numbers(client, db, clock, text):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    p = product(db, clock, store, "MILK", "2.50")
    line = add(client, p, 2)["lines"][0]
    url = f"/api/baskets/current/lines/{line['id']}"
    err(client.post(f"{url}/void", json={"reason": text}), 422, "card_number")
    over = {"unit_price_minor": 200, "reason": text, "approval": SUE}
    err(client.post(f"{url}/override", json=over), 422, "card_number")
    void = {"reason": text, "approval": SUE}
    err(client.post("/api/baskets/current/void", json=void), 422, "card_number")
    assert db.scalar(select(AuditLog.id).where(AuditLog.action.like("basket%void%"))) is None


@pytest.mark.parametrize("text", CARDS)
def test_cash_movement_and_no_sale_reasons_refuse_card_numbers(client, db, clock, text):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    move = {
        "idempotency_key": str(uuid4()),
        "kind": "paid_in",
        "amount_minor": 100,
        "reason": text,
        "approval": SUE,
    }
    err(client.post("/api/shifts/current/cash-movements", json=move), 422, "card_number")
    no_sale = {"idempotency_key": str(uuid4()), "reason": text, "approval": SUE}
    err(client.post("/api/till/no-sale", json=no_sale), 422, "card_number")


@pytest.mark.parametrize("text", CARDS)
def test_return_reason_and_reference_refuse_card_numbers(client, db, clock, text):
    store, *_ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [card(500, "AUTH-7")])
    err(refund(client, sale, [(0, 1, "sellable")], reason=text), 422, "card_number")
    err(
        refund(client, sale, [(0, 1, "sellable")], method="card", reference=text),
        422,
        "card_number",
    )
    err(refund(client, None, [(p, 1, "sellable")], reason=text), 422, "card_number")


@pytest.mark.parametrize("text", CARDS)
def test_stock_adjustment_reason_refuses_card_numbers(db, clock, client_as, text):
    from factories import make_product

    from supermarket.stores.models import Store

    manager = client_as("manager")
    product = make_product(db, clock, db.scalars(select(Store)).first())
    body = {
        "product_id": str(product.id),
        "movement_type": "count_correction",
        "quantity_delta": 1,
        "reason": text,
        "idempotency_key": str(uuid4()),
    }
    err(manager.post("/api/stock/adjustments", json=body), 422, "card_number")
