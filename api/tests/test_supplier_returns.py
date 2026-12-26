"""Goods returned to a supplier: batches, stock below zero, voiding, replays and costs."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from factories import without_ids
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from test_delivery_corrections import (
    FEB,
    JAN,
    MAR,
    correct,
    delivered,
    held,
    moves,
    posted_line,
    sell,
    sound,
)
from test_goods_in import MICRO, balance, world  # noqa: F401 - world is a fixture
from test_goods_in_concurrency import seller, shop  # noqa: F401 - shop is a fixture
from test_purchase_orders import (  # noqa: F401 - committed is a fixture
    beside,
    buyer_with,
    committed,
    ok,
)
from test_suppliers import audits, error, new_supplier
from test_supply_import import full_ctx

from supermarket.auth.permissions import Permission
from supermarket.purchasing import supplier_returns
from supermarket.purchasing.supplier_return_models import SupplierReturn
from supermarket.purchasing.supplier_returns import SupplierReturnIn, SupplierReturnLineIn
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBalance, StockBatchEntry, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stores.models import StoreCounter

RETURNS = "/api/supplier-returns"


def item(product, quantity, batch=None, **extra):
    sent = {"product_id": str(product.id), "quantity": quantity, "reason": "Damaged pack"}
    return sent | ({"batch_id": batch} if batch else {}) | extra


def send_back(client, supplier, *lines, **extra):
    sent = {"supplier_id": supplier["id"], "lines": list(lines), "idempotency_key": str(uuid4())}
    return client.post(RETURNS, json=sent | extra)


def returned(client, supplier, *lines, **extra):
    response = send_back(client, supplier, *lines, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def void(client, made, reason="Not collected"):
    return client.post(f"{RETURNS}/{made['id']}/void", json={"reason": reason})


def test_supplier_return_draws_the_named_batch(world, db):  # noqa: F811
    manager, store, acme, milk, _, yog, _ = world
    delivered(manager, acme, yog, 10, expiry_date=JAN)
    _, late = delivered(manager, acme, yog, 10, expiry_date=FEB, lot_code="L2")
    delivered(manager, acme, milk, 12)
    made = returned(
        manager,
        acme,
        item(yog, 2),
        item(yog, 10, late["batch_id"]),
        item(milk, 3),
        credit_note_number=" CN-9 ",
        expected_credit_minor=700,
        notes="Call first",
    )
    assert held(db, yog) == [(JAN, 8), (FEB, 0)]
    assert balance(db, store, yog) == (8, 50 * MICRO) and balance(db, store, milk)[0] == 9
    assert (made["number"], made["status"], made["line_count"]) == ("SR-000001", "posted", 3)
    assert (made["credit_note_number"], made["expected_credit_minor"]) == ("CN-9", 700)
    assert made["notes"] == "Call first" and made["posted_by_name"]
    assert [ln["quantity"] for ln in made["lines"]] == [2, 10, 3]  # as they were sent
    assert (made["lines"][1]["lot_code"], made["lines"][1]["expiry_date"]) == ("L2", FEB)
    assert made["lines"][1]["unit_cost_micro"] == 50 * MICRO
    rows = db.scalars(
        select(StockMovement).where(StockMovement.movement_type == "supplier_return")
    ).all()
    assert {m.quantity_delta for m in rows} == {-2, -10, -3}
    for m in rows:
        assert (m.reference_type, str(m.reference_id)) == ("supplier_return", made["id"])
        assert (m.unit_cost_micro, m.reason) == (50 * MICRO, "Damaged pack")
    (entry,) = audits(db, "supplier_return.post")
    assert entry.after["number"] == "SR-000001" and "Call first" not in str(entry.after)
    assert "700" not in without_ids(entry.after)
    sound(db, store)


def test_a_line_without_a_batch_leaves_the_named_one(world, db):  # noqa: F811
    """Whatever the order of the lines, the goods named by batch come from that batch."""
    manager, store, acme, _, _, yog, _ = world
    _, early = delivered(manager, acme, yog, 5, expiry_date=JAN)
    delivered(manager, acme, yog, 5, expiry_date=FEB)
    made = returned(manager, acme, item(yog, 4), item(yog, 5, early["batch_id"]))
    assert held(db, yog) == [(JAN, 0), (FEB, 1)]
    drawn = db.execute(
        select(StockMovement.quantity_delta, StockBatchEntry.batch_id)
        .join(StockBatchEntry, StockBatchEntry.movement_id == StockMovement.id)
        .where(StockMovement.reference_id == UUID(made["id"]))
    ).all()
    assert {q: str(batch) == early["batch_id"] for q, batch in drawn} == {-4: False, -5: True}
    sound(db, store)


def test_a_named_batch_must_fit(world, db, clock):  # noqa: F811
    manager, store, acme, milk, _, yog, _ = world
    _, row = delivered(manager, acme, yog, 10, expiry_date=JAN)
    delivered(manager, acme, milk, 10)
    batch = row["batch_id"]
    sell(db, clock, store, yog, 4)
    for lines in ([item(yog, 7, batch)], [item(yog, 4, batch), item(yog, 3, batch)]):
        refused = error(send_back(manager, acme, *lines, allow_negative=True), 409, "batch_short")
        assert refused["details"] == {"batch_id": batch, "remaining": 6}
    error(send_back(manager, acme, item(milk, 1, batch)), 422, "stock_batch_invalid")
    error(send_back(manager, acme, item(yog, 1, str(uuid4()))), 422, "stock_batch_invalid")
    returned(manager, acme, item(yog, 4, batch), item(yog, 2, batch))
    assert held(db, yog) == [(JAN, 0)]


def test_more_than_the_recorded_stock_needs_a_confirmation(world, db):  # noqa: F811
    manager, store, acme, milk, _, yog, _ = world
    delivered(manager, acme, yog, 5, expiry_date=JAN)
    lines = [item(yog, 4), item(yog, 3), item(milk, 1)]
    refused = error(send_back(manager, acme, *lines), 409, "supplier_return_over_stock")
    assert refused["details"]["products"] == [
        {"product_id": str(yog.id), "balance": 5, "quantity": 7},
        {"product_id": str(milk.id), "balance": 0, "quantity": 1},
    ]
    made = returned(manager, acme, *lines, allow_negative=True)
    assert balance(db, store, yog)[0] == -2 and balance(db, store, milk) == (-1, None)
    assert held(db, yog) == [(JAN, 0)]
    assert [ln["unit_cost_micro"] for ln in made["lines"]] == [50 * MICRO, 50 * MICRO, None]
    # brought back: 5 of the 7 came from the batch
    ok(void(manager, made))
    assert balance(db, store, yog) == (5, 50 * MICRO) and held(db, yog) == [(JAN, 5)]
    assert balance(db, store, milk) == (0, None)
    sound(db, store)


def test_supplier_return_void(world, db, clock):  # noqa: F811
    manager, store, acme, _, _, yog, _ = world
    delivered(manager, acme, yog, 5, expiry_date=JAN)
    delivered(manager, acme, yog, 5, expiry_date=FEB)
    made = returned(manager, acme, item(yog, 7))
    assert held(db, yog) == [(JAN, 0), (FEB, 3)]
    delivered(manager, acme, yog, 3, pack_size=1, pack_cost_minor=80, expiry_date=MAR)
    assert balance(db, store, yog) == (6, 65 * MICRO)
    error(void(manager, made, "  "), 422, "reason_required")
    error(void(manager, made, "4111111111111111"), 422, "card_number")
    voided = ok(void(manager, made))
    assert (voided["status"], voided["void_reason"]) == ("voided", "Not collected")
    assert voided["voided_at"] and voided["voided_by_name"]
    assert balance(db, store, yog) == (13, 65 * MICRO)  # the average stays
    assert held(db, yog) == [(JAN, 5), (FEB, 5), (MAR, 3)]
    (moved,) = moves(db, yog)
    assert (moved.quantity_delta, moved.unit_cost_micro) == (7, 50 * MICRO)  # as they left
    (entry,) = audits(db, "supplier_return.void")
    assert entry.reason == "Not collected"
    # once only: the same request changes nothing, another one is refused
    assert ok(void(manager, made)) == voided | {"replayed_at": voided["voided_at"]}
    error(void(manager, made, "Again"), 409, "supplier_return_voided")
    assert balance(db, store, yog)[0] == 13
    sound(db, store)


def test_void_after_the_stock_was_sold_short(world, db, clock):  # noqa: F811
    """What was sold in the meantime is not in the batches again: the earliest date went."""
    manager, store, acme, _, _, yog, _ = world
    delivered(manager, acme, yog, 5, expiry_date=JAN)
    delivered(manager, acme, yog, 5, expiry_date=FEB)
    made = returned(manager, acme, item(yog, 10))
    sell(db, clock, store, yog, 7)
    ok(void(manager, made))
    assert balance(db, store, yog)[0] == 3
    assert held(db, yog) == [(JAN, 0), (FEB, 3)]
    sound(db, store)


def test_void_follows_a_batch_to_its_corrected_date(world, db):  # noqa: F811
    manager, store, acme, milk, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 5, expiry_date=JAN)
    made = returned(manager, acme, item(yog, 2, row["batch_id"]))
    ok(correct(manager, receipt, row, expiry_date=FEB))
    ok(correct(manager, receipt, row, expiry_date=MAR))
    ok(void(manager, made))
    assert held(db, yog) == [(JAN, 0), (FEB, 0), (MAR, 5)]
    # or to no batch at all, when the date was taken away
    receipt, row = delivered(manager, acme, milk, 5, expiry_date=JAN)
    made = returned(manager, acme, item(milk, 2))
    ok(correct(manager, receipt, row, expiry_date=None))
    ok(void(manager, made))
    assert balance(db, store, milk)[0] == 5 and held(db, milk) == [(JAN, 0)]
    sound(db, store)


def test_a_return_sent_twice_is_one(world, db):  # noqa: F811
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    key = str(uuid4())
    made = returned(manager, acme, item(milk, 2), idempotency_key=key)
    again = returned(manager, acme, item(milk, 2), idempotency_key=key)
    assert again == made | {"replayed_at": made["posted_at"]}
    late = send_back(manager, acme, item(milk, 3), idempotency_key=key)
    error(late, 409, "idempotency_conflict")
    assert balance(db, store, milk)[0] == 10
    assert returned(manager, acme, item(milk, 1))["number"] == "SR-000002"


@pytest.mark.parametrize(
    ("line", "extra", "code"),
    [
        ({}, {"lines": []}, "supplier_return_empty"),
        ({"quantity": 0}, {}, "quantity_invalid"),
        ({"quantity": 10**12 + 1}, {}, "quantity_invalid"),
        ({"reason": " "}, {}, "reason_required"),
        ({"reason": "4111111111111111"}, {}, "card_number"),
        ({}, {"notes": "4111111111111111"}, "card_number"),
        ({}, {"notes": "x" * 1001}, "order_notes_too_long"),
        ({}, {"credit_note_number": "4111111111111111"}, "card_number"),
        ({}, {"credit_note_number": "x" * 61}, "receipt_text_too_long"),
        ({}, {"expected_credit_minor": -1}, "amount_invalid"),
        ({}, {"expected_credit_minor": 2**53}, "amount_invalid"),
        ({"quantity": True}, {}, "invalid_request"),
    ],
)
def test_return_input_is_checked(world, line, extra, code):  # noqa: F811
    manager, _, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    error(send_back(manager, acme, item(milk, 1) | line, **extra), 422, code)


def test_unknown_things_and_the_line_limit(world, monkeypatch):  # noqa: F811
    manager, _, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    error(send_back(manager, {"id": str(uuid4())}, item(milk, 1)), 404, "not_found")
    unknown = item(milk, 1) | {"product_id": str(uuid4())}
    error(send_back(manager, acme, unknown), 404, "not_found")
    error(manager.get(f"{RETURNS}/{uuid4()}"), 404, "not_found")
    error(void(manager, {"id": uuid4()}), 404, "not_found")
    monkeypatch.setattr(supplier_returns, "LINES_MAX", 1)
    both = send_back(manager, acme, item(milk, 1), item(milk, 1))
    error(both, 422, "supplier_return_too_many_lines")


def test_a_role_for_supplier_returns_alone_can_record_one(world, db, clock, client_as):  # noqa: F811
    """The page reads the suppliers and scans the goods: no other permission is needed for it."""
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    keeper = buyer_with(db, clock, store, client_as, Permission.SUPPLIER_RETURNS_MANAGE)
    assert acme["id"] in [s["id"] for s in ok(keeper.get("/api/suppliers"))["items"]]
    found = ok(keeper.post("/api/stock/scan", json={"code": milk.sku}))
    assert found["product_id"] == str(milk.id)
    assert keeper.get(f"{RETURNS}/batches/{milk.id}").status_code == 200
    returned(keeper, acme, item(milk, 1))
    refused = keeper.post("/api/suppliers", json={"code": "Z", "name": "Z"})
    error(refused, 403, "forbidden")


def test_costs_need_costs_view(world, db, clock, client_as):  # noqa: F811
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 12, pack_cost_minor=7776)  # 648 each
    error(client_as("stock_clerk").get(RETURNS), 403, "forbidden")
    keeper = buyer_with(db, clock, store, client_as, Permission.SUPPLIER_RETURNS_MANAGE)
    priced = send_back(keeper, acme, item(milk, 1), expected_credit_minor=5)
    error(priced, 403, "forbidden")
    returned(keeper, acme, item(milk, 1))
    made = returned(manager, acme, item(milk, 1), expected_credit_minor=64899)
    seen = [ok(keeper.get(f"{RETURNS}/{made['id']}")), ok(keeper.get(RETURNS))]
    seen.append(ok(void(keeper, made)))
    for shown in seen:
        assert "648" not in without_ids(shown)
    assert seen[0]["expected_credit_minor"] is None
    assert seen[0]["lines"][0]["unit_cost_micro"] is None


def test_returns_are_listed_newest_first(world):  # noqa: F811
    manager, _, acme, milk, *_ = world
    best = new_supplier(manager, "BEST")
    delivered(manager, acme, milk, 12)
    made = [returned(manager, s, item(milk, 1))["number"] for s in (acme, best, acme)]
    page = ok(manager.get(RETURNS, params={"limit": 2}))
    assert [r["number"] for r in page["items"]] == made[:0:-1]
    rest = ok(manager.get(RETURNS, params={"limit": 2, "cursor": page["next_cursor"]}))
    assert ([r["number"] for r in rest["items"]], rest["next_cursor"]) == (made[:1], None)
    only = ok(manager.get(RETURNS, params={"supplier_id": best["id"]}))
    assert [r["number"] for r in only["items"]] == [made[1]]


def test_a_posted_return_cannot_be_rewritten(world, db):  # noqa: F811
    manager, _, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    returned(manager, acme, item(milk, 1))
    for statement in (
        "update supplier_return_lines set quantity = 5",
        "update supplier_returns set number = 'x'",
        "delete from supplier_returns",
    ):
        with pytest.raises(DBAPIError, match="permission denied"), db.begin_nested():
            db.execute(text(statement))


# ---- on real connections ----------------------------------------------------------------------


def returning(clock, world, key, *lines):  # noqa: F811
    data = SupplierReturnIn(
        supplier_id=world["supplier"],
        lines=[
            SupplierReturnLineIn(product_id=p, quantity=q, batch_id=b, reason="r")
            for p, q, b in lines
        ],
        idempotency_key=key,
    )

    def run(session):
        ctx = full_ctx(session, clock, world["store"])
        return supplier_returns.create_supplier_return(ctx, data)[0].number

    return run


def test_one_key_at_once_is_one_return(committed, app_engine, clock):  # noqa: F811
    posted_line(app_engine, clock, committed, 10)
    product = committed["product"]
    post = returning(clock, committed, uuid4(), (product, 2, None))
    with Session(app_engine) as s:
        assert post(s) == "SR-000001"
        assert beside(app_engine, s, post) == ["SR-000001"]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (committed["store"], product)).quantity == 8
        assert s.get(StoreCounter, committed["store"]).next_sr_number == 2
        assert s.scalar(select(func.count()).select_from(SupplierReturn)) == 1


def test_the_batch_is_judged_after_the_till_sold_from_it(shop, app_engine, clock):  # noqa: F811
    ids = posted_line(app_engine, clock, shop, 5, expiry_date="2027-01-10")
    product = shop["products"][0]
    with Session(app_engine) as s:
        batch = s.scalar(
            text("select batch_id from goods_receipt_lines where id = :i"), {"i": ids[1]}
        )
    with Session(app_engine) as s:
        seller(shop, 0)(s)
        post = returning(clock, shop, uuid4(), (product, 5, UUID(str(batch))))
        assert beside(app_engine, s, post) == ["batch_short"]


def test_returns_and_tills_do_not_deadlock(shop, app_engine, clock):  # noqa: F811
    """The lines name the products in the opposite order of the locks."""
    posted_line(app_engine, clock, shop, 5)
    first, second = shop["products"]
    with Session(app_engine) as s:
        full = full_ctx(s, clock, shop["store"])
        data = SupplierReturnIn(
            supplier_id=shop["supplier"],
            lines=[
                SupplierReturnLineIn(product_id=p, quantity=1, reason="r") for p in (second, first)
            ],
            allow_negative=True,
            idempotency_key=uuid4(),
        )
        made, _ = supplier_returns.create_supplier_return(full, data)
        return_id = made.id
        assert beside(app_engine, s, seller(shop, 1)) == ["sold"]

    def undo(session):
        ctx = full_ctx(session, clock, shop["store"])
        return supplier_returns.void_supplier_return(ctx, return_id, "r")[0].status

    with Session(app_engine) as s:
        undo(s)
        assert beside(app_engine, s, seller(shop, 0)) == ["sold"]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (shop["store"], first)).quantity == 3
        assert s.get(StockBalance, (shop["store"], second)).quantity == -2
        assert verify_ledger(s.connection(), shop["store"]) == []


def test_voiding_twice_at_once_brings_the_goods_back_once(
    committed,  # noqa: F811
    app_engine,
    clock,
):
    posted_line(app_engine, clock, committed, 10)
    product = committed["product"]
    with Session(app_engine) as s:
        returning(clock, committed, uuid4(), (product, 4, None))(s)
        s.commit()
        return_id = s.scalar(select(SupplierReturn.id))

    def undo(session):
        ctx = full_ctx(session, clock, committed["store"])
        return supplier_returns.void_supplier_return(ctx, return_id, "r")[0].status

    with Session(app_engine) as s:
        undo(s)
        assert beside(app_engine, s, undo) == ["voided"]
    with Session(app_engine) as s:
        assert s.get(StockBalance, (committed["store"], product)).quantity == 10


@pytest.mark.parametrize("dated", [JAN, FEB])
def test_a_void_after_more_was_sold_and_sent_back_than_came(world, db, clock, dated):  # noqa: F811
    """10 typed, 6 sold and 4 sent back; then the delivery is corrected to 8, and its date too or
    not. Voiding the return puts 2 back in the batch, all that can be left of the 8. The other 2
    have no known batch."""
    manager, store, acme, _, _, yog, _ = world
    receipt, row = delivered(manager, acme, yog, 10, expiry_date=JAN)
    sell(db, clock, store, yog, 6)
    made = returned(manager, acme, item(yog, 4, row["batch_id"]))
    sell(db, clock, store, yog, -5, MovementType.CUSTOMER_RETURN)  # no known batch
    if dated != JAN:
        ok(correct(manager, receipt, row, expiry_date=dated))
    ok(correct(manager, receipt, row, quantity=8))
    ok(void(manager, made))
    assert [q for d, q in held(db, yog) if d == dated] == [2]
    assert sum(q for _, q in held(db, yog)) == 2
    assert balance(db, store, yog)[0] == 7
    sound(db, store)


def test_a_repeated_request_says_when_it_was_recorded(world, db, clock):  # noqa: F811
    manager, store, acme, milk, *_ = world
    delivered(manager, acme, milk, 12)
    key = str(uuid4())
    first = returned(manager, acme, item(milk, 3), idempotency_key=key)
    assert first["replayed_at"] is None
    clock.advance(timedelta(minutes=5))
    again = returned(manager, acme, item(milk, 3), idempotency_key=key)
    assert again == first | {"replayed_at": first["posted_at"]}
    gone = ok(void(manager, first))
    assert gone["replayed_at"] is None and gone["voided_at"] != first["posted_at"]
    clock.advance(timedelta(minutes=5))
    assert ok(void(manager, first)) == gone | {"replayed_at": gone["voided_at"]}
    assert balance(db, store, milk)[0] == 12
    assert "replayed_at" not in ok(manager.get(f"{RETURNS}/{first['id']}"))


def test_the_open_batches_to_choose_from(world, client_as):  # noqa: F811
    manager, _, acme, milk, _, yog, _ = world
    _, late = delivered(manager, acme, yog, 10, expiry_date=FEB, lot_code="L2")
    _, early = delivered(manager, acme, yog, 4, expiry_date=JAN)
    _, used = delivered(manager, acme, yog, 5, expiry_date=MAR)
    returned(manager, acme, item(yog, 5, used["batch_id"]))
    delivered(manager, acme, milk, 12)
    batches = ok(manager.get(f"{RETURNS}/batches/{yog.id}"))
    assert batches == [
        {"id": early["batch_id"], "lot_code": None, "expiry_date": JAN, "quantity_remaining": 4},
        {"id": late["batch_id"], "lot_code": "L2", "expiry_date": FEB, "quantity_remaining": 10},
    ]
    assert ok(manager.get(f"{RETURNS}/batches/{milk.id}")) == []
    error(manager.get(f"{RETURNS}/batches/{uuid4()}"), 404, "not_found")
    # who records waste says which date is on it
    clerk = client_as("stock_clerk")
    assert ok(clerk.get(f"{RETURNS}/batches/{yog.id}")) == batches
    assert clerk.get(RETURNS).status_code == 403
    error(client_as("cashier").get(f"{RETURNS}/batches/{yog.id}"), 403, "forbidden")


def test_what_open_batches_hold_is_hidden_while_the_product_is_counted(world, client_as):  # noqa: F811
    manager, _, acme, _, _, yog, _ = world
    delivered(manager, acme, yog, 4, expiry_date=JAN)
    clerk = client_as("stock_clerk")
    ok(clerk.put(f"/api/stock-counts/{uuid4()}", json={"scope": "all"}))

    def held(client):
        batches = ok(client.get(f"{RETURNS}/batches/{yog.id}"))
        return [(b["expiry_date"], b["quantity_remaining"]) for b in batches]

    assert held(clerk) == [(JAN, None)]
    assert held(manager) == [(JAN, 4)]
