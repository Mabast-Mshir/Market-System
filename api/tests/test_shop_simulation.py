"""A simulated shop: everything that can happen to one product, in any order, over the real routes.

Beside it runs a model of the shop: what is really on the shelf and in the stockroom, and a
history of what was recorded. After every step the stock, its average cost, the batches, the
quantity on order and the ledger must agree with the model. In every third shop nothing is typed
wrong or counted, and the batches are compared one by one.

The shops below are always the same ones. SIMULATED_SHOPS=300 runs the first 300 instead (about
five seconds each)."""

import json
import os
import random
import time as timer
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from count_helpers import MICRO, moment
from sqlalchemy import select
from test_delivery_corrections import FEB, JAN, MAR, sound
from test_goods_in import balance, post, put, started
from test_purchase_orders import act, create, fetch, line, ok, send
from test_returns import SUE, staff
from test_sales import cash, complete, product, setup
from test_suppliers import error, new_supplier, put_product

from supermarket.pricing.markdown_models import Markdown, MarkdownLabel
from supermarket.purchasing import orders
from supermarket.stock import counts
from supermarket.stock.models import StockBatch, StockMovement

# Not the first ten: these are chosen, as they notice what was broken on purpose. 7 an average cost
# below zero stock; 15, 18 and 21 a named batch that is not drawn from; the others a record mended
# during a count that is forgotten. 89 is sold by weight, and 13, 17 and 21 have no supplier cost.
SHOPS = [7, 10, 13, 15, 16, 17, 18, 21, 43, 89]
if "SIMULATED_SHOPS" in os.environ:
    SHOPS = range(int(os.environ["SIMULATED_SHOPS"]))
STEPS = 45
DATES = [JAN, FEB, MAR]


@dataclass
class Event:
    """What was recorded: a delivery's line with its cost, or any other movement. `found` is the
    cost that a movement gives a product without one."""

    quantity: int
    cost: int | None = None
    delivery: bool = False
    found: int | None = None


@dataclass(eq=False)
class Wrong:
    """A record that is not what happened, until it is mended or counted. `over`: how much more
    there is in the records than in the shop. `counted`: the event of the first count that saw
    it, and has the stock right already."""

    kind: str
    over: int
    step: int
    counted: Event | None = None
    id: str = ""


@dataclass(eq=False)
class Line(Wrong):
    """A delivery's line: `typed` is what the records say, `right` what is true."""

    line_id: str = ""
    came: int = 0
    typed: dict[str, Any] = field(default_factory=dict)
    right: dict[str, Any] = field(default_factory=dict)
    event: Event = field(default_factory=lambda: Event(0))
    order: Order | None = None
    corrections: int = 0


@dataclass
class Order:
    sent: dict
    wanted: int
    got: int = 0
    open: bool = True


@dataclass
class Batch:
    id: str
    expiry_date: str
    left: int


def rounded(amount, by):
    return (2 * amount + by) // (2 * by)


def unit_cost(typed):
    cost = typed["pack_cost_minor"]
    return None if cost is None else rounded(cost * MICRO, typed["pack_size"])


class Shop:
    def __init__(self, db, clock, till, client_as, seed):
        self.rng = rng = random.Random(seed)
        self.db, self.clock, self.till = db, clock, till
        self.right = seed % 3 == 0  # nothing is typed wrong, and nothing counted
        weighed, costed = seed % 5 == 4, seed % 4 != 1
        self.store, *_ = setup(db, clock, till, refund_limit_minor=None)
        staff(db, clock, self.store)
        self.product = product(
            db, clock, self.store, "MIX", "2.00", unit_type="weight" if weighed else "each"
        )
        self.weighed, self.unit = weighed, 100 if weighed else 1
        self.manager, self.other = client_as("manager"), client_as("manager")
        self.acme = new_supplier(self.manager)
        if costed:
            ok(
                put_product(
                    self.manager, self.acme, self.product, pack_size=12, pack_cost_minor=600
                )
            )
        self.supplier_cost = 50 * MICRO if costed else None
        self.there = {"shelf": 0, "stockroom": 0}
        self.events: list[Event] = []
        self.wrong: list[Wrong] = []
        self.batches: list[Batch] = []
        self.orders: list[Order] = []
        self.sold: list[list] = []  # sale, its line, what was not brought back yet
        self.sent: list[tuple] = []  # requests that may be sent again
        self.count_url: str | None = None  # of the count that goes on
        self.step = 0
        self.log: list[tuple] = []
        if rng.random() < 0.3:
            self.adjust("opening_balance", 20 * self.unit)
            self.there["stockroom"] += 20 * self.unit
            self.events.append(Event(20 * self.unit))

    # ---- the model ----

    @property
    def total(self):
        return self.there["shelf"] + self.there["stockroom"]

    def recorded(self):
        """The balance and the average cost that the history makes."""
        quantity, average = 0, None
        for e in self.events:
            if e.delivery and e.quantity and e.cost is not None:
                if quantity <= 0 or average is None:
                    average = e.cost
                else:
                    average = rounded(
                        quantity * average + e.quantity * e.cost, quantity + e.quantity
                    )
            elif not e.delivery and average is None:
                average = e.found
            quantity += e.quantity
        return quantity, average

    def draw(self, quantity, first=None):
        """From the batches: `first`, then those that expire first."""
        for b in sorted(self.batches, key=lambda b: (b.id != first, b.expiry_date)):
            taken = min(quantity, b.left)
            b.left -= taken
            quantity -= taken

    def left(self, kind, quantity, batch=None, undated=False):
        """Goods went out, at the average cost, from the batches they should."""
        had, average = self.recorded()
        self.events.append(Event(-quantity))
        assert self.last(kind).unit_cost_micro == average
        if undated:  # only what the other goods cannot give
            quantity = max(sum(b.left for b in self.batches) - max(had - quantity, 0), 0)
        self.draw(quantity, batch)

    def check(self):
        self.clock.advance(timedelta(seconds=2))
        wrong = sum(w.over for w in self.wrong if w.counted is None)
        assert balance(self.db, self.store, self.product) == self.recorded()
        assert self.recorded()[0] == self.total + wrong
        sound(self.db, self.store)
        wanted = sum(max(o.wanted - o.got, 0) for o in self.orders if o.open)
        found = orders.on_order(self.db, self.store.id, [self.product.id])
        assert found.get(self.product.id, 0) == wanted
        for o in self.orders:
            if o.open and self.rng.random() < 0.1:
                status = "received" if o.got >= o.wanted else "partly_received"
                assert fetch(self.manager, o.sent)["status"] == (status if o.got else "sent")
        if self.right:
            held = sorted((b.expiry_date.isoformat(), b.quantity_remaining) for b in self.held())
            assert held == sorted((b.expiry_date, b.left) for b in self.batches)

    # ---- the records ----

    def held(self, at_least=0):
        rows = self.db.scalars(
            select(StockBatch)
            .where(StockBatch.product_id == self.product.id)
            .order_by(StockBatch.id)
            .execution_options(populate_existing=True)
        )
        return [b for b in rows if b.quantity_remaining >= at_least]

    def last(self, kind):
        return self.db.scalars(
            select(StockMovement)
            .where(StockMovement.product_id == self.product.id)
            .where(StockMovement.movement_type == kind)
            .order_by(StockMovement.id.desc())
            .limit(1)
        ).one()

    def request(self, client, url, body):
        """Sends it, and some of the times again: that must not change a thing."""
        response = client.post(url, json=body | {"idempotency_key": str(uuid4())})
        if response.is_success:
            self.sent.append((client, url, json.loads(response.request.content)))
            if self.rng.random() < 0.2:
                self.replay(self.sent[-1])
        return response

    def replay(self, sent):
        client, url, body = sent
        if client is not self.till and self.rng.random() < 0.5:
            client = self.other  # another manager sends it
        response = client.post(url, json=body)
        assert response.is_success, response.text

    # ---- what happens ----

    def some(self, most, kind=None):
        """So many pieces, or hundreds of grams, but not more than there are."""
        quantity = self.rng.randint(1, most) * self.unit
        return min(quantity, max(self.there[kind], 0)) if kind else quantity

    def happen(self):
        """One thing, and all of it is checked. While goods are being counted nobody takes any
        unseen, or orders."""
        kinds = ["sale"] * 5 + ["delivery"] * 3 + ["customer return"] * 2 + ["waste"] * 2
        kinds += ["send back", "stickers", "order", "go on with an order", "replay"]
        if not self.right:
            kinds += ["paper return", "theft", "mend", "mend", "mend"]
        kind = self.rng.choice(kinds)
        self.fill_shelf()
        if kind == "sale":
            self.sell(self.some(20, "shelf"))
        elif kind == "delivery":
            self.deliver()
        elif kind == "customer return":
            self.bring_back()
        elif kind == "waste":
            self.waste()
        elif kind == "send back":
            self.send_back()
        elif kind == "paper return":
            self.send_back(never_left=True)
        elif kind == "stickers":
            self.make_stickers()
        elif kind == "order" and not self.count_url:
            self.order()
        elif kind == "go on with an order":
            self.go_on_with_an_order()
        elif kind == "replay" and self.sent:
            self.replay(self.rng.choice(self.sent))
        elif kind == "theft" and not self.count_url:
            self.steal()
        elif kind == "mend":
            self.mend_one()
        self.check()

    def fill_shelf(self):
        if self.there["shelf"] < 15 * self.unit and self.there["stockroom"] > 0:
            self.there = {"shelf": self.total, "stockroom": 0}

    def deliver(self, order=None):
        """What came, and what the clerk typed: not always the same."""
        rng, unit = self.rng, self.unit
        self.step += 1
        came = rng.randint(0 if rng.random() < 0.1 else 1, 30) * unit
        cost = rng.choice([None, 0, 33, rng.randint(1, 5000), 10**12])
        right = {
            "expiry_date": rng.choice([None, *DATES]),
            "pack_size": rng.choice([1, 7, 10, 1000]),
            "pack_cost_minor": cost,
        }
        typed, over = dict(right), 0
        if not self.right:
            over = rng.choice([0, 0, 0, 27 * unit, -min(came, self.some(10))])
            if typed["expiry_date"] and rng.random() < 0.3:
                typed["expiry_date"] = rng.choice([None, *DATES])
            if rng.random() < 0.3:
                typed["pack_cost_minor"] = rng.choice([None, rng.randint(1, 9999)])
            if rng.random() < 0.2:
                typed["pack_size"] = rng.choice([1, 24])
        self.there["stockroom"] += came
        if came and not self.count_url and rng.random() < 0.25:  # sold before it is typed in
            self.fill_shelf()
            self.sell(self.some(20, "shelf"))
        receipt = started(self.manager, self.acme, order and order.sent)
        ok(put(self.manager, receipt, self.product, came + over, damaged_quantity=2, **typed))
        receipt = ok(post(self.manager, receipt))["receipt"]
        [row] = receipt["lines"]
        if rng.random() < 0.2:
            ok(post(self.manager, receipt))
        had, _ = self.recorded()
        event = Event(came + over, unit_cost(typed), delivery=True)
        self.events.append(event)
        if typed["expiry_date"] and came + over:
            left = max(came + over - max(-had, 0), 0)  # what was sold before is gone
            self.batches.append(Batch(row["batch_id"], typed["expiry_date"], left))
        if order:
            order.got += came + over
        made = Line("line", over, self.step, None, receipt["id"], row["id"], came, typed, right)
        made.event, made.order = event, order
        if over or typed != right:
            self.wrong.append(made)
        self.log.append(("delivery", came, over, typed, right))

    def correct(self, ln):
        """One, some or all of what is wrong with a line."""
        rng, changes = self.rng, {}
        if ln.over and rng.random() < 0.8:
            still_over = ln.over // self.unit // 3 * self.unit if rng.random() < 0.3 else 0
            changes["quantity"] = ln.came + (still_over if still_over != ln.over else 0)
        if ln.typed != ln.right and (not changes or rng.random() < 0.6):
            changes |= {
                k: v for k, v in ln.right.items() if ln.typed[k] != v and rng.random() < 0.7
            }
            if "pack_size" in changes or "pack_cost_minor" in changes:
                changes |= {k: ln.right[k] for k in ("pack_size", "pack_cost_minor")}
        if not changes:
            changes = {"quantity": ln.came} if ln.over else dict(ln.right)
        response = self.request(
            self.manager,
            f"/api/goods-in/{ln.id}/lines/{ln.line_id}/correct",
            {"reason": "Mistyped", "base_sequence": ln.corrections} | changes,
        )
        if response.status_code == 422:
            error(response, 422, "expiry_required")
            return
        assert response.is_success, response.text
        ln.corrections += 1
        change = changes.pop("quantity", ln.event.quantity) - ln.event.quantity
        ln.over += change
        ln.typed |= changes
        ln.event.quantity += change
        ln.event.cost = unit_cost(ln.typed)
        if ln.counted:  # the first count that saw the line gives way
            ln.counted.quantity -= change
        if ln.order:
            ln.order.got += change
        if not ln.over and ln.typed == ln.right:
            self.wrong.remove(ln)
        self.log.append(("corrected", changes, change, ln.counted is not None))

    def sell(self, quantity):
        if quantity <= 0:
            return
        if not self.weighed and self.rng.random() < 0.2:
            self.sell_by_hand(quantity)
            return
        added = {"product_id": str(self.product.id), "quantity": quantity}
        basket = ok(self.till.post("/api/baskets/current/lines", json=added))
        batches = []
        if not self.weighed and self.rng.random() < 0.5:
            stickers = self.db.execute(
                select(MarkdownLabel.code, Markdown.batch_id)
                .join(Markdown)
                .where(Markdown.product_id == self.product.id)
                .where(MarkdownLabel.sold_sale_id.is_(None), MarkdownLabel.voided_at.is_(None))
                .order_by(MarkdownLabel.id)
                .limit(max(0, min(3, self.there["shelf"] - quantity)))
            )
            for code, batch_id in stickers.all():
                basket = ok(self.till.post("/api/baskets/current/scan", json={"code": code}))
                batches.append(str(batch_id))
        total = basket["totals"]["total_minor"]
        response = complete(self.till, basket, [cash(total)] if total else [])
        assert response.status_code == 201, response.text
        self.sent.append(
            (self.till, "/api/baskets/current/complete", json.loads(response.request.content))
        )
        sale = response.json()
        self.sold += [[sale["id"], ln["id"], ln["quantity"]] for ln in sale["lines"]]
        _, average = self.recorded()
        moved = select(StockMovement).where(StockMovement.reference_id == UUID(sale["id"]))
        assert {m.unit_cost_micro for m in self.db.scalars(moved)} == {average}
        self.there["shelf"] -= quantity + len(batches)
        self.events.append(Event(-quantity - len(batches)))
        for batch_id in batches:  # a sticker takes from its own batch
            self.draw(1, batch_id)
        self.draw(quantity)
        self.log.append(("sale", quantity, len(batches)))

    def sell_by_hand(self, quantity):
        sale = {
            "occurred_at": self.clock.now().isoformat(),
            "note": "Paper",
            "lines": [
                {
                    "product_id": str(self.product.id),
                    "quantity": quantity,
                    "unit_price_minor": 200,
                }
            ],
            "tenders": [cash(200 * quantity)],
        }
        response = self.request(self.manager, "/api/sales/manual", sale)
        assert response.status_code == 201, response.text
        made = response.json()
        self.sold += [[made["id"], ln["id"], ln["quantity"]] for ln in made["lines"]]
        self.there["shelf"] -= quantity
        self.events.append(Event(-quantity))
        self.draw(quantity)
        self.log.append(("sale by hand", quantity))

    def bring_back(self):
        if not (left := [s for s in self.sold if s[2]]):
            return
        sale = self.rng.choice(left)
        quantity = self.rng.randint(1, sale[2] // self.unit) * self.unit
        kind = self.rng.choice(["sellable", "sellable", "waste"])
        back = {"sale_line_id": sale[1], "quantity": quantity, "disposition": kind}
        body = {"sale_id": sale[0], "method": "cash", "approval": SUE, "lines": [back]}
        response = self.request(self.till, "/api/returns", body)
        assert response.status_code == 201, response.text
        sale[2] -= quantity
        if kind == "sellable":
            self.there["shelf"] += quantity
            self.events.append(Event(quantity))
        self.log.append(("customer return", quantity, kind))

    def adjust(self, kind, change, **extra):
        body = {"product_id": str(self.product.id), "movement_type": kind, "reason": "x"}
        body |= {"quantity_delta": change} | extra
        response = self.request(self.manager, "/api/stock/adjustments", body)
        assert response.status_code == 201 or "undated" in extra, response.text
        return response.status_code == 201

    def waste(self):
        if not (quantity := self.some(5, "shelf")):
            return
        kind = self.rng.choice(["damaged", "expired", "unknown_loss"])
        how, batch_id = self.rng.choice(["any", "dated", "undated"]), None
        if how == "undated":
            dated = sum(b.quantity_remaining for b in self.held())
            enough = max(self.recorded()[0], 0) - dated >= quantity
            assert self.adjust(kind, -quantity, undated=True) == enough
            if not enough:
                return
        elif how == "dated" and (held := self.held(quantity)):
            batch_id = str(self.rng.choice(held).id)
            self.adjust(kind, -quantity, batch_id=batch_id)
        else:
            self.adjust(kind, -quantity)
        self.there["shelf"] -= quantity
        self.left(kind, quantity, batch_id, how == "undated")
        self.log.append(("waste", quantity, kind, how))

    def send_back(self, *, never_left=False):
        """To the supplier; `never_left`: only on paper, until it is voided."""
        self.step += 1
        quantity = self.some(4)
        if not never_left and self.there["stockroom"] < quantity:
            return
        held = self.held(quantity)
        batch_id = str(self.rng.choice(held).id) if held and self.rng.random() < 0.5 else None
        row = {"product_id": str(self.product.id), "quantity": quantity, "reason": "Damaged"}
        body = {"supplier_id": self.acme["id"], "allow_negative": True}
        body["lines"] = [row | ({"batch_id": batch_id} if batch_id else {})]
        response = self.request(self.manager, "/api/supplier-returns", body)
        assert response.status_code == 201, response.text
        self.left("supplier_return", quantity, batch_id)
        if never_left:
            self.wrong.append(Wrong("paper", -quantity, self.step, id=response.json()["id"]))
        else:
            self.there["stockroom"] -= quantity
        self.log.append(("sent back", quantity, batch_id, never_left))

    def make_stickers(self):
        held = self.held(2)
        batch = self.rng.choice(held) if held and self.rng.random() < 0.8 else None
        body = {
            "product_id": str(self.product.id),
            "price": "0.10" if self.weighed else "1.00",
            "reason": "Short date",
            "label_count": self.rng.randint(1, 2),
        }
        if self.weighed:
            body["quantity_grams"] = self.unit
        if batch:
            body["batch_id"] = str(batch.id)
        response = self.request(self.manager, "/api/markdowns", body)
        if response.status_code == 409:
            error(response, 409, "batch_short")
        elif self.rng.random() < 0.2:
            ok(self.manager.post(f"/api/markdowns/{response.json()['id']}/cancel"))
        self.log.append(("stickers", body["label_count"], response.status_code))

    def order(self):
        packs, size = self.rng.randint(1, 6), self.rng.choice([1, 10]) * self.unit
        made = create(self.manager, self.acme, line(self.product, packs, pack_size=size))
        self.orders.append(Order(ok(send(self.manager, made)), packs * size))
        self.log.append(("order", packs * size))

    def go_on_with_an_order(self):
        if not (still := [o for o in self.orders if o.open]):
            return
        order, kind = self.rng.choice(still), self.rng.choice(["come", "come", "cancel", "close"])
        status = fetch(self.manager, order.sent)["status"]
        if kind == "come":
            self.deliver(order)
        elif (kind, status) in (("cancel", "sent"), ("close", "partly_received")):
            action = "cancel" if kind == "cancel" else "close-short"
            ok(act(self.manager, order.sent, action))
            order.open = False
            self.log.append((action,))

    def steal(self):
        self.step += 1
        if quantity := self.some(6, "shelf"):
            self.there["shelf"] -= quantity
            self.wrong.append(Wrong("theft", quantity, self.step))
            self.log.append(("theft", quantity))

    # ---- mending ----

    def mend_one(self):
        """Not by hand while a count goes on: whoever does that says what is there now."""
        found = [w for w in self.wrong if not (self.count_url and w.kind == "theft")]
        if found:
            self.mend(self.rng.choice(found))

    def mend(self, wrong):
        if isinstance(wrong, Line):
            self.correct(wrong)
            return
        if wrong.kind == "theft":
            self.adjust("count_correction", -wrong.over)
        else:
            for _ in range(self.rng.choice([1, 2])):
                url = f"/api/supplier-returns/{wrong.id}/void"
                ok(self.manager.post(url, json={"reason": "Never left"}))
        if wrong.counted is None:
            self.events.append(Event(-wrong.over))
        self.wrong.remove(wrong)
        self.log.append(("mended", wrong.kind, wrong.over))

    def mend_all(self):
        """Until all is right. Only a date that the server wants to keep may stay wrong."""
        for wrong in list(self.wrong):
            while wrong in self.wrong:
                before = len(self.log)
                self.mend(wrong)
                self.check()
                if len(self.log) == before:  # refused: expiry_required
                    break
        assert not [w for w in self.wrong if w.over]

    # ---- counting ----

    def count(self):
        """What is there is counted right, whatever happens meanwhile."""
        if self.total < 0:
            return
        self.fill_shelf()
        scope = "all" if self.total == 0 else self.rng.choice(["scanned", "all"])
        self.count_url = f"/api/stock-counts/{uuid4()}"
        ok(self.manager.put(self.count_url, json={"scope": scope}))
        self.log.append(("count", scope))
        if self.total == 0 and self.rng.random() < 0.8:
            self.count_nothing()
        else:
            self.count_goods()
        self.count_url = None
        self.check()

    def some_happen(self, most=2):
        for _ in range(self.rng.randint(0, most)):
            self.happen()

    def enter(self, area, quantity, **extra):
        """Sent twice, as by a phone that got no answer."""
        url, sent = f"{self.count_url}/entries/{uuid4()}", {"product_id": str(self.product.id)}
        sent |= {"area": area, "quantity": quantity} | extra
        made = ok(self.manager.put(url, json=sent))
        assert ok(self.manager.put(url, json=sent)) == made
        return made["id"]

    def post_json(self, action, **sent):
        response = self.manager.post(f"{self.count_url}/{action}", json=sent)
        assert response.is_success, response.text
        return response.json() if response.content else None

    def to_review(self):
        return self.post_json("to-review")["version"]

    def count_nothing(self):
        """Nobody finds any, so it is set to zero, unless some came meanwhile."""
        self.some_happen()
        self.post_json("set-to-zero", version=self.to_review())
        entries = ok(self.manager.get(f"{self.count_url}/entries"))["items"]
        assert not entries or self.total == 0, "0 was said of goods that are there"
        self.step += 1
        zeroed = self.step
        for _ in range(self.rng.randint(0, 2)):
            self.step += 1
            self.happen()
        self.post_json("post", version=ok(self.manager.get(self.count_url))["version"])
        if entries:
            self.settle(zeroed, zeroed)

    def count_goods(self):
        areas = ["shelf"]
        if self.there["stockroom"] > 0 or self.rng.random() < 0.5:
            areas = self.rng.choice([["shelf", "stockroom"], ["stockroom", "shelf"]])
        at, late = {}, []
        for area in areas:
            self.step += 1
            at[area] = self.step
            how = self.rng.choice(["plain", "replaces", "recount", "late", "late"])
            self.log.append(("entry", area, self.there[area], how))
            if how == "late":
                late.append((area, self.there[area], moment()))
                timer.sleep(0.25)
            else:
                self.enter_somehow(area, how if area == areas[0] else "plain")
            if area != areas[-1] and self.rng.random() < 0.6:
                self.between_the_areas()
        self.step += 1
        self.some_happen(3)
        self.rng.shuffle(late)
        for area, quantity, counted_at in late:
            self.enter(area, quantity, age_seconds=timer.time() - counted_at)
        if self.rng.random() < 0.1:
            ok(self.manager.post(f"{self.count_url}/cancel"))
            self.log.append(("count cancelled",))
            return
        version = self.to_review()
        self.some_happen()
        if self.rng.random() < 0.4:
            version, at = self.count_again(version)
        self.post_count(version)
        self.settle(at["shelf"], at.get("stockroom", at["shelf"]))

    def enter_somehow(self, area, how):
        there, extra = self.there[area], {}
        if how == "replaces":
            extra["replaces"] = [self.enter(area, there + 5)]
        elif how == "recount":
            entry_id = self.enter(area, there + 3)
            self.post_json("recount", product_id=str(self.product.id), entry_ids=[entry_id])
        self.enter(area, there, **extra)

    def between_the_areas(self):
        """No goods walk from one area to the other, but some come, or are sold."""
        self.step += 1
        kind = self.rng.choice(["deliver", "mend", "sell"])
        if kind == "deliver":
            self.deliver()
        elif kind == "sell":
            self.sell(min(self.there["shelf"], 3 * self.unit))
        else:
            self.mend_one()
        self.check()

    def count_again(self, version):
        """Sent back by the manager, or taken out by the clerk: then counted anew."""
        product_id = str(self.product.id)
        if self.rng.random() < 0.5:
            self.post_json("send-back", version=version, product_ids=[product_id])
        else:
            self.post_json("reopen")
            entries = ok(self.manager.get(f"{self.count_url}/entries"))["items"]
            self.post_json("take-out", product_id=product_id, entry_ids=[e["id"] for e in entries])
        self.some_happen()
        at = {}
        for area in ("shelf", "stockroom"):
            self.step += 1
            at[area] = self.step
            self.enter(area, self.there[area])
            self.log.append(("entry again", area, self.there[area]))
            if area == "shelf" and self.rng.random() < 0.5:
                self.deliver()
                self.check()
        self.step += 1
        self.some_happen()
        version = self.to_review()
        self.some_happen()
        return version, at

    def post_count(self, version):
        """By the request, or by the worker while the shop goes on."""
        if self.rng.random() < 0.3:
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(counts, "INLINE", 0)
                self.post_json("post", version=version)
            self.log.append(("posted by the worker",))
            if ok(self.manager.get(self.count_url))["status"] == "posting":
                self.some_happen()
            for waiting in counts.waiting_counts(self.db):
                while not counts.post_next(self.db, self.clock, waiting).finished:
                    pass
        for _ in range(2):
            self.post_json("post", version=version)

    def settle(self, shelf_at, documents_at):
        """The count found all that was wrong before it: thefts by the shelf, documents by the
        stockroom, where their goods go."""
        found = [
            w
            for w in self.wrong
            if w.counted is None and w.step <= (shelf_at if w.kind == "theft" else documents_at)
        ]
        over, (_, average) = sum(w.over for w in found), self.recorded()
        event = Event(-over, found=self.supplier_cost if average is None and over else None)
        self.events.append(event)
        for w in found:
            w.counted = event
        self.wrong = [w for w in self.wrong if not (w.kind == "theft" and w.counted)]
        self.log.append(("counted", -over))


@pytest.mark.parametrize("seed", SHOPS)
def test_a_shop_whose_records_and_shelves_agree(client, client_as, db, clock, seed):
    shop = Shop(db, clock, client, client_as, seed)
    try:
        for _ in range(STEPS):
            if not shop.right and shop.rng.random() < 0.08:
                shop.count()
            else:
                shop.happen()
        shop.mend_all()
    except BaseException:
        print(*shop.log, sep="\n")
        raise
    assert shop.recorded()[0] == shop.total
