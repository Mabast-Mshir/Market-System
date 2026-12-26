from datetime import UTC, date, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from factories import assert_replay, make_pin_user, make_store, make_user, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from test_sales import add, card, cash, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.checkout import rules
from supermarket.checkout.sale_models import Sale
from supermarket.checkout.tills_models import TillCounter
from supermarket.fiscal import active_module
from supermarket.returns import service as return_service
from supermarket.returns.models import Return, ReturnLine
from supermarket.returns.service import ReturnBody
from supermarket.shifts.models import DrawerEntry, Shift
from supermarket.shifts.service import expected_cash
from supermarket.stock.batches import NewBatch
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBalance, StockBatch, StockBatchEntry, StockMovement
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement

KEY_USED = "idempotency_conflict"
SUE = {"username": "sue", "pin": "4821"}
MAX = {"username": "max", "pin": "4821"}


def staff(db, clock, store):
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    make_pin_user(db, clock, store, role_code="manager", username="max")


def sell(client, p, quantity, tenders, key=None):
    b = add(client, p, quantity)
    r = complete(client, b, tenders)
    assert r.status_code == 201, r.text
    return r.json()


def body(sale, lines, *, method="cash", approval=SUE, key=None, **extra):
    """lines: [(sale line index or product, quantity, disposition)]"""
    out = []
    for target, quantity, disposition in lines:
        entry = {"quantity": quantity, "disposition": disposition}
        if sale is not None:
            entry["sale_line_id"] = sale["lines"][target]["id"]
        else:
            entry["product_id"] = str(target.id)
        out.append(entry)
    data = {
        "idempotency_key": str(key or uuid4()),
        "sale_id": sale["id"] if sale else None,
        "lines": out,
        "method": method,
    }
    if approval is not None:
        data["approval"] = approval
    return data | extra


def refund(client, sale, lines, **kw):
    return client.post("/api/returns", json=body(sale, lines, **kw))


def balance(db, p):
    row = db.scalar(select(StockBalance).where(StockBalance.product_id == p.id))
    return row.quantity if row else 0


def next_number(db, till):
    db.expire_all()
    return db.get(TillCounter, till.id).next_receipt_number


def nothing_returned(db, till, *, numbers=2):
    db.expire_all()
    assert db.scalar(select(Return.id)) is None
    assert db.scalar(select(ReturnLine.id)) is None
    assert next_number(db, till) == numbers
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "refund")) is None
    assert (
        db.scalar(select(StockMovement.id).where(StockMovement.reference_type == "return")) is None
    )
    assert db.scalar(select(AuditLog.id).where(AuditLog.action.like("refund.%"))) is None


def test_three_single_returns_refund_exact_line_total(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    # 3 g at 3333.33 per kg: amount 1000 (999.999 rounds once), tax 130 inside it
    p = product(db, clock, store, "CHEESE", "3333.33", unit_type="weight")
    sale = sell(client, p, 3, [cash(1000)])
    assert (sale["amount_minor"], sale["tax_minor"]) == (1000, 130)
    outs = [refund(client, sale, [(0, 1, "sellable")]) for _ in range(3)]
    assert [o.status_code for o in outs] == [201, 201, 201]
    lines = [o.json()["lines"][0] for o in outs]
    assert [ln["refund_minor"] for ln in lines] == [333, 334, 333]
    assert sum(ln["tax_minor"] for ln in lines) == 130
    assert [o.json()["refund_minor"] for o in outs] == [333, 334, 333]
    assert sum(o.json()["tax_minor"] for o in outs) == 130
    err(refund(client, sale, [(0, 1, "sellable")]), 409, "over_return")


def test_cannot_return_more_than_sold_across_returns(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    assert refund(client, sale, [(0, 1, "sellable")]).status_code == 201
    r = refund(client, sale, [(0, 2, "sellable")])
    err(r, 409, "over_return")
    assert r.json()["error"]["details"] == {
        "sale_line_id": sale["lines"][0]["id"],
        "remaining": 1,
    }
    db.expire_all()
    assert len(db.scalars(select(Return)).all()) == 1
    assert next_number(db, till) == 3  # the failure consumed no number
    assert balance(db, p) == -2 + 1


def test_same_sale_line_twice_is_refused(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    r = refund(client, sale, [(0, 1, "sellable"), (0, 1, "sellable")])
    err(r, 422, "duplicate_line")
    nothing_returned(db, till)


def test_refund_uses_price_paid_not_current_price(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    from factories import set_price

    set_price(db, clock, store, p, "9.00")
    r = refund(client, sale, [(0, 1, "sellable")])
    assert r.status_code == 201, r.text
    assert r.json()["refund_minor"] == 250
    assert r.json()["lines"][0]["unit_price_minor"] == 250


def test_override_discount_refunded_at_discounted_amount(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    b = add(client, p, 2)
    r = client.post(
        f"/api/baskets/current/lines/{b['lines'][0]['id']}/override",
        json={"unit_price_minor": 200, "reason": "damaged box", "approval": SUE},
    )
    assert r.status_code == 200, r.text
    sale = complete(client, b, [cash(400)]).json()
    out = refund(client, sale, [(0, 2, "sellable")])
    assert out.status_code == 201, out.text
    assert out.json()["refund_minor"] == 400  # not 500


def test_no_receipt_return_needs_supervisor_cash_only_current_price(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    base = {"reason": "lost receipt"}
    err(refund(client, None, [(p, 2, "sellable")], approval=None, **base), 403, "approval_required")
    err(
        refund(client, None, [(p, 2, "sellable")], method="card", reference="A1", **base),
        422,
        "method_not_allowed",
    )
    err(refund(client, None, [(p, 2, "sellable")]), 422, "reason_required")
    err(refund(client, None, [(p, 2, "sellable")], reason="   "), 422, "reason_required")
    err(refund(client, None, [(p, 2, "sellable")], reason="x" * 201), 422, "reason_required")
    nothing_returned(db, till, numbers=1)
    r = refund(client, None, [(p, 2, "sellable")], **base)
    assert r.status_code == 201, r.text
    out = r.json()
    ln = out["lines"][0]
    assert (out["refund_minor"], out["tax_minor"], out["sale_id"]) == (500, 65, None)
    assert (ln["sale_line_id"], ln["unit_price_minor"], ln["tax_rate_bp"]) == (None, 250, 1500)
    assert out["receipt_code"] == "T1-R000001" and out["reason"] == "lost receipt"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "refund.no_receipt"))
    sue = db.scalar(text("select id from users where username = 'sue'"))
    assert entry.approved_by == sue and entry.reason == "lost receipt"
    assert out["approved_by"] == str(sue)
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "refund.issue")) is None


def test_no_receipt_unpriced_product_is_refused(client, db, clock):
    from factories import make_product

    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = make_product(db, clock, store, sku="NOPRICE")
    err(refund(client, None, [(p, 1, "sellable")], reason="x"), 409, "no_price")
    nothing_returned(db, till, numbers=1)


def test_refund_over_limit_needs_manager(client, db, clock):
    store, till, _ = setup(db, clock, client, refund_limit_minor=300)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    # a supervisor holds refunds.issue but not refunds.large: ask for someone who does (M3)
    e = err(refund(client, sale, [(0, 2, "sellable")]), 403, "approval_required")
    assert e["details"] == {"permission": "refunds.large"}
    err(refund(client, sale, [(0, 2, "sellable")], approval=None), 403, "approval_required")
    nothing_returned(db, till)
    # under the limit the supervisor is enough
    assert refund(client, sale, [(0, 1, "sellable")]).status_code == 201
    r = refund(client, sale, [(0, 1, "sellable")], approval=MAX)
    assert r.status_code == 201
    big = product(db, clock, store, "BIG", "4.00")
    sale2 = sell(client, big, 1, [cash(400)])
    r = refund(client, sale2, [(0, 1, "sellable")], approval=MAX)
    assert r.status_code == 201, r.text
    max_id = db.scalar(text("select id from users where username = 'max'"))
    assert r.json()["approved_by"] == str(max_id)


def test_refund_limit_race_answers_approval_required(client, db, clock):
    """The unlocked preview said "under the limit", the locked plan says otherwise."""
    store, till, _ = setup(db, clock, client, refund_limit_minor=300)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    big = product(db, clock, store, "BIG", "4.00")
    sale = sell(client, big, 1, [cash(400)])
    with patch.object(return_service, "_preview_refund", return_value=0):
        r = refund(client, sale, [(0, 1, "sellable")])
    # 403 like every other approval request, so the till's approval dialog reacts (M2)
    e = err(r, 403, "approval_required")
    assert e["details"] == {"permission": "refunds.large"}
    nothing_returned(db, till)
    del p


def test_waste_disposition_writes_return_and_damage(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    r = refund(client, sale, [(0, 2, "waste")])
    assert r.status_code == 201, r.text
    moves = db.scalars(
        select(StockMovement)
        .where(StockMovement.reference_type == "return")
        .order_by(StockMovement.id)
    ).all()
    assert [(m.movement_type, m.quantity_delta, m.reason) for m in moves] == [
        ("customer_return", 2, None),
        ("damaged", -2, "customer return: waste"),
    ]
    assert {str(m.reference_id) for m in moves} == {r.json()["id"]}
    assert balance(db, p) == -2  # sold 2, back 2, written off 2


def test_wasted_return_leaves_the_batches_alone(client, db, clock):
    """Batch of 10, sell 2, return both as waste: 8 are left, of the batch and in stock."""
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    a = product(db, clock, store, "A", "1.00")
    record_movement(
        system_ctx(db, clock, store.id),
        product_id=a.id,
        movement_type=MovementType.RECEIVED,
        quantity_delta=10,
        reason=None,
        new_batch=NewBatch(None, date(2027, 1, 10)),
    )
    sale = sell(client, a, 2, [cash(200)])
    assert refund(client, sale, [(0, 2, "waste")]).status_code == 201
    assert db.scalar(select(StockBalance.quantity).where(StockBalance.product_id == a.id)) == 8
    assert db.scalars(select(StockBatch.quantity_remaining)).all() == [8]
    changes = select(StockBatchEntry.quantity_delta).order_by(StockBatchEntry.id)
    assert db.scalars(changes).all() == [10, -2]
    assert verify_ledger(db.connection(), store.id) == []


def test_two_wasted_lines_of_one_product_leave_the_batches_alone(client, db, clock):
    """Two sale lines of one product in one return: each write-off takes its own units."""
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    a = product(db, clock, store, "A", "1.00")
    record_movement(
        system_ctx(db, clock, store.id),
        product_id=a.id,
        movement_type=MovementType.RECEIVED,
        quantity_delta=10,
        reason=None,
        new_batch=NewBatch(None, date(2027, 1, 10)),
    )
    add(client, a, 2)
    b = client.get("/api/baskets/current").json()
    first = b["lines"][0]["id"]
    override = {"unit_price_minor": 90, "reason": "dented", "approval": SUE}
    r = client.post(f"/api/baskets/current/lines/{first}/override", json=override)
    assert r.status_code == 200, r.text
    sale = complete(client, add(client, a, 3), [cash(480)]).json()
    assert sorted(ln["quantity"] for ln in sale["lines"]) == [2, 3]
    r = refund(client, sale, [(0, 2, "waste"), (1, 3, "waste")])
    assert r.status_code == 201, r.text
    assert db.scalar(select(StockBalance.quantity).where(StockBalance.product_id == a.id)) == 5
    assert db.scalars(select(StockBatch.quantity_remaining)).all() == [5]
    changes = select(StockBatchEntry.quantity_delta).order_by(StockBatchEntry.id)
    assert db.scalars(changes).all()[0] == 10
    assert sum(db.scalars(changes).all()[1:]) == -5  # only the sale drew from the batch
    moves = select(StockMovement.movement_type, StockMovement.quantity_delta)
    moves = moves.where(StockMovement.reference_type == "return").order_by(StockMovement.id)
    signs = [(kind, delta > 0) for kind, delta in db.execute(moves)]
    assert signs == [("customer_return", True), ("damaged", False)] * 2
    assert verify_ledger(db.connection(), store.id) == []


def test_sellable_disposition_returns_to_stock(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    assert refund(client, sale, [(0, 1, "sellable")]).status_code == 201
    moves = db.scalars(select(StockMovement).where(StockMovement.reference_type == "return")).all()
    assert [(m.movement_type, m.quantity_delta) for m in moves] == [("customer_return", 1)]
    assert balance(db, p) == -1


def test_cash_refund_reduces_expected_cash(client, db, clock):
    store, till, _ = setup(db, clock, client, cash_rounding_minor=5)
    staff(db, clock, store)
    p = product(db, clock, store, "ODD", "1.02")
    sale = sell(client, p, 1, [cash(100)])
    assert sale["cash_rounding_minor"] == -2
    shift = db.scalar(select(Shift))
    before = expected_cash(db, shift.id)
    r = refund(client, sale, [(0, 1, "sellable")])
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["refund_minor"], out["cash_rounding_minor"], out["is_cash"]) == (102, -2, True)
    entry = db.scalar(select(DrawerEntry).where(DrawerEntry.kind == "refund"))
    assert entry.amount_minor == -100 and entry.reference_type == "return"
    assert str(entry.reference_id) == out["id"]
    db.expire_all()
    assert expected_cash(db, shift.id) == before - 100


def test_refund_method_must_be_cash_or_original_tender(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    cash_sale = sell(client, p, 2, [cash(500)])
    card_sale = sell(client, p, 2, [card(500, "AUTH-7")])
    # a card sale refunds to cash or to card, with a reference
    r = refund(client, card_sale, [(0, 1, "sellable")], method="card", reference="RF-1")
    assert r.status_code == 201, r.text
    assert (r.json()["method"], r.json()["is_cash"], r.json()["reference"]) == (
        "card",
        False,
        "RF-1",
    )
    assert r.json()["cash_rounding_minor"] == 0
    assert db.scalar(select(DrawerEntry.id).where(DrawerEntry.kind == "refund")) is None
    assert refund(client, card_sale, [(0, 1, "sellable")]).status_code == 201  # cash
    # a cash sale cannot go back to card; an unknown method is refused too
    err(
        refund(client, cash_sale, [(0, 1, "sellable")], method="card", reference="X1"),
        422,
        "method_not_allowed",
    )
    err(refund(client, cash_sale, [(0, 1, "sellable")], method="crypto"), 422, "method_not_allowed")


def test_card_refund_reference_rules_write_nothing(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [card(500, "AUTH-7")])
    nothing = {"method": "card", "approval": SUE}
    err(
        refund(
            client,
            sale,
            [(0, 1, "sellable")],
            reference="4111 1111 1111 1111",
            **{k: v for k, v in nothing.items() if k != "approval"},
        ),
        422,
        "card_number",
    )
    err(refund(client, sale, [(0, 1, "sellable")], method="card"), 422, "reference_required")
    err(
        refund(client, sale, [(0, 1, "sellable")], method="card", reference="  "),
        422,
        "reference_required",
    )
    nothing_returned(db, till)


def test_return_receipt_code_shares_till_sequence(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    r = refund(client, sale, [(0, 1, "sellable")])
    assert r.status_code == 201
    assert (r.json()["receipt_code"], r.json()["receipt_number"]) == ("T1-R000002", 2)
    nxt = sell(client, p, 1, [cash(250)])
    assert nxt["receipt_code"] == "T1-000003"
    assert refund(client, nxt, [(0, 1, "sellable")]).json()["receipt_code"] == "T1-R000004"
    assert next_number(db, till) == 5


def test_replay_returns_stored_return_once(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    key = uuid4()
    first = refund(client, sale, [(0, 1, "sellable")], key=key)
    second = refund(client, sale, [(0, 1, "sellable")], key=key, approval=None)
    assert (first.status_code, second.status_code) == (201, 200)
    assert_replay(second.json(), first.json())
    db.expire_all()
    assert len(db.scalars(select(Return)).all()) == 1
    assert len(db.scalars(select(DrawerEntry).where(DrawerEntry.kind == "refund")).all()) == 1
    assert next_number(db, till) == 3
    assert balance(db, p) == -1


@pytest.mark.parametrize("missed", [1, 2])
def test_retry_that_lost_the_race_gets_the_stored_return(client, db, clock, missed):
    """The first request commits just after the retry looked for its key: before the preview
    (1), or, sent from another till, while the retry waits for the sale's lock (2). Nothing
    is left to return by then, but the answer is the stored return, not over_return."""
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 1, [cash(250)])
    key = uuid4()
    first = refund(client, sale, [(0, 1, "sellable")], key=key)
    assert first.status_code == 201, first.text
    real, looks = return_service._by_key, []

    def late(ctx, k):
        looks.append(k)
        return None if len(looks) <= missed else real(ctx, k)

    preview = return_service._preview_refund if missed == 1 else lambda *args: 250
    with (
        patch.object(return_service, "_by_key", late),
        patch.object(return_service, "_preview_refund", preview),
    ):
        again = refund(client, sale, [(0, 1, "sellable")], key=key)
    assert again.status_code == 200
    assert_replay(again.json(), first.json())
    # another key is still refused
    err(refund(client, sale, [(0, 1, "sellable")]), 409, "over_return")
    assert len(db.scalars(select(Return)).all()) == 1
    assert next_number(db, till) == 3


def test_same_key_with_another_refund_is_a_conflict(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 3, [cash(750)])
    key = uuid4()
    first = refund(client, sale, [(0, 1, "sellable")], key=key, reason="too many")
    assert first.status_code == 201, first.text
    for lines, extra in (
        ([(0, 2, "sellable")], {"reason": "too many"}),
        ([(0, 1, "waste")], {"reason": "too many"}),
        ([(0, 1, "sellable")], {"reason": "broken"}),
        ([(0, 1, "sellable")], {"reason": "too many", "method": "card"}),
    ):
        err(refund(client, sale, lines, key=key, **extra), 409, "idempotency_conflict")
    err(refund(client, None, [(p, 1, "sellable")], key=key, reason="too many"), 409, KEY_USED)
    # the same refund, with whatever approval the till has now, or none
    for approval in (SUE, MAX, SUE | {"pin": "0000"}, None):
        again = refund(
            client, sale, [(0, 1, "sellable")], key=key, reason=" too many ", approval=approval
        )
        assert again.status_code == 200
        assert_replay(again.json(), first.json())
    db.expire_all()
    assert len(db.scalars(select(Return)).all()) == 1 and next_number(db, till) == 3


def test_a_refund_refused_first_and_approved_then_is_replayed_without_approval(client, db, clock):
    """What the till does: it asks without an approval, then with a wrong PIN, then with the
    right one, whose answer is lost; Retry starts again without one."""
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 1, [cash(250)])
    key, lines = uuid4(), [(0, 1, "sellable")]
    err(refund(client, sale, lines, key=key, approval=None), 403, "approval_required")
    wrong = refund(client, sale, lines, key=key, approval=SUE | {"pin": "9999"})
    assert wrong.status_code == 403
    first = refund(client, sale, lines, key=key)
    assert first.status_code == 201, first.text
    again = refund(client, sale, lines, key=key, approval=None)
    assert again.status_code == 200
    assert_replay(again.json(), first.json())


def test_a_refund_from_before_the_hash_replays_whatever_is_sent(client, db, clock):
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    key = uuid4()
    with patch.object(return_service, "_request_hash", lambda body: None):
        first = refund(client, sale, [(0, 1, "sellable")], key=key).json()
    again = refund(client, sale, [(0, 2, "sellable")], key=key)
    assert again.status_code == 200
    assert_replay(again.json(), first)


def test_key_from_another_store_is_a_conflict(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    key = uuid4()
    assert refund(client, sale, [(0, 1, "sellable")], key=key).status_code == 201
    other = make_store(db, clock, code="OTHER")
    body_ = ReturnBody(
        idempotency_key=key,
        lines=[{"product_id": uuid4(), "quantity": 1, "disposition": "sellable"}],
        method="cash",
        reason="x",
    )
    from supermarket.core.errors import Conflict

    with pytest.raises(Conflict) as exc:
        return_service.create_return(system_ctx(db, clock, other.id), body_)
    assert exc.value.code == "idempotency_conflict"


def _foreign_sale(db, clock):
    other = make_store(db, clock, code="OTHER")
    user = make_user(db, clock, other, username="stranger")
    now = datetime(2026, 12, 18, 9, tzinfo=UTC)
    sale = Sale(
        store_id=other.id,
        idempotency_key=uuid4(),
        receipt_code="X-000001",
        business_day=now.date(),
        occurred_at=now,
        recorded_at=now,
        cashier_id=user.id,
        amount_minor=0,
        tax_minor=0,
        total_minor=0,
        discount_minor=0,
        cash_rounding_minor=0,
        cash_tendered_minor=0,
        change_minor=0,
    )
    db.add(sale)
    db.flush()
    return sale


def test_sale_from_another_store_is_not_found(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    foreign = _foreign_sale(db, clock)
    r = client.post(
        "/api/returns",
        json={
            "idempotency_key": str(uuid4()),
            "sale_id": str(foreign.id),
            "lines": [{"sale_line_id": str(uuid4()), "quantity": 1, "disposition": "sellable"}],
            "method": "cash",
            "approval": SUE,
        },
    )
    err(r, 404, "not_found")
    err(client.get(f"/api/sales/{foreign.id}/returnable"), 404, "not_found")
    nothing_returned(db, till, numbers=1)


def test_returnable_lists_remaining_quantities(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 3, [cash(1000)])
    refund(client, sale, [(0, 2, "sellable")])
    r = client.get(f"/api/sales/{sale['id']}/returnable")
    assert r.status_code == 200, r.text
    assert r.json()["refund_limits"] == {"non_credit_max_minor": None, "methods": []}
    (row,) = r.json()["lines"]
    assert (row["returned_quantity"], row["remaining_quantity"]) == (2, 1)
    assert row["line"]["id"] == sale["lines"][0]["id"]


def test_return_receipt_document(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [card(500, "AUTH-7")])
    made = refund(client, sale, [(0, 1, "sellable")], method="card", reference="RF-1").json()
    r = client.get(f"/api/returns/{made['id']}/receipt")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "return" and d["is_copy"] is False
    assert d["receipt_code"] == d["barcode"] == "T1-R000002"
    assert (d["amount_minor"], d["tax_minor"], d["total_minor"]) == (250, 33, 250)
    (line,) = d["lines"]
    assert (line["sku"], line["quantity"], line["amount_minor"]) == ("MILK", 1, 250)
    (pay,) = d["payments"]
    assert (pay["method"], pay["label"], pay["amount_minor"], pay["reference"]) == (
        "card",
        "Card",
        250,
        "RF-1",
    )
    assert d["bands"] == [{"rate_bp": 1500, "amount_minor": 250, "tax_minor": 33}]
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "receipt.reprint")) is None
    # ruling F-2: the second print is a copy, approved like a no-sale (sue is a supervisor)
    c = client.post(f"/api/returns/{made['id']}/receipt", json={"approval": SUE})
    assert c.json()["is_copy"] is True
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "receipt.reprint"))
    assert entry.entity_type == "return" and str(entry.entity_id) == made["id"]
    # the module answers directly too
    assert active_module().return_receipt(db, made["id"], copy=False).kind == "return"
    err(client.get(f"/api/returns/{uuid4()}/receipt"), 404, "not_found")


def test_cash_return_receipt_shows_rounded_payout(client, db, clock):
    store, till, _ = setup(db, clock, client, cash_rounding_minor=5)
    staff(db, clock, store)
    p = product(db, clock, store, "ODD", "1.02")
    sale = sell(client, p, 1, [cash(100)])
    made = refund(client, sale, [(0, 1, "sellable")]).json()
    d = client.get(f"/api/returns/{made['id']}/receipt").json()
    assert (d["total_minor"], d["cash_rounding_minor"]) == (102, -2)
    assert d["payments"][0]["amount_minor"] == 100


def test_return_needs_own_open_shift(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [card(500, "AUTH-7")])
    closed = client.post("/api/shifts/current/close", json={"counts": {"5000": 20}})
    assert closed.status_code == 200, closed.text
    err(refund(client, sale, [(0, 1, "sellable")], method="card", reference="R1"), 409, "no_shift")
    nothing_returned(db, till)


def test_rules_refund_share_is_used_for_tax(client, db, clock):
    assert (
        rules.refund_share(
            line_amount_minor=130,
            line_quantity=3,
            returned_before=0,
            refunded_before_minor=0,
            returning=1,
        )
        == 43
    )


@pytest.mark.parametrize("table", ["returns", "return_lines"])
@pytest.mark.parametrize("verb", ["update {t} set id = id", "delete from {t}", "truncate {t}"])
def test_return_tables_insert_only_for_sm_app(db, table, verb):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(verb.format(t=table)))


def test_store_counters_exist_for_task_11(db):
    assert db.scalar(text("select count(*) from store_counters")) == 0
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text("delete from store_counters"))


def test_receipt_return_reason_is_optional_trimmed_and_capped(client, db, clock):
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 3, [cash(1000)])
    err(refund(client, sale, [(0, 1, "sellable")], reason="x" * 201), 422, "reason_invalid")
    nothing_returned(db, till)
    assert refund(client, sale, [(0, 1, "sellable")]).json()["reason"] is None
    r = refund(client, sale, [(0, 1, "sellable")], reason="  torn pack  ")
    assert r.json()["reason"] == "torn pack"


def test_tax_exclusive_store_three_returns_sum_to_sale_total_and_receipt_adds_up(client, db, clock):
    store, till, _ = setup(db, clock, client, store_overrides={"prices_include_tax": False})
    staff(db, clock, store)
    # 3 g at 3333.33 per kg: amount 1000, tax 150 on top, total 1150
    p = product(db, clock, store, "CHEESE", "3333.33", unit_type="weight")
    sale = sell(client, p, 3, [cash(1150)])
    assert (sale["amount_minor"], sale["tax_minor"], sale["total_minor"]) == (1000, 150, 1150)
    outs = [refund(client, sale, [(0, 1, "sellable")]) for _ in range(3)]
    assert [o.status_code for o in outs] == [201, 201, 201]
    refunds = [o.json()["refund_minor"] for o in outs]
    taxes = [o.json()["tax_minor"] for o in outs]
    assert refunds == [383, 384, 383] and sum(refunds) == sale["total_minor"] == 1150
    assert taxes == [50, 50, 50] and sum(taxes) == sale["tax_minor"] == 150
    err(refund(client, sale, [(0, 1, "sellable")]), 409, "over_return")
    for made in outs:
        d = client.get(f"/api/returns/{made.json()['id']}/receipt").json()
        refund_, tax = made.json()["refund_minor"], made.json()["tax_minor"]
        assert d["amount_minor"] == refund_ - tax
        assert d["amount_minor"] + d["tax_minor"] == d["total_minor"] == refund_
        assert d["lines"][0]["amount_minor"] == refund_ - tax
        (band,) = d["bands"]
        assert (band["amount_minor"], band["tax_minor"]) == (refund_ - tax, tax)


def test_non_cash_refund_capped_at_what_the_sale_took_by_that_method(client, db, clock):
    """M4 (ruling F-4): card refunds never exceed the card take, less earlier card refunds."""
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 4, [card(400, "AUTH-7"), cash(600)])  # 1000 total, 400 by card
    e = err(
        refund(client, sale, [(0, 2, "sellable")], method="card", reference="R1"),
        409,
        "refund_over_tender",
    )
    assert e["details"] == {"method": "card", "available_minor": 400}
    nothing_returned(db, till)
    ok = refund(client, sale, [(0, 1, "sellable")], method="card", reference="R2")
    assert ok.status_code == 201, ok.text  # 250 of the 400
    e = err(
        refund(client, sale, [(0, 1, "sellable")], method="card", reference="R3"),
        409,
        "refund_over_tender",
    )
    assert e["details"]["available_minor"] == 150
    # cash is always allowed
    assert refund(client, sale, [(0, 3, "sellable")]).status_code == 201


def test_refund_share_uses_the_store_rounding_mode(client, db, clock):
    """M7: half_even stores round a refund share's half to even, like the rest of checkout."""
    assert (
        rules.refund_share(
            line_amount_minor=5,
            line_quantity=2,
            returned_before=0,
            refunded_before_minor=0,
            returning=1,
            mode=rules.Rounding.HALF_EVEN,
        )
        == 2
    )
    store, till, _ = setup(db, clock, client, tax_rounding="half_even")
    staff(db, clock, store)
    # 2 g at 25.00 per kg: amount 5; one gram back is 2.5, so 2 half-even (3 half-up)
    p = product(db, clock, store, "SPICE", "25.00", unit_type="weight")
    sale = sell(client, p, 2, [cash(5)])
    assert sale["amount_minor"] == 5
    first = refund(client, sale, [(0, 1, "sellable")])
    assert first.status_code == 201, first.text
    assert first.json()["lines"][0]["refund_minor"] == 2
    second = refund(client, sale, [(0, 1, "sellable")])
    assert second.json()["lines"][0]["refund_minor"] == 3  # the shares still sum to the line


def test_return_receipt_uses_the_name_and_sku_sold(client, db, clock):
    """M9: a receipt return prints the line as sold, not the product as it is now."""
    store, till, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "MILK", "2.50")
    sale = sell(client, p, 2, [cash(500)])
    p.sku = "MILK-NEW"
    p.name = {"en": "Renamed milk"}
    db.flush()
    made = refund(client, sale, [(0, 1, "sellable")]).json()
    d = client.get(f"/api/returns/{made['id']}/receipt").json()
    (line,) = d["lines"]
    assert line["sku"] == "MILK" and line["name"] == sale["lines"][0]["name"]
