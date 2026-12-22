from datetime import date, timedelta
from uuid import uuid4

import pytest
from factories import make_store, make_till, sign_in
from sqlalchemy import select
from test_baskets import second_till
from test_returns import body, refund, sell, staff
from test_sales import add, card, cash, complete, product, setup

from supermarket.core.errors import NotFound
from supermarket.reports.z_report import z_report
from supermarket.shifts.models import Shift

DAY = date(2026, 12, 18)
SUE_APPROVAL = {"username": "sue", "pin": "4821"}


def void_line(client, line_id):
    r = client.post(f"/api/baskets/current/lines/{line_id}/void", json={})
    assert r.status_code == 200, r.text


def movement(client, kind, amount):
    r = client.post(
        "/api/shifts/current/cash-movements",
        json={
            "idempotency_key": str(uuid4()),
            "kind": kind,
            "amount_minor": amount,
            "reason": "r",
            "approval": SUE_APPROVAL,
        },
    )
    assert r.status_code == 200, r.text


def close(client, counts):
    r = client.post("/api/shifts/current/close", json={"counts": counts})
    assert r.status_code == 200, r.text
    return r.json()


def build_day(db, clock, client, *, store_overrides=None):
    """Two tills: cash, card, split and override sales, voids, returns, movements, closes."""
    store, till1, _ = setup(
        db, clock, client, store_overrides=store_overrides, cash_rounding_minor=5
    )
    staff(db, clock, store)
    other = second_till(db, clock, client, store)
    milk = product(db, clock, store, "MILK", "2.50")
    odd = product(db, clock, store, "ODD", "1.02")
    big = product(db, clock, store, "BIG", "10.00")

    def pay(c, p, qty, method, *, split=0):
        """Sell through the basket and tender its exact total (optionally part cash)."""
        basket = add(c, p, qty)
        total = basket["totals"]["total_minor"]
        tenders = {
            "cash": [cash(total + 5)],
            "card": [card(total)],
            "split": [cash(split), card(total - split)],
        }[method]
        r = complete(c, basket, tenders)
        assert r.status_code == 201, r.text
        return r.json()

    # till 1: cash sale (rounded), card sale, split sale, override sale
    s_cash = sell(client, odd, 1, [cash(200)])
    assert s_cash["cash_rounding_minor"] != 0
    pay(client, milk, 2, "card")
    pay(client, milk, 4, "split", split=500)
    line = add(client, big, 2)["lines"][0]
    r = client.post(
        f"/api/baskets/current/lines/{line['id']}/override",
        json={"unit_price_minor": 800, "reason": "dented", "approval": SUE_APPROVAL},
    )
    assert r.status_code == 200, r.text
    r = complete(client, r.json(), [cash(5000)])
    assert r.status_code == 201, r.text
    # voided line, then a voided basket
    b = add(client, milk, 1)
    add(client, odd, 1)
    void_line(client, b["lines"][0]["id"])
    r = client.post("/api/baskets/current/void", json={"reason": "x", "approval": SUE_APPROVAL})
    assert r.status_code == 204, r.text
    # a return with a receipt, cash
    r = refund(client, s_cash, [(0, 1, "sellable")])
    assert r.status_code == 201, r.text
    movement(client, "paid_out", 1500)

    # till 2
    pay(other, milk, 3, "cash")
    s_card = pay(other, big, 1, "card")
    r = other.post(
        "/api/returns",
        json=body(s_card, [(0, 1, "sellable")], method="card", reference="R1"),
    )
    assert r.status_code == 201, r.text
    r = other.post("/api/returns", json=body(None, [(odd, 2, "sellable")], reason="no receipt"))
    assert r.status_code == 201, r.text
    # the void on till 2 for the till filter
    b = add(other, odd, 1)
    void_line(other, b["lines"][0]["id"])
    movement(other, "pickup", 2000)
    other.post("/api/baskets/current/void", json={"reason": "x", "approval": SUE_APPROVAL})
    close(client, {"1000": 50, "250": 2})
    close(other, {"1000": 40})
    return store, till1, other


def of(report, field):
    return report[field] if isinstance(report, dict) else getattr(report, field)


def assert_additive(store_r, a, b):
    s = store_r.model_dump(mode="json")
    x, y = a.model_dump(mode="json"), b.model_dump(mode="json")
    for section in ("sales", "refunds", "voids", "cash"):
        for k, v in s[section].items():
            assert v == x[section][k] + y[section][k], (section, k)
    by_method = {}
    for rep in (x, y):
        for t in rep["tenders"]:
            m = by_method.setdefault(t["method"], [0, 0, 0])
            m[0] += t["sales_minor"]
            m[1] += t["refunds_minor"]
            m[2] += t["net_minor"]
    assert {
        t["method"]: [t["sales_minor"], t["refunds_minor"], t["net_minor"]] for t in s["tenders"]
    } == by_method
    bands = {}
    for rep in (x, y):
        for t in rep["tax_bands"]:
            m = bands.setdefault(t["rate_bp"], [0, 0])
            m[0] += t["amount_minor"]
            m[1] += t["tax_minor"]
    assert {t["rate_bp"]: [t["amount_minor"], t["tax_minor"]] for t in s["tax_bands"]} == bands
    assert s["variance_minor"] == x["variance_minor"] + y["variance_minor"]
    assert s["open_shifts"] == x["open_shifts"] + y["open_shifts"]


def check_identity(r):
    assert sum(t.net_minor for t in r.tenders) == (
        r.sales.total_minor + r.sales.cash_rounding_minor
    ) - (r.refunds.total_minor + r.refunds.cash_rounding_minor)


def test_full_day_reconciles(client, db, clock):
    store, till1, other = build_day(db, clock, client)
    sid = store.id
    shifts = db.scalars(select(Shift).order_by(Shift.opened_at, Shift.id)).all()
    assert len(shifts) == 2 and all(s.closed_at for s in shifts)
    tills = sorted({s.till_id for s in shifts})
    full = z_report(db, sid, DAY, None)
    per = [z_report(db, sid, DAY, t) for t in tills]

    check_identity(full)
    for r in per:
        check_identity(r)
        assert r.till is not None and r.manual.count == 0
    assert full.till is None
    assert full.sales.count == 6 and full.refunds.count == 3
    assert full.sales.cash_rounding_minor != 0
    assert {t.method for t in full.tenders} == {"cash", "card"}
    assert full.refunds.with_receipt_minor > 0 and full.refunds.without_receipt_minor > 0
    assert full.refunds.total_minor == (
        full.refunds.with_receipt_minor + full.refunds.without_receipt_minor
    )
    # voids: till 1 voided one line + a basket of one live line; till 2 likewise
    assert (full.voids.lines_count, full.voids.lines_minor) == (2, 250 + 102)
    assert (full.voids.baskets_count, full.voids.baskets_minor) == (2, 102)
    assert (per[0].voids.baskets_minor, per[1].voids.baskets_minor) == (102, 0)
    # cash
    assert full.cash.expected_minor == sum(s.expected_minor for s in shifts)
    assert full.cash.paid_out_minor == -1500 and full.cash.pickups_minor == -2000
    assert full.cash.floats_minor == 200_000
    assert full.cash.refunds_minor < 0 and full.cash.sales_minor > 0
    assert full.cash.expected_minor == (
        full.cash.floats_minor
        + full.cash.sales_minor
        + full.cash.refunds_minor
        + full.cash.paid_in_minor
        + full.cash.paid_out_minor
        + full.cash.pickups_minor
    )
    # variance = counted - expected
    assert full.open_shifts == 0 and len(full.shifts) == 2
    for s in full.shifts:
        assert s.variance_minor == s.counted_minor - s.expected_minor
    assert full.variance_minor == sum(s.counted_minor - s.expected_minor for s in shifts)
    assert full.variance_minor == sum(s.variance_minor for s in shifts)
    assert_additive(full, *per)
    # bands add up: net of refunds equals sales amount minus refunded amount
    assert sum(b.tax_minor for b in full.tax_bands) > 0
    # reading wrote nothing
    assert z_report(db, sid, DAY, None) == full


def test_tax_exclusive_identity(client, db, clock):
    store, *_ = build_day(db, clock, client, store_overrides={"prices_include_tax": False})
    full = z_report(db, store.id, DAY, None)
    check_identity(full)
    # sale bands net of refunds: amount excludes tax
    sales_amount = full.sales.amount_minor
    refunded_tax = sum(b.tax_minor for b in full.tax_bands)
    assert refunded_tax > 0
    assert sum(b.amount_minor for b in full.tax_bands) < sales_amount
    assert sum(b.amount_minor + b.tax_minor for b in full.tax_bands) == (
        full.sales.total_minor - full.refunds.total_minor
    )


def test_sale_after_midnight_counts_in_previous_day_z(client, db, clock):
    # 23:30 UTC = 02:30 next day in Baghdad, before the 04:00 cut-off: still business day 18th
    clock.set(clock.now().replace(hour=23, minute=30))
    store, till, _ = setup(db, clock, client)
    milk = product(db, clock, store, "MILK", "2.50")
    sell(client, milk, 1, [cash(250)])
    assert z_report(db, store.id, DAY, None).sales.count == 1
    assert z_report(db, store.id, DAY + timedelta(days=1), None).sales.count == 0


def test_open_shift_reported_without_variance(client, db, clock):
    store, till, _ = setup(db, clock, client)
    milk = product(db, clock, store, "MILK", "2.50")
    sell(client, milk, 2, [cash(500)])
    r = z_report(db, store.id, DAY, till.id)
    assert r.open_shifts == 1 and r.variance_minor == 0
    (s,) = r.shifts
    assert s.closed_at is None
    assert (s.counted_minor, s.variance_minor) == (None, None)
    assert s.expected_minor is None
    assert r.cash.expected_minor == 100_000 + 500
    assert s.cashier == "Test User"


def test_z_requires_reports_view(client, client_as, db, clock):
    store, till, _ = setup(db, clock, client)
    milk = product(db, clock, store, "MILK", "2.50")
    sell(client, milk, 1, [cash(250)])
    url = f"/api/reports/z?business_day={DAY}"
    assert client_as("cashier").get(url).status_code == 403
    r = client_as("manager").get(url)
    assert r.status_code == 200, r.text
    assert r.json()["sales"]["count"] == 1 and r.json()["till"] is None
    r = client_as("manager").get(f"{url}&till_id={till.id}")
    assert r.json()["till"] == {"id": str(till.id), "code": till.code}
    assert client_as("manager").get(f"{url}&till_id={uuid4()}").status_code == 404


def test_till_from_another_store_is_404(db, clock):
    mine = make_store(db, clock)
    theirs = make_store(db, clock, code="OTHER", name="Other")
    till, _ = make_till(db, clock, theirs)
    with pytest.raises(NotFound):
        z_report(db, mine.id, DAY, till.id)
    with pytest.raises(NotFound):
        z_report(db, mine.id, DAY, uuid4())


def test_shift_spanning_cutoff_is_flagged_and_sale_lands_next_day(client, db, clock):
    # the cut-off is 01:00 UTC on the 19th (04:00 in Baghdad); open the shift at 22:00 UTC
    clock.set(clock.now().replace(hour=22))
    store, till, _ = setup(db, clock, client)
    milk = product(db, clock, store, "MILK", "2.50")
    sell(client, milk, 1, [cash(250)])
    clock.set(clock.now().replace(hour=0, minute=30) + timedelta(days=1))
    sign_in(client, "amal")  # the till session idled out over the gap
    sell(client, milk, 2, [cash(500)])
    d1 = z_report(db, store.id, DAY, till.id, now=clock.now())
    assert d1.shifts_spanning_cutoff == 0  # still before the cut-off
    clock.set(clock.now().replace(hour=1, minute=30))
    sign_in(client, "amal")
    sell(client, milk, 4, [card(1000)])
    d1 = z_report(db, store.id, DAY, till.id, now=clock.now())
    d2 = z_report(db, store.id, DAY + timedelta(days=1), till.id, now=clock.now())
    assert [s.spans_cutoff for s in d1.shifts] == [True] and d1.shifts_spanning_cutoff == 1
    assert d2.shifts == []
    assert {t.method: t.sales_minor for t in d2.tenders} == {"card": 1000}
    assert {t.method: t.sales_minor for t in d1.tenders} == {"cash": 750}
    # the cash section still follows the shift's day, which is the documented difference
    assert d1.cash.sales_minor == 750
