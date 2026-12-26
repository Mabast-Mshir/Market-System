"""A simulated shop: documents corrected at any moment, also long after they were counted."""

import random
import time as timer
from uuid import UUID, uuid4

import pytest
from count_helpers import (
    FEB,
    JAN,
    MAR,
    MICRO,
    count_world,  # noqa: F401 - a fixture
    moment,
    move,
    stock,
)
from test_delivery_corrections import based_on, held
from test_goods_in_concurrency import (
    lines_seen,
)
from test_suppliers import put_product
from test_supply_import import full_ctx

from supermarket.purchasing import corrections, receipts, supplier_returns
from supermarket.stock import counts, service
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stock.models import StockBatch
from supermarket.stock.rules import MovementType


# In shop 1592 it matters what had left a batch before its date was changed.
# `late`: the entries arrive after more has happened, and in any order.
@pytest.mark.parametrize(
    ("seed", "late"), [(n, False) for n in (*range(150), 1592)] + [(n, True) for n in range(90)]
)
def test_the_stock_is_what_is_there_whenever_a_document_is_corrected(world, db, clock, seed, late):
    """Up to three counts, and documents corrected at any moment, also long after them. After
    each step the stock is what is there, but for what is still wrong on documents that no
    posted count has seen. A second product lives through the same with every delivery typed
    right, its date too, and without returns that were on paper only: in the end, unless something
    was corrected by hand, both have the same goods left of each date, and, if nothing was voided,
    which is history of its own, the same average cost."""
    manager, _, store, acme, milk, _, eggs = world
    put_product(manager, acme, eggs, pack_size=12, pack_cost_minor=600)
    rng, ctx = random.Random(seed), full_ctx(db, clock, store.id)
    plain = seed % 3 > 0
    batches_too = seed % 3 == 2
    there = {"shelf": 40, "stockroom": 60}
    # [over, step, how to mend it, whether its date is wrong] of the documents that are wrong
    wrong, step, seen, by_hand = [], 0, 0, 0
    # Whether goods went while a document was wrong: they took what the batches held then, which
    # may be other goods than had it been right, and nobody can tell afterwards.
    astray = False
    on_paper: list[list] = []  # those returns, also once voided
    batches: list[tuple[UUID | None, UUID | None]] = []  # of each delivery, for both products
    for product in (milk, eggs):
        move(db, clock, store, product, 100, unit_cost_micro=40 * MICRO)

    def receive(product, quantity, cost, expiry):
        receipt = receipts.start_receipt(ctx, uuid4(), UUID(acme["id"]), None)
        data = receipts.GoodsReceiptLineIn(
            product_id=product.id,
            version=0,
            quantity=quantity,
            damaged_quantity=1,
            pack_size=1,
            pack_cost_minor=cost,
            expiry_date=expiry,
        )
        _, line = receipts.put_line(ctx, receipt.id, uuid4(), data)
        receipts.post_receipt(ctx, receipt.id, lines_seen(ctx.session, receipt.id))
        return receipt.id, line.id, line.batch_id

    def deliver():
        came, over = rng.randint(1, 30), rng.choice([0, 90, 90, -1])
        cost, expiry = rng.randint(10, 90), rng.choice([None, JAN, FEB])
        there["stockroom"] += came
        typed = expiry
        if batches_too and expiry is not None and rng.random() < 0.5:
            typed = rng.choice([d for d in (JAN, FEB, MAR) if d != expiry])
        *_, twin = receive(eggs, came, cost, expiry)
        receipt_id, line_id, batch = receive(milk, came + over, cost, typed)
        batches.append((batch, twin))

        def fix():
            """Its quantity, in one step or two, and its date: both at once, or in any order."""
            first = document[0] == over
            data = {"reason": "Mistyped", "idempotency_key": uuid4()}
            parts = [n for n, off in (("quantity", document[0]), ("date", document[3])) if off]
            chosen = rng.choice([[part] for part in parts] + [parts])
            if "quantity" in chosen:
                left = came + (over // 3 if first and over > 0 and rng.random() < 0.5 else 0)
                data["quantity"], document[0] = left, left - came
            if "date" in chosen:
                data["expiry_date"], document[3] = expiry, False
            data["base_sequence"] = based_on(ctx.session, line_id)
            corrections.correct_line(
                ctx, receipt_id, line_id, corrections.ReceiptCorrectionIn(**data)
            )

        document = [over, step, fix, typed != expiry]
        if over or typed != expiry:
            wrong.append(document)

    def give_back(products):
        """3 pieces, from a batch that is named if it can be; the twin's is the same delivery."""
        named = [
            pair
            for pair in batches
            if all(b and db.get(StockBatch, b).quantity_remaining >= 3 for b in pair)
        ]
        chosen = rng.choice([None, *named]) or (None, None)
        lines = [
            {
                "product_id": product.id,
                "quantity": 3,
                "reason": "damaged",
                "batch_id": chosen[0 if product is milk else 1],
            }
            for product in products
        ]
        data = {
            "supplier_id": acme["id"],
            "lines": lines,
            "allow_negative": True,
            "idempotency_key": uuid4(),
        }
        made = supplier_returns.SupplierReturnIn.model_validate(data)
        return supplier_returns.create_supplier_return(ctx, made)[0].id, chosen[0]

    def goods_go():
        nonlocal astray
        astray = astray or bool(wrong)

    def happen():
        nonlocal step, by_hand
        step += 1
        kinds = ["sale", "delivery", "fix", "fix"]
        kind = rng.choice(kinds if plain else [*kinds, "return", "by hand"])
        if batches_too and kind in ("sale", "delivery") and rng.random() < 0.4:
            kind = rng.choice(["return", "really sent back"])
        if kind == "sale":
            goods_go()
            n = rng.randint(1, 25)
            there["shelf"] -= n
            for product in (milk, eggs):
                move(db, clock, store, product, -n)
        elif kind == "delivery":
            deliver()
        elif kind == "return":
            return_id, _ = give_back([milk])

            def void():
                supplier_returns.void_supplier_return(ctx, return_id, "Never left")
                paper[0] = 0

            paper = [-3, step, void, False]
            on_paper.append(paper)
            wrong.append(on_paper[-1])
        elif kind == "really sent back":
            there["stockroom"] -= 3
            if give_back([milk, eggs])[1] is None:
                goods_go()
        elif kind == "by hand":
            by_hand += 4
            service.adjust_stock(
                ctx,
                product_id=milk.id,
                movement_type=MovementType.COUNT_CORRECTION,
                quantity_delta=4,
                reason="By hand",
                idempotency_key=uuid4(),
            )
        elif wrong:
            mend(rng.choice(wrong))

    def held_by_date(product):
        total: dict[str, int] = {}
        for expiry, quantity in held(db, product):
            total[expiry] = total.get(expiry, 0) + quantity
        return {expiry: quantity for expiry, quantity in total.items() if quantity}

    def mend(document):
        document[2]()
        if document[0] == 0 and not document[3]:
            wrong.remove(document)

    def check():
        still = sum(over for over, at, *_ in wrong if at > seen)
        assert stock(db, store, milk)[0] == sum(there.values()) + still + by_hand
        assert stock(db, store, eggs)[0] == sum(there.values())
        assert verify_ledger(db.connection(), store.id) == []

    waiting: list[tuple[dict, float]] = []
    for _ in range(rng.randint(1, 3)):
        for _ in range(rng.randint(0, 4)):
            happen()
            check()
        count = counts.create_count(ctx, uuid4(), "scanned")
        areas = rng.choice([["shelf", "stockroom"], ["stockroom", "shelf"]])
        there["stockroom"] += min(there["shelf"], 0)  # the shelf was filled in time
        there["shelf"] = max(there["shelf"], 0)
        if min(there.values()) < 0:
            counts.cancel(ctx, count.id)
            break
        for area in areas:
            step += 1
            for product in (milk, eggs):
                counted = {"product_id": product.id, "area": area, "quantity": there[area]}
                if late and product is milk:
                    waiting.append((counted, moment(0.004)))
                else:
                    counts.add_entry(ctx, count.id, uuid4(), **counted)
            if area == "stockroom":
                now_seen = step
            if area != areas[-1] and rng.random() < 0.7:
                deliver_or_mend = rng.choice([deliver, lambda: wrong and mend(rng.choice(wrong))])
                step += 1
                deliver_or_mend()
        for _ in range(rng.randint(0, 3) if late else 0):
            happen()
        rng.shuffle(waiting)
        while waiting:
            counted, at = waiting.pop()
            age = timer.time() - at
            counts.add_entry(ctx, count.id, uuid4(), age_seconds=age, **counted)
        version = counts.to_review(ctx, count.id).version
        for _ in range(rng.randint(0, 2)):
            happen()
        counts.post_count(ctx, count.id, version)
        seen, by_hand = now_seen, 0
        check()
    for _ in range(rng.randint(0, 4)):
        happen()
        check()
    while wrong:
        mend(wrong[0])
        check()
    if plain:
        assert stock(db, store, milk)[0] == stock(db, store, eggs)[0]
        if not on_paper:
            assert stock(db, store, milk)[1] == stock(db, store, eggs)[1]
        if not astray:
            assert held_by_date(milk) == held_by_date(eggs)
