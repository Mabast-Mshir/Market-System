"""A simulated shop: documents mended while a count goes on, on the real documents."""

import random
import time as timer
from uuid import UUID, uuid4

import pytest
from count_helpers import (
    count_world,  # noqa: F401 - a fixture
    moment,
    move,
    stock,
)
from test_delivery_corrections import based_on
from test_goods_in_concurrency import (
    lines_seen,
)
from test_supply_import import full_ctx

from supermarket.purchasing import corrections, receipts, supplier_returns
from supermarket.stock import counts, service
from supermarket.stock.rules import MovementType


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("seed", range(100))
def test_the_stock_is_right_whenever_the_records_are_mended(world, db, clock, seed, late):
    """The simulated shops of test_count_rules, on the real documents: the database works the
    mends out as the rules do. `late`: the entries arrive after more has happened, and in any
    order."""
    manager, _, store, acme, milk, *_ = world
    rng, ctx = random.Random(seed), full_ctx(db, clock, store.id)
    there = {"shelf": rng.randint(200, 300), "stockroom": rng.randint(200, 300)}
    move(db, clock, store, milk, sum(there.values()) + rng.randint(-5, 5))
    wrong = []  # (by how much it is over, whether the stockroom was still to be counted, the mend)
    stockroom_counted = False

    def deliver():
        came, over = rng.randint(1, 9), rng.choice([0, 20, -1])
        receipt = receipts.start_receipt(ctx, uuid4(), UUID(acme["id"]), None)
        sent = {"product_id": milk.id, "version": 0, "damaged_quantity": 1}
        data = receipts.GoodsReceiptLineIn(quantity=came + over, **sent)
        _, line = receipts.put_line(ctx, receipt.id, uuid4(), data)
        receipts.post_receipt(ctx, receipt.id, lines_seen(ctx.session, receipt.id))
        there["stockroom"] += came

        def fix():
            data = {"quantity": came, "reason": "Mistyped", "idempotency_key": uuid4()}
            data["base_sequence"] = based_on(ctx.session, line.id)
            corrections.correct_line(
                ctx, receipt.id, line.id, corrections.ReceiptCorrectionIn(**data)
            )

        if over:
            wrong.append((over, not stockroom_counted, fix))

    def send():
        n, never_left = rng.randint(1, 9), rng.random() < 0.5
        line = {"product_id": milk.id, "quantity": n, "reason": "damaged"}
        data = {"supplier_id": acme["id"], "lines": [line], "idempotency_key": uuid4()}
        made, _ = supplier_returns.create_supplier_return(
            ctx, supplier_returns.SupplierReturnIn.model_validate(data)
        )
        if never_left:
            void = supplier_returns.void_supplier_return
            wrong.append((-n, not stockroom_counted, lambda: void(ctx, made.id, "Never left")))
        else:
            there["stockroom"] -= n

    def happen():
        kinds = ["sale", "delivery", "return", "fix", "fix", "by hand"]
        kind = rng.choice([*kinds, "till return"] if late else kinds)
        if kind == "sale":
            there["shelf"] -= 1
            move(db, clock, store, milk, -1, rng.choice([MovementType.SOLD, MovementType.DAMAGED]))
        elif kind == "till return":
            there["shelf"] += 1
            move(db, clock, store, milk, 1, MovementType.CUSTOMER_RETURN)
        elif kind == "delivery":
            deliver()
        elif kind == "return":
            send()
        elif kind == "by hand":
            service.adjust_stock(
                ctx,
                product_id=milk.id,
                movement_type=MovementType.COUNT_CORRECTION,
                quantity_delta=rng.choice([-3, 4]),
                reason="By hand",
                idempotency_key=uuid4(),
            )
        elif wrong:
            wrong.pop(rng.randrange(len(wrong)))[2]()

    waiting = []

    def arrive():
        area, quantity, at = waiting.pop(rng.randrange(len(waiting)))
        age = timer.time() - at if at else 0
        counts.add_entry(
            ctx,
            count.id,
            uuid4(),
            product_id=milk.id,
            area=area,
            quantity=quantity,
            age_seconds=age,
        )

    count = counts.create_count(ctx, uuid4(), "scanned")
    for area in rng.choice([["shelf", "stockroom"], ["stockroom", "shelf"]]):
        for _ in range(rng.randint(0, 4)):
            happen()
        part = rng.randint(0, there[area]) if late and rng.random() < 0.5 else 0
        for quantity in (part, there[area] - part) if part else (there[area],):
            waiting.append((area, quantity, moment(0.004) if late else None))
            if not late:
                arrive()
        stockroom_counted = stockroom_counted or area == "stockroom"
        while waiting and rng.random() < 0.3:
            arrive()
    for _ in range(rng.randint(0, 3)):
        happen()
    while waiting:
        arrive()
    version = counts.to_review(ctx, count.id).version
    for _ in range(rng.randint(0, 3)):
        happen()
    ((line,), _), before = counts.review_lines(ctx, count.id, cursor=None), stock(db, store, milk)
    counts.post_count(ctx, count.id, version)
    # what came after the stockroom was counted is wrong until it is mended
    still = sum(over for over, counted, _ in wrong if not counted)
    assert stock(db, store, milk)[0] == sum(there.values()) + still
    assert stock(db, store, milk)[0] == before[0] + line.difference
    for _, counted, fix in wrong:
        if not counted:
            fix()
    assert stock(db, store, milk)[0] == sum(there.values())
