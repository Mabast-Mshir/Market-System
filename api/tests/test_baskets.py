from datetime import UTC, datetime, timedelta
from uuid import UUID

from factories import (
    device,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    open_shift_api,
    set_price,
    sign_in,
    system_ctx,
)
from fastapi.testclient import TestClient
from sqlalchemy import select

from supermarket.audit.models import AuditLog
from supermarket.catalogue.barcodes import gtin_check_digit
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.checkout.settings_service import CheckoutSettingsPatch, update_checkout_settings
from supermarket.shifts.models import Shift

WEIGHT_LAYOUT = {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"}
PRICE_LAYOUT = {"pattern": "22IIIIXVVVVVC", "value_kind": "price_minor"}
DENOMS = [250, 500, 1000, 5000, 10000]


def ean(body12: str) -> str:
    return body12 + str(gtin_check_digit(body12))


def weight_label(plu: int, grams: int) -> str:
    return ean(f"21{plu:05d}{grams:05d}")


def price_label(plu: int, minor: int) -> str:
    return ean(f"22{plu:04d}0{minor:05d}")


def setup(db, clock, client, **settings):
    store = make_store(db, clock)
    update_checkout_settings(
        system_ctx(db, clock, store.id),
        CheckoutSettingsPatch(
            denominations=DENOMS, scale_layouts=[WEIGHT_LAYOUT, PRICE_LAYOUT], **settings
        ),
    )
    till, token = make_till(db, clock, store)
    cashier = make_pin_user(db, clock, store, role_code="cashier", username="amal")
    device(client, token)
    sign_in(client, "amal")
    open_shift_api(client)
    return store, till, token, cashier


def product(db, clock, store, sku, price, *, unit_type="each", barcodes=(), plu=None):
    p = make_product(db, clock, store, sku=sku, unit_type=unit_type, barcodes=barcodes)
    if plu is not None:
        p.plu = plu
        db.flush()
    if price is not None:
        set_price(db, clock, store, p, price)
    return p


def err(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code, r.text
    return r.json()["error"]


def scan(client, code):
    return client.post("/api/baskets/current/scan", json={"code": code})


def live(basket):
    return [ln for ln in basket["lines"] if ln["voided_at"] is None]


def second_till(db, clock, client, store, code="T2", username="bob"):
    """A second till with its own signed-in cashier and open shift."""
    _, token = make_till(db, clock, store, code=code)
    make_pin_user(db, clock, store, role_code="cashier", username=username)
    c = TestClient(client.app)
    device(c, token)
    sign_in(c, username)
    open_shift_api(c)
    return c


def test_scan_each_product_uses_current_price_and_tax_rate(client, db, clock):
    store, till, _, cashier = setup(db, clock, client)
    code = ean("628100000001")
    p = product(db, clock, store, "MILK", "2.50", barcodes=[code])
    r = scan(client, code)
    assert r.status_code == 200, r.text
    b = r.json()
    (line,) = b["lines"]
    assert (line["quantity"], line["unit_price_minor"], line["amount_minor"]) == (1, 250, 250)
    assert (line["tax_rate_bp"], line["tax_class_code"]) == (1500, "STD")
    assert (line["price_source"], line["original_price_minor"], line["discount_minor"]) == (
        "price",
        250,
        0,
    )
    assert line["sku"] == "MILK" and line["name"] == p.name and line["barcode"] == "0" + code
    # prices include tax: 250 * 1500 / 11500 = 32.6 -> 33
    assert b["totals"]["amount_minor"] == 250 and b["totals"]["tax_minor"] == 33
    assert b["totals"]["total_minor"] == 250
    assert b["totals"]["bands"] == [{"rate_bp": 1500, "amount_minor": 250, "tax_minor": 33}]
    assert b["status"] == "open"
    basket = db.execute(select(Basket)).scalar_one()
    assert (basket.till_id, basket.created_by, basket.store_id) == (till.id, cashier.id, store.id)
    # one row per scan: a second scan of the same product is its own line
    b = scan(client, code).json()
    assert [ln["quantity"] for ln in b["lines"]] == [1, 1]
    assert len({ln["id"] for ln in b["lines"]}) == 2 and b["totals"]["amount_minor"] == 500
    assert client.get("/api/baskets/current").json()["id"] == b["id"]


def test_current_is_null_without_a_basket(client, db, clock):
    setup(db, clock, client)
    r = client.get("/api/baskets/current")
    assert r.status_code == 200 and r.json() is None


def test_scan_upc12_finds_ean13_registration(client, db, clock):
    store, *_ = setup(db, clock, client)
    upc = "03600029145"
    upc12 = upc + str(gtin_check_digit("0" + upc))
    product(db, clock, store, "UPC", "1.00", barcodes=["0" + upc12])
    r = scan(client, upc12)
    assert r.status_code == 200, r.text
    assert r.json()["lines"][0]["sku"] == "UPC"


def test_scan_weight_label(client, db, clock):
    store, *_ = setup(db, clock, client)
    product(db, clock, store, "CHEESE", "12.99", unit_type="weight", plu="123")
    r = scan(client, weight_label(123, 1255))
    assert r.status_code == 200, r.text
    (line,) = r.json()["lines"]
    assert (line["quantity"], line["unit_price_minor"], line["amount_minor"]) == (1255, 1299, 1630)
    assert line["price_source"] == "price"


def test_weight_label_bounds_and_value_scale(client, db, clock):
    store, *_ = setup(db, clock, client)
    product(db, clock, store, "CHEESE", "10.00", unit_type="weight", plu="123")
    err(scan(client, weight_label(123, 0)), 422, "quantity_invalid")
    r = scan(client, weight_label(123, 99999))
    assert r.status_code == 200 and r.json()["lines"][0]["quantity"] == 99999
    # a scale that reports in 2 g steps can exceed the 100 kg cap
    update_checkout_settings(
        system_ctx(db, clock, store.id),
        CheckoutSettingsPatch(
            scale_layouts=[WEIGHT_LAYOUT, PRICE_LAYOUT]
            + [{"pattern": "23IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": 2}]
        ),
    )
    err(scan(client, ean(f"23{123:05d}{99999:05d}")), 422, "quantity_invalid")


def test_scan_price_label_charges_label_price(client, db, clock):
    store, *_ = setup(db, clock, client)
    product(db, clock, store, "CAKE", "44.80", plu="123")
    r = scan(client, price_label(123, 4500))
    assert r.status_code == 200, r.text
    (line,) = r.json()["lines"]
    assert (line["quantity"], line["amount_minor"], line["price_source"]) == (1, 4500, "label")
    assert (line["unit_price_minor"], line["discount_minor"]) == (4500, 0)


def test_price_label_on_weight_product_derives_grams(client, db, clock):
    store, *_ = setup(db, clock, client)
    product(db, clock, store, "FISH", "12.99", unit_type="weight", plu="77")
    r = scan(client, price_label(77, 4500))
    assert r.status_code == 200, r.text
    (line,) = r.json()["lines"]
    assert line["quantity"] == 3464  # 4500 * 1000 / 1299
    assert line["amount_minor"] == 4500 and line["price_source"] == "label"
    # a label-priced line keeps its price
    err(
        client.patch(f"/api/baskets/current/lines/{line['id']}", json={"quantity": 5}),
        409,
        "label_priced",
    )


def test_unknown_barcode_and_unknown_plu_are_404_unknown_barcode(client, db, clock):
    setup(db, clock, client)
    code = ean("628100000099")
    e = err(scan(client, code), 404, "unknown_barcode")
    assert e["details"] == {"code": code}
    label = weight_label(999, 500)
    assert err(scan(client, label), 404, "unknown_barcode")["details"] == {"code": label}
    err(scan(client, "not a barcode"), 404, "unknown_barcode")
    assert client.get("/api/baskets/current").json() is None  # nothing was created


def test_no_price_is_409(client, db, clock):
    store, *_ = setup(db, clock, client)
    code = ean("628100000002")
    p = product(db, clock, store, "NOPRICE", None, barcodes=[code])
    e = err(scan(client, code), 409, "no_price")
    assert e["details"] == {"product_id": str(p.id)}


def test_plain_barcode_on_weight_product_needs_weight(client, db, clock):
    store, *_ = setup(db, clock, client)
    code = ean("628100000003")
    p = product(db, clock, store, "APPLES", "3.00", unit_type="weight", barcodes=[code])
    e = err(scan(client, code), 409, "weight_required")
    assert e["details"] == {"product_id": str(p.id)}
    r = client.post("/api/baskets/current/lines", json={"product_id": str(p.id), "quantity": 1500})
    assert r.status_code == 200, r.text
    (line,) = r.json()["lines"]
    assert (line["quantity"], line["amount_minor"], line["barcode"]) == (1500, 450, None)


def test_add_product_quantity_bounds(client, db, clock):
    store, *_ = setup(db, clock, client)
    each = product(db, clock, store, "E", "1.00")
    wt = product(db, clock, store, "W", "1.00", unit_type="weight")
    url = "/api/baskets/current/lines"
    for pid, q in ((each.id, 0), (each.id, 10_000), (wt.id, 0), (wt.id, 100_001), (wt.id, None)):
        err(client.post(url, json={"product_id": str(pid), "quantity": q}), 422, "quantity_invalid")
    assert client.post(url, json={"product_id": str(each.id)}).json()["lines"][0]["quantity"] == 1
    r = client.post(url, json={"product_id": str(each.id), "quantity": 9_999})
    assert r.status_code == 200 and len(r.json()["lines"]) == 2  # no merging into line one
    r = client.post(url, json={"product_id": str(wt.id), "quantity": 100_000})
    assert r.status_code == 200
    err(
        client.post(url, json={"product_id": "00000000-0000-0000-0000-000000000000"}),
        404,
        "not_found",
    )


def test_set_quantity(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "E", "1.25")
    line = client.post("/api/baskets/current/lines", json={"product_id": str(p.id)}).json()[
        "lines"
    ][0]
    url = f"/api/baskets/current/lines/{line['id']}"
    b = client.patch(url, json={"quantity": 4}).json()
    assert b["lines"][0]["quantity"] == 4 and b["totals"]["amount_minor"] == 500
    err(client.patch(url, json={"quantity": 0}), 422, "quantity_invalid")
    err(client.patch(url, json={"quantity": 10_000}), 422, "quantity_invalid")
    e = err(client.patch(url, json={"quantity": 3}), 409, "void_required")
    assert e["details"] == {"line_id": line["id"]}
    after = client.get("/api/baskets/current").json()
    assert after["lines"][0]["quantity"] == 4 and after["totals"]["amount_minor"] == 500
    assert client.patch(url, json={"quantity": 4}).status_code == 200  # unchanged is not lower
    b = client.patch(url, json={"quantity": 6}).json()
    assert b["lines"][0]["amount_minor"] == 750
    rows = db.execute(select(AuditLog).where(AuditLog.action == "basket.set_quantity")).scalars()
    assert len(list(rows)) == 3
    err(
        client.patch(
            "/api/baskets/current/lines/00000000-0000-0000-0000-000000000000",
            json={"quantity": 1},
        ),
        404,
        "not_found",
    )


def test_price_change_after_scan_does_not_reprice_line(client, db, clock):
    store, *_ = setup(db, clock, client)
    code = ean("628100000004")
    p = product(db, clock, store, "OIL", "10.00", barcodes=[code])
    first = scan(client, code).json()
    clock.advance(timedelta(minutes=1))
    set_price(db, clock, store, p, "12.00")
    b = client.get("/api/baskets/current").json()
    assert b["lines"][0]["unit_price_minor"] == 1000 and b["totals"]["amount_minor"] == 1000
    assert b["id"] == first["id"]
    b = scan(client, code).json()  # a new price is a new line
    assert [(ln["quantity"], ln["unit_price_minor"]) for ln in b["lines"]] == [(1, 1000), (1, 1200)]
    assert b["totals"]["amount_minor"] == 2200


def test_void_line_recorded_and_excluded_from_totals(client, db, clock):
    store, _, _, cashier = setup(db, clock, client)
    a = product(db, clock, store, "A", "1.00")
    b2 = product(db, clock, store, "B", "2.00")
    url = "/api/baskets/current/lines"
    first = client.post(url, json={"product_id": str(a.id)}).json()["lines"][0]
    client.post(url, json={"product_id": str(b2.id)})
    r = client.post(f"{url}/{first['id']}/void", json={"reason": "  changed mind "})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["totals"]["amount_minor"] == 200
    voided = next(ln for ln in b["lines"] if ln["id"] == first["id"])
    assert voided["voided_at"] is not None and len(b["lines"]) == 2
    audit = db.execute(select(AuditLog).where(AuditLog.action == "basket.void_line")).scalar_one()
    assert audit.reason == "changed mind" and audit.actor_user_id == cashier.id
    # a voided line cannot be changed or voided again
    err(client.post(f"{url}/{first['id']}/void", json={}), 409, "line_voided")
    err(client.patch(f"{url}/{first['id']}", json={"quantity": 2}), 409, "line_voided")
    # the reason is optional
    second = next(ln for ln in b["lines"] if ln["id"] != first["id"])
    assert client.post(f"{url}/{second['id']}/void", json={}).status_code == 200


def _line(client, db, clock, store, price="10.00"):
    p = product(db, clock, store, "OVR", price)
    b = client.post("/api/baskets/current/lines", json={"product_id": str(p.id), "quantity": 2})
    return b.json()["lines"][0]


def test_override_within_limit_with_supervisor_approval(client, db, clock):
    store, _, _, cashier = setup(db, clock, client)
    sue = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    line = _line(client, db, clock, store)
    url = f"/api/baskets/current/lines/{line['id']}/override"
    body = {"unit_price_minor": 600, "reason": "damaged box"}
    r = client.post(url, json=body | {"approval": {"username": "sue", "pin": "4821"}})
    assert r.status_code == 200, r.text
    out = r.json()["lines"][0]
    assert (out["unit_price_minor"], out["original_price_minor"]) == (600, 1000)
    assert (out["amount_minor"], out["discount_minor"], out["price_source"]) == (
        1200,
        800,
        "override",
    )
    assert r.json()["totals"]["amount_minor"] == 1200
    row = db.execute(
        select(AuditLog).where(AuditLog.action == "basket.price_override")
    ).scalar_one()
    assert row.approved_by == sue.id and row.reason == "damaged box"
    assert row.before["unit_price_minor"] == 1000 and row.after["unit_price_minor"] == 600
    assert row.actor_user_id == cashier.id
    # the override is relative to the original, so raising the price is allowed
    r = client.post(
        url,
        json={"unit_price_minor": 1100, "reason": "x"}
        | {"approval": {"username": "sue", "pin": "4821"}},
    )
    assert r.status_code == 200 and r.json()["lines"][0]["amount_minor"] == 2200
    assert r.json()["lines"][0]["discount_minor"] == -200  # original amount 2000 - 2200


def test_override_over_limit_refused(client, db, clock):
    store, *_ = setup(db, clock, client)  # limit 5000 bp = 50%
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    line = _line(client, db, clock, store)
    url = f"/api/baskets/current/lines/{line['id']}/override"
    ok = {"approval": {"username": "sue", "pin": "4821"}, "reason": "r"}
    err(client.post(url, json=ok | {"unit_price_minor": 499}), 409, "override_over_limit")
    assert client.post(url, json=ok | {"unit_price_minor": 500}).status_code == 200
    err(client.post(url, json=ok | {"unit_price_minor": -1}), 422, "amount_invalid")
    err(client.post(url, json=ok | {"unit_price_minor": 2**53}), 422, "amount_invalid")
    err(
        client.post(url, json=ok | {"unit_price_minor": 500, "reason": "  "}), 422, "reason_invalid"
    )


def test_override_without_permission_requires_approval(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    line = _line(client, db, clock, store)
    url = f"/api/baskets/current/lines/{line['id']}/override"
    body = {"unit_price_minor": 900, "reason": "r"}
    err(client.post(url, json=body), 403, "approval_required")
    bad = body | {"approval": {"username": "sue", "pin": "0000"}}
    err(client.post(url, json=bad), 403, "approval_invalid")
    b = client.get("/api/baskets/current").json()
    assert b["lines"][0]["unit_price_minor"] == 1000


def test_void_basket_needs_approval_and_is_audited(client, db, clock):
    store, *_ = setup(db, clock, client)
    sue = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    product(db, clock, store, "A", "1.00", barcodes=[ean("628100000005")])
    scan(client, ean("628100000005"))
    err(
        client.post("/api/baskets/current/void", json={"reason": "abandoned"}),
        403,
        "approval_required",
    )
    r = client.post(
        "/api/baskets/current/void",
        json={"reason": "abandoned", "approval": {"username": "sue", "pin": "4821"}},
    )
    assert r.status_code == 204, r.text
    assert db.execute(select(Basket)).scalar_one().status == "voided"
    row = db.execute(select(AuditLog).where(AuditLog.action == "basket.void")).scalar_one()
    assert row.approved_by == sue.id and row.reason == "abandoned"
    assert client.get("/api/baskets/current").json() is None
    err(
        client.post(
            "/api/baskets/current/void",
            json={"reason": "again", "approval": {"username": "sue", "pin": "4821"}},
        ),
        404,
        "not_found",
    )


def test_suspend_expires_at_business_day_end(client, db, clock):
    store, till, *_ = setup(db, clock, client)  # Asia/Baghdad, cut-off 04:00
    err(client.post("/api/baskets/current/suspend"), 404, "not_found")
    p = product(db, clock, store, "A", "1.00")
    err_ = client.post("/api/baskets/current/lines", json={"product_id": str(p.id)})
    assert err_.status_code == 200
    r = client.post("/api/baskets/current/suspend")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "suspended"
    # 2026-12-18 13:00 local is business day 12-18, which ends 12-19 04:00 local = 01:00 UTC
    assert datetime.fromisoformat(r.json()["expires_at"]) == datetime(
        2026, 12, 19, 1, 0, tzinfo=UTC
    )
    basket = db.execute(select(Basket)).scalar_one()
    assert basket.till_id is None and basket.shift_id is None
    assert basket.suspended_at is not None and basket.suspended_by is not None
    assert db.execute(select(AuditLog).where(AuditLog.action == "basket.suspend")).scalar_one()
    assert client.get("/api/baskets/current").json() is None
    listed = client.get("/api/baskets/suspended").json()
    assert [b["id"] for b in listed] == [str(basket.id)]


def test_suspend_needs_a_live_line(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    line = client.post("/api/baskets/current/lines", json={"product_id": str(p.id)}).json()[
        "lines"
    ][0]
    client.post(f"/api/baskets/current/lines/{line['id']}/void", json={})
    err(client.post("/api/baskets/current/suspend"), 409, "basket_empty")


def test_resume_after_expiry_409(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(p.id)})
    bid = client.post("/api/baskets/current/suspend").json()["id"]
    basket = db.get(Basket, UUID(bid))
    assert basket.expires_at == datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
    basket.expires_at = clock.now()  # the instant of expiry itself counts as expired
    db.flush()
    assert client.get("/api/baskets/suspended").json() == []
    err(client.post(f"/api/baskets/{bid}/resume"), 409, "basket_expired")


def test_resume_on_another_till(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(p.id), "quantity": 3})
    bid = client.post("/api/baskets/current/suspend").json()["id"]
    other = second_till(db, clock, client, store)
    r = other.post(f"/api/baskets/{bid}/resume")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "open" and r.json()["expires_at"] is None
    assert r.json()["lines"][0]["quantity"] == 3
    assert other.get("/api/baskets/current").json()["id"] == bid
    basket = db.execute(select(Basket)).scalar_one()
    assert basket.till_id is not None and basket.shift_id is not None
    assert db.execute(select(AuditLog).where(AuditLog.action == "basket.resume")).scalar_one()
    # it is no longer there to take
    err(client.post(f"/api/baskets/{bid}/resume"), 409, "basket_taken")
    err(client.post("/api/baskets/00000000-0000-0000-0000-000000000000/resume"), 404, "not_found")


def test_resume_blocked_by_live_basket_but_replaces_empty_one(client, db, clock):
    store, *_ = setup(db, clock, client)
    a = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(a.id)})
    bid = client.post("/api/baskets/current/suspend").json()["id"]
    line = client.post("/api/baskets/current/lines", json={"product_id": str(a.id)}).json()[
        "lines"
    ][0]
    err(client.post(f"/api/baskets/{bid}/resume"), 409, "basket_open")
    client.post(f"/api/baskets/current/lines/{line['id']}/void", json={})  # now empty of live lines
    r = client.post(f"/api/baskets/{bid}/resume")
    assert r.status_code == 200 and r.json()["id"] == bid
    old = db.execute(select(Basket).where(Basket.id != bid)).scalar_one()
    assert old.status == "abandoned" and old.closed_at is not None  # M1: not a void
    assert not db.execute(select(AuditLog).where(AuditLog.action == "basket.void")).first()


def test_close_shift_refused_with_open_basket(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    line = client.post("/api/baskets/current/lines", json={"product_id": str(p.id)}).json()[
        "lines"
    ][0]
    close = {"counts": {"250": 400}}
    err(client.post("/api/shifts/current/close", json=close), 409, "basket_open")
    client.post(f"/api/baskets/current/lines/{line['id']}/void", json={})
    # only voided lines are left: the open basket no longer blocks
    assert client.post("/api/shifts/current/close", json=close).status_code == 200


def test_close_shift_allowed_after_suspend(client, db, clock):
    store, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(p.id)})
    client.post("/api/baskets/current/suspend")
    assert (
        client.post("/api/shifts/current/close", json={"counts": {"250": 400}}).status_code == 200
    )


def test_scan_requires_own_open_shift(client, db, clock):
    store = make_store(db, clock)
    till, token = make_till(db, clock, store)
    make_pin_user(db, clock, store, role_code="cashier", username="amal")
    make_pin_user(db, clock, store, role_code="cashier", username="bob")
    device(client, token)
    sign_in(client, "amal")
    code = ean("628100000006")
    product(db, clock, store, "A", "1.00", barcodes=[code])
    err(scan(client, code), 409, "no_shift")
    err(client.get("/api/baskets/current"), 409, "no_shift")
    open_shift_api(client)
    other = TestClient(client.app)
    device(other, token)
    sign_in(other, "bob")
    err(scan(other, code), 409, "shift_not_yours")
    assert scan(client, code).status_code == 200


def test_requires_till_session(client_as):
    c = client_as("manager")
    assert c.get("/api/baskets/current").status_code == 403
    assert c.get("/api/baskets/suspended").status_code == 403


def test_void_keeps_the_till_and_shift_it_happened_on(client, db, clock):
    store, till, *_ = setup(db, clock, client)
    p = product(db, clock, store, "A", "1.00")
    q = product(db, clock, store, "B", "2.00")
    url = "/api/baskets/current/lines"
    first = client.post(url, json={"product_id": str(p.id)}).json()["lines"][0]
    client.post(url, json={"product_id": str(q.id)})
    voided = client.post(f"{url}/{first['id']}/void", json={}).json()["lines"][0]
    shift1 = db.execute(select(Shift)).scalar_one()
    assert (voided["voided_till_id"], voided["voided_shift_id"]) == (str(till.id), str(shift1.id))
    bid = client.post("/api/baskets/current/suspend").json()["id"]
    other = second_till(db, clock, client, store)
    r = other.post(f"/api/baskets/{bid}/resume")
    assert r.status_code == 200, r.text
    lines = {ln["sku"]: ln for ln in r.json()["lines"]}
    assert lines["A"]["voided_till_id"] == str(till.id)
    assert lines["A"]["voided_shift_id"] == str(shift1.id)
    assert lines["B"]["voided_till_id"] is None and lines["B"]["voided_at"] is None
    assert db.get(Basket, UUID(bid)).till_id != till.id


def test_void_basket_stamps_live_lines(client, db, clock):
    store, till, *_ = setup(db, clock, client)
    sue = make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    p = product(db, clock, store, "A", "1.00")
    client.post("/api/baskets/current/lines", json={"product_id": str(p.id)})
    client.post(
        "/api/baskets/current/void",
        json={"reason": "x", "approval": {"username": "sue", "pin": "4821"}},
    )
    line = db.execute(select(BasketLine)).scalar_one()
    shift = db.execute(select(Shift)).scalar_one()
    assert line.voided_at is not None and line.voided_by is not None
    assert (line.voided_till_id, line.voided_shift_id) == (till.id, shift.id)
    assert line.void_approved_by == sue.id


def test_voided_with_basket_flag_only_set_by_basket_void(client, db, clock):
    store, *_ = setup(db, clock, client)
    make_pin_user(db, clock, store, role_code="supervisor", username="sue")
    a = product(db, clock, store, "A", "1.00")
    b2 = product(db, clock, store, "B", "2.00")
    url = "/api/baskets/current/lines"
    first = client.post(url, json={"product_id": str(a.id)}).json()["lines"][0]
    client.post(url, json={"product_id": str(b2.id)})
    assert client.post(f"{url}/{first['id']}/void", json={}).status_code == 200
    r = client.post(
        "/api/baskets/current/void",
        json={"reason": "x", "approval": {"username": "sue", "pin": "4821"}},
    )
    assert r.status_code == 204, r.text
    flags = {
        ln.sku: (ln.voided_at is not None, ln.voided_with_basket)
        for ln in db.scalars(select(BasketLine))
    }
    assert flags == {"A": (True, False), "B": (True, True)}


def test_registered_barcode_wins_over_a_scale_prefix(client, db, clock):
    """An in-store code that happens to start with a scale layout's prefix is still the
    product it is registered to: the exact barcode is looked up before any label decoding."""
    store, *_ = setup(db, clock, client)
    own = ean("210000000123")  # prefix 21 = the weight layout
    product(db, clock, store, "PACKED", "3.50", barcodes=(own,))
    r = scan(client, own)
    assert r.status_code == 200, r.text
    (line,) = live(r.json())
    assert (line["quantity"], line["unit_price_minor"], line["price_source"]) == (1, 350, "price")


def test_scale_label_still_decoded_when_no_barcode_matches(client, db, clock):
    store, *_ = setup(db, clock, client)
    product(db, clock, store, "HAM", "20.00", unit_type="weight", plu="77")
    r = scan(client, weight_label(77, 500))
    assert r.status_code == 200, r.text
    assert live(r.json())[0]["quantity"] == 500
