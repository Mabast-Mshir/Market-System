"""Gift cards: batches, activation and loads at the till, redemption as a tender, refunds to
the card, expiry, the ledger check and the Z report."""

import json
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from factories import assert_replay, make_product, make_store, make_user, sign_in, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session
from test_basket_promotions import promo
from test_customers import attach, enrol
from test_ops_jobs import RolledBackEngine
from test_returns import next_number, refund, staff
from test_sales import add, cash, complete, err, product, setup
from test_z_report import check_identity

from supermarket.audit.models import AuditLog
from supermarket.checkout import sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale, SalePayment
from supermarket.checkout.sale_service import ManualSaleBody, TenderBody
from supermarket.checkout.settings_models import DEFAULT_TENDERS
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    get_checkout_settings,
    update_checkout_settings,
)
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.customers.models import LoyaltyEntry
from supermarket.fiscal import active_module
from supermarket.ops import jobs
from supermarket.pricing import codes
from supermarket.reports.z_report import z_report
from supermarket.returns.models import Return
from supermarket.stock.models import StockMovement
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import (
    GiftCardBatch,
    SaleCardLoad,
    StoredValueAccount,
    StoredValueEntry,
)

GIFT_TENDER = {"code": "gift_card", "kind": "gift_card", "label": {"en": "Gift card", "ar": "هدية"}}
POINTS_TENDER = {"code": "points", "kind": "points", "label": {"en": "Points", "ar": "نقاط"}}
TENDERS = [*DEFAULT_TENDERS, GIFT_TENDER]
BATCHES = "/api/gift-cards/batches"
LOADS = "/api/baskets/current/card-loads"
LOOKUP = "/api/stored-value/lookup"
CARD_A, CARD_B, CARD_C = "GIFT-0000-AAAA", "GIFT-0000-BBBB", "GIFT-0000-CCCC"


@pytest.fixture(autouse=True)
def _drop_committed_misses(owner_engine):
    """Unknown-code misses are committed in their own transaction (R29), outside the test's
    rolled-back one: remove them afterwards."""
    yield
    with owner_engine.begin() as conn:
        conn.execute(text("delete from audit_log where action = 'stored_value.lookup_failed'"))


def gifted(db, clock, client, **settings):
    """A store with a gift card tender (minimum load 1.00, maximum balance 1000.00)."""
    settings.setdefault("tenders", TENDERS)
    return setup(db, clock, client, **settings)


def register(db, clock, store, cards=(CARD_A, CARD_B, CARD_C), name="Batch 1"):
    manager = make_user(db, clock, store, role_code="manager", username=f"m{uuid4().hex[:8]}")
    ctx = Ctx(
        session=db,
        clock=clock,
        actor=Actor(manager.id, manager.username, "backoffice"),
        store_id=store.id,
    )
    return stored_value.register_batch(ctx, name, list(cards))


def card(db, code):
    db.expire_all()
    return db.scalar(select(StoredValueAccount).where(StoredValueAccount.code == code.upper()))


def ledger(db, code):
    db.expire_all()
    return [
        (e.kind, e.amount_minor, e.balance_after)
        for e in db.scalars(
            select(StoredValueEntry)
            .where(StoredValueEntry.account_id == card(db, code).id)
            .order_by(StoredValueEntry.created_at, StoredValueEntry.id)
        )
    ]


def load(client, code, amount):
    return client.post(LOADS, json={"code": code, "amount_minor": amount})


def loaded(client, code, amount):
    r = load(client, code, amount)
    assert r.status_code == 200, r.text
    return r.json()


def gift(code, amount):
    return {"method": "gift_card", "amount_minor": amount, "code": code}


def sell_load(client, code, amount):
    """Sell a card with `amount` on it, paid in cash."""
    b = loaded(client, code, amount)
    r = complete(client, b, [cash(amount)])
    assert r.status_code == 201, r.text
    return r.json()


def sell(client, p, quantity, tenders):
    b = add(client, p, quantity)
    r = complete(client, b, tenders)
    assert r.status_code == 201, r.text
    return r.json()


def audit_text(db) -> str:
    db.expire_all()
    rows = db.scalars(select(AuditLog)).all()
    return json.dumps(
        [[r.action, r.entity_id, r.before, r.after, r.reason] for r in rows], ensure_ascii=False
    )


# ---- batches ----------------------------------------------------------------------------


def test_register_batch_refuses_duplicates_and_clashes(client, db, clock, client_as):
    store, _, _ = gifted(db, clock, client)
    manager = client_as("manager")

    def post(codes, name="Christmas"):
        return manager.post(BATCHES, json={"name": name, "codes": codes})

    for bad in ("SHORT1", "x" * 25, "ABCD 1234", "ABCD_1234", "٠١٢٣٤٥٦٧٨", "4111111111111111"):
        e = err(post(["GOODCODE1", bad]), 422, "code_invalid")
        assert e["details"] == {"index": 1}, bad
    e = err(post(["abcd-1234", "EFGH-5678", "ABCD-1234"]), 422, "code_duplicate")
    assert e["details"] == {"index": 2}
    err(post([]), 422, "batch_size_invalid")
    err(post([f"CARD{n:08d}" for n in range(5001)]), 422, "batch_size_invalid")
    err(post(["GOODCODE1"], name=" "), 422, "name_invalid")
    # already used anywhere: a product barcode (any GTIN form), a member card, another card
    make_product(db, clock, store, sku="MILK", barcodes=["4006381333931"])
    enrol(client, card_code="MEMBER01")
    e = err(post(["GOODCODE1", "04006381333931"]), 409, "code_in_use")
    assert e["details"] == {"index": 1, "kind": "product"}
    e = err(post(["member01"]), 409, "code_in_use")
    assert e["details"] == {"index": 0, "kind": "member_card"}
    assert db.scalar(select(StoredValueAccount.id)) is None  # every refusal wrote nothing

    r = post([" gift-0000-aaaa ", CARD_B, "giftcard22"])
    assert r.status_code == 201, r.text
    assert (r.json()["name"], r.json()["card_count"]) == ("Christmas", 3)
    a = card(db, CARD_A)
    assert (a.kind, a.status, a.balance_minor, a.issued_store_id) == (
        "gift_card",
        "inactive",
        0,
        store.id,
    )
    assert a.batch_id == UUID(r.json()["id"]) and a.activated_at is None
    assert stored_value.verify_stored_value_ledger(db.connection()) == []  # no entries yet
    e = err(post(["GOODCODE1", CARD_A.lower()]), 409, "code_in_use")
    assert e["details"] == {"index": 1, "kind": "stored_value"}
    row = db.scalar(select(AuditLog).where(AuditLog.action == "gift_cards.register"))
    assert row.after == {"batch_id": r.json()["id"], "name": "Christmas", "count": 3}
    # the other kinds see the gift card codes too
    assert codes.code_in_use(db, CARD_A.lower()) == "stored_value"
    assert codes.shop_codes_in_use(db, [CARD_B, "NOTUSED1"]) == {CARD_B: "stored_value"}
    e = err(
        client.post(
            "/api/till/customers",
            json={
                "name": "X",
                "card_code": "GIFTCARD22",
                "email_receipts": False,
                "marketing_consent": False,
            },
        ),
        409,
        "code_in_use",
    )
    assert e["details"] == {"kind": "stored_value"}
    # a text/CSV upload: one code per line, a header and blank lines skipped
    upload = "code\nGIFT-0001-0001\n\n gift-0001-0002 ,ignored\n"
    r = manager.post(
        f"{BATCHES}/upload",
        data={"name": "Easter"},
        files={"file": ("cards.csv", upload.encode(), "text/csv")},
    )
    assert r.status_code == 201, r.text
    assert r.json()["card_count"] == 2 and card(db, "GIFT-0001-0002").status == "inactive"
    # managers only
    assert client.post(BATCHES, json={"name": "x", "codes": ["GOODCODE9"]}).status_code == 403
    assert client_as("supervisor").post(BATCHES, json={"name": "x", "codes": []}).status_code == 403


# ---- loads ------------------------------------------------------------------------------


def test_sell_card_activates_on_completion_not_before(client, db, clock):
    store, till, _ = gifted(db, clock, client, gift_card_expiry_months=12)
    staff(db, clock, store)
    register(db, clock, store)
    b = loaded(client, CARD_A, 2500)
    (ld,) = b["card_loads"]
    assert (ld["code_masked"], ld["amount_minor"]) == ("•••• AAAA", 2500)
    assert b["lines"] == [] and b["totals"]["total_minor"] == 2500
    assert b["totals"]["goods_total_minor"] == 0 and b["totals"]["tax_minor"] == 0
    assert card(db, CARD_A).status == "inactive"  # nothing moves before the sale
    err(load(client, CARD_A, 1000), 409, "card_in_basket")
    # a voided basket never completes: the card stays inactive
    r = client.post(
        "/api/baskets/current/void",
        json={"reason": "changed mind", "approval": {"username": "sue", "pin": "4821"}},
    )
    assert r.status_code == 204, r.text
    a = card(db, CARD_A)
    assert (a.status, a.balance_minor, a.activated_at) == ("inactive", 0, None)
    assert db.scalar(select(StoredValueEntry.id)) is None
    # a voided load line does not count either
    b = loaded(client, CARD_A, 2500)
    r = client.post(f"{LOADS}/{b['card_loads'][0]['id']}/void")
    assert r.status_code == 200 and r.json()["card_loads"] == []
    assert r.json()["totals"]["total_minor"] == 0
    err(complete(client, r.json(), [cash(100)], expected=0), 422, "basket_empty")
    sale = sell_load(client, CARD_A, 2500)
    assert (sale["total_minor"], sale["card_loads_minor"], sale["amount_minor"]) == (2500, 2500, 0)
    assert sale["lines"] == [] and sale["tax_minor"] == 0
    a = card(db, CARD_A)
    assert (a.status, a.balance_minor, a.activated_at) == ("active", 2500, clock.now())
    assert a.expires_at == clock.now().replace(year=2027)  # 12 months
    assert ledger(db, CARD_A) == [("issued", 2500, 2500)]
    (row,) = db.scalars(select(SaleCardLoad).where(SaleCardLoad.sale_id == UUID(sale["id"])))
    assert (row.account_id, row.amount_minor) == (a.id, 2500)
    # a reload is a `loaded` entry and does not move the expiry date
    clock.advance(timedelta(minutes=1))
    sell_load(client, CARD_A, 1000)
    assert ledger(db, CARD_A)[-1] == ("loaded", 1000, 3500)
    assert card(db, CARD_A).expires_at == a.expires_at
    # limits: at least the minimum load, at most the maximum balance
    e = err(load(client, CARD_A, 99), 422, "load_invalid")
    assert e["details"] == {"min_load_minor": 100, "max_balance_minor": 100000}  # no balance
    err(load(client, CARD_A, 100000 - 3500 + 1), 422, "load_invalid")
    assert load(client, CARD_A, 100000 - 3500).status_code == 200
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(gift_card_max_balance_minor=50000)
    )
    b = client.get("/api/baskets/current").json()
    # the store lowered the maximum meanwhile: completion checks again under the lock
    e = err(complete(client, b, [cash(96500)]), 422, "load_invalid")
    assert e["details"]["max_balance_minor"] == 50000
    assert card(db, CARD_A).balance_minor == 3500  # the refused completion wrote nothing
    client.post(f"{LOADS}/{b['card_loads'][0]['id']}/void")
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(gift_card_reload=False)
    )
    err(load(client, CARD_A, 1000), 409, "reload_disabled")
    assert load(client, CARD_B, 1000).status_code == 200  # a first activation still works
    err(load(client, "NOSUCHCARD", 1000), 404, "stored_value_unknown")
    # scanning a gift card in the sell screen is never an item (R4)
    e = err(
        client.post("/api/baskets/current/scan", json={"code": CARD_C}), 409, "scanned_gift_card"
    )
    assert e["details"] == {"kind": "gift_card"}
    assert next_number(db, till) == 3  # only the two completed sales took a number


def test_load_is_not_taxed_and_earns_no_points(client, db, clock):
    store, _, _ = gifted(db, clock, client, tenders=[*TENDERS, POINTS_TENDER], loyalty_enabled=True)
    register(db, clock, store)
    p = product(db, clock, store, "OIL", "10.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000)  # 10.00 -> 9.00
    c = enrol(client, phone="07700900123")
    attach(client, c["id"])
    add(client, p, 1)
    b = loaded(client, CARD_A, 5000)
    totals = b["totals"]
    assert (totals["total_minor"], totals["goods_total_minor"]) == (5900, 900)
    assert totals["tax_minor"] == 117 and [x["amount_minor"] for x in totals["bands"]] == [900]
    assert b["discount_minor"] == 100  # promotions apply to the goods only
    r = complete(client, b, [cash(6000)])
    assert r.status_code == 201, r.text
    sale = r.json()
    assert (sale["total_minor"], sale["amount_minor"], sale["tax_minor"]) == (5900, 900, 117)
    assert (sale["card_loads_minor"], sale["change_minor"]) == (5000, 100)
    assert [ln["sku"] for ln in sale["lines"]] == ["OIL"]
    # points on the goods only: 9.00 -> 9 points
    earned = db.scalars(
        select(LoyaltyEntry.points).where(LoyaltyEntry.sale_id == UUID(sale["id"]))
    ).all()
    assert earned == [9]
    moves = db.scalars(
        select(StockMovement.quantity_delta).where(StockMovement.reference_type == "sale")
    ).all()
    assert moves == [-1]
    assert card(db, CARD_A).balance_minor == 5000


def test_pay_with_gift_card_reduces_balance(client, db, clock):
    store, till, _ = gifted(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "RICE", "30.00")
    sell_load(client, CARD_A, 5000)
    b = add(client, p, 2)
    err(complete(client, b, [{"method": "gift_card", "amount_minor": 2000}]), 422, "code_required")
    err(complete(client, b, [gift("NOSUCHCARD", 2000), cash(1000)]), 404, "stored_value_unknown")
    e = err(complete(client, b, [gift(CARD_A, 5001), cash(999)]), 409, "stored_value_insufficient")
    assert e["details"] == {"balance_minor": 5000}
    err(
        complete(client, b, [gift(CARD_A, 1000), gift(CARD_A.lower(), 1000), cash(1000)]),
        422,
        "tender_duplicate_card",
    )
    assert ledger(db, CARD_A) == [("issued", 5000, 5000)]
    clock.advance(timedelta(minutes=1))
    r = complete(client, b, [gift(CARD_A, 2000), cash(4000)])
    assert r.status_code == 201, r.text
    sale = r.json()
    a = card(db, CARD_A)
    assert (a.balance_minor, a.last_used_at) == (3000, clock.now())
    assert ledger(db, CARD_A)[-1] == ("redeemed", -2000, 3000)
    pay = db.scalar(
        select(SalePayment).where(
            SalePayment.sale_id == UUID(sale["id"]), SalePayment.method == "gift_card"
        )
    )
    assert (pay.amount_minor, pay.is_cash, pay.reference) == (2000, False, "•••• AAAA")
    assert pay.stored_value_account_id == a.id
    entry = db.scalar(select(StoredValueEntry).where(StoredValueEntry.kind == "redeemed"))
    assert entry.sale_id == UUID(sale["id"])
    # the receipt shows the masked code and what is left on the card, also when reprinted
    doc = client.get(f"/api/sales/{sale['id']}/receipt").json()
    gp = next(x for x in doc["payments"] if x["method"] == "gift_card")
    assert (gp["label"], gp["reference"], gp["balance_after"]) == ("Gift card", "•••• AAAA", 3000)
    assert next(x for x in doc["payments"] if x["method"] == "cash")["balance_after"] is None
    sell(client, p, 1, [gift(CARD_A, 3000)])
    again = active_module().sale_receipt(db, UUID(sale["id"]), copy=True)
    assert [x.balance_after for x in again.payments if x.method == "gift_card"] == [3000]
    first = db.scalar(select(Sale).where(Sale.card_loads_minor > 0))
    load_doc = active_module().sale_receipt(db, first.id, copy=False)
    assert [(x.code_masked, x.amount_minor, x.balance_after) for x in load_doc.card_loads] == [
        ("•••• AAAA", 5000, 5000)
    ]
    assert card(db, CARD_A).balance_minor == 0
    # the gift card tender is only for configured stores
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(tenders=DEFAULT_TENDERS)
    )
    b = add(client, p, 1)
    err(complete(client, b, [gift(CARD_A, 100), cash(2900)]), 422, "tender_unknown")
    assert next_number(db, till) == 4  # three sales; no refusal took a receipt number


def test_blocked_and_expired_refused(client, db, clock, client_as):
    store, till, _ = gifted(db, clock, client)
    register(db, clock, store)
    p = product(db, clock, store, "TEA", "5.00")
    sell_load(client, CARD_A, 2000)
    manager = client_as("manager")
    a = card(db, CARD_A)
    err(manager.post(f"/api/gift-cards/{a.id}/block", json={"reason": " "}), 422, "reason_invalid")
    r = manager.post(f"/api/gift-cards/{a.id}/block", json={"reason": "reported lost"})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["code_masked"]) == ("blocked", "•••• AAAA")
    err(
        manager.post(f"/api/gift-cards/{a.id}/block", json={"reason": "x"}),
        409,
        "stored_value_blocked",
    )
    assert client.post(f"/api/gift-cards/{a.id}/unblock", json={"reason": "x"}).status_code == 403
    row = db.scalar(select(AuditLog).where(AuditLog.action == "gift_cards.block"))
    assert (row.before, row.after, row.reason) == (
        {"status": "active", "code": "•••• AAAA"},
        {"status": "blocked"},
        "reported lost",
    )
    b = add(client, p, 1)
    err(complete(client, b, [gift(CARD_A, 500)]), 409, "stored_value_blocked")
    err(load(client, CARD_A, 500), 409, "stored_value_blocked")
    assert db.scalar(select(Sale.id).where(Sale.card_loads_minor == 0)) is None  # no goods sale
    r = manager.post(f"/api/gift-cards/{a.id}/unblock", json={"reason": "found"})
    assert r.json()["status"] == "active"
    err(
        manager.post(f"/api/gift-cards/{a.id}/unblock", json={"reason": "x"}),
        409,
        "stored_value_not_blocked",
    )
    # an unsold card is inactive: it cannot pay; blocked and unblocked it is still inactive
    err(complete(client, b, [gift(CARD_B, 500)]), 409, "stored_value_inactive")
    bid = card(db, CARD_B).id
    manager.post(f"/api/gift-cards/{bid}/block", json={"reason": "stolen batch"})
    assert (
        manager.post(f"/api/gift-cards/{bid}/unblock", json={"reason": "ok"}).json()["status"]
        == "inactive"
    )
    # past its expiry date a card neither pays nor takes a load
    db.execute(
        text("update stored_value_accounts set expires_at = :t where code = :c"),
        {"t": clock.now(), "c": CARD_A},
    )
    err(complete(client, b, [gift(CARD_A, 500)]), 409, "stored_value_expired")
    err(load(client, CARD_A, 500), 409, "stored_value_expired")
    assert len(db.scalars(select(Sale.id)).all()) == 1  # only the card's own sale
    assert db.get(Basket, UUID(b["id"])).status == "open"
    assert next_number(db, till) == 2


def test_card_load_cannot_be_paid_by_gift_card(client, db, clock):
    store, _, _ = gifted(db, clock, client, tenders=[*TENDERS, POINTS_TENDER], loyalty_enabled=True)
    register(db, clock, store)
    p = product(db, clock, store, "SOAP", "10.00")
    sell_load(client, CARD_A, 5000)
    add(client, p, 1)
    b = loaded(client, CARD_B, 2000)
    e = err(
        complete(client, b, [gift(CARD_A, 1500), cash(1500)]), 422, "stored_value_for_card_load"
    )
    assert e["details"] == {"goods_total_minor": 1000}
    # the card being loaded cannot pay for its own sale
    err(complete(client, b, [gift(CARD_B, 500), cash(2500)]), 422, "tender_duplicate_card")
    r = complete(client, b, [gift(CARD_A, 1000), cash(2000)])
    assert r.status_code == 201, r.text
    assert card(db, CARD_A).balance_minor == 4000 and card(db, CARD_B).balance_minor == 2000
    # a gift card can still pay the whole of a goods-only sale
    sell(client, p, 1, [gift(CARD_A, 1000)])
    assert card(db, CARD_A).balance_minor == 3000


def test_refund_to_gift_card_only_to_card_used(client, db, clock):
    store, till, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "5.00")
    sell_load(client, CARD_A, 1000)
    sell_load(client, CARD_B, 1000)
    cash_sale = sell(client, p, 1, [cash(500)])
    err(
        refund(client, cash_sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A),
        422,
        "method_not_allowed",
    )
    sale = sell(client, p, 2, [gift(CARD_A, 800), cash(200)])
    assert card(db, CARD_A).balance_minor == 200
    err(refund(client, sale, [(0, 1, "sellable")], method="gift_card"), 422, "code_required")
    err(
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_B),
        422,
        "card_not_in_sale",
    )
    err(
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code="NOSUCHCARD"),
        422,
        "card_not_in_sale",
    )
    # a blocked card takes no refund (the money would be stuck on it)
    set_status = text("update stored_value_accounts set status = :s where code = :c")
    db.execute(set_status, {"s": "blocked", "c": CARD_A})
    db.expire_all()
    err(
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A),
        409,
        "stored_value_blocked",
    )
    assert next_number(db, till) == 5  # the refused refund used no receipt number
    db.execute(set_status, {"s": "active", "c": CARD_A})
    r = refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A.lower())
    assert r.status_code == 201, r.text
    ret = db.get(Return, UUID(r.json()["id"]))
    assert (ret.method, ret.is_cash, ret.refund_minor, ret.reference) == (
        "gift_card",
        False,
        500,
        "•••• AAAA",
    )
    assert ledger(db, CARD_A)[-1] == ("refunded", 500, 700)
    entry = db.scalar(select(StoredValueEntry).where(StoredValueEntry.kind == "refunded"))
    assert entry.return_id == ret.id
    doc = client.get(f"/api/returns/{ret.id}/receipt").json()
    (pay,) = doc["payments"]
    assert (pay["reference"], pay["balance_after"]) == ("•••• AAAA", 700)
    # the existing per-method cap: 8.00 was paid by gift card, 5.00 is back already
    e = err(
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A),
        409,
        "refund_over_tender",
    )
    assert e["details"] == {"method": "gift_card", "available_minor": 300}
    r = refund(client, sale, [(0, 1, "sellable")])  # cash still works
    assert r.status_code == 201, r.text


def test_refund_of_a_free_line_to_a_gift_card_is_refused(client, db, clock):
    """Nothing was paid for it, so there is nothing to put back; cash (0.00) still works."""
    store, till, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    towel = product(db, clock, store, "TOWEL", "5.00")
    gum = product(db, clock, store, "GUM", "1.00")
    promo(db, clock, store, "percent_off", products=[gum], percent_bp=10000)
    sell_load(client, CARD_A, 1000)
    add(client, towel)
    sale = complete(client, add(client, gum), [gift(CARD_A, 500)]).json()
    assert [ln["amount_minor"] for ln in sale["lines"]] == [500, 0]
    err(
        refund(client, sale, [(1, 1, "sellable")], method="gift_card", code=CARD_A),
        422,
        "nothing_to_refund",
    )
    assert next_number(db, till) == 3  # no receipt number used
    assert ledger(db, CARD_A)[-1] == ("redeemed", -500, 500)
    r = refund(client, sale, [(1, 1, "sellable")])
    assert r.status_code == 201, r.text
    assert r.json()["refund_minor"] == 0
    # together with a paid line it is fine
    sale = complete(client, add(client, towel), [gift(CARD_A, 500)]).json()
    r = refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A)
    assert r.status_code == 201, r.text


def test_expiry_job_and_ledger_check(client, db, clock):
    store, _, _ = gifted(db, clock, client, gift_card_expiry_months=1)
    register(db, clock, store)
    sell_load(client, CARD_A, 1500)
    sell_load(client, CARD_B, 700)
    update_checkout_settings(
        system_ctx(db, clock, store.id), CheckoutSettingsPatch(gift_card_expiry_months=0)
    )
    sell_load(client, CARD_C, 300)  # never expires
    engine = RolledBackEngine(db.connection())
    assert jobs.job_stored_value_expiry(engine, clock) == {
        "expired_accounts": 0,
        "expired_minor": 0,
    }
    assert card(db, CARD_A).expires_at == clock.now().replace(year=2027, month=1)
    clock.set(card(db, CARD_A).expires_at)  # due at the exact moment
    assert jobs.job_stored_value_expiry(engine, clock) == {
        "expired_accounts": 2,
        "expired_minor": 2200,
    }
    assert ledger(db, CARD_A) == [("issued", 1500, 1500), ("expired", -1500, 0)]
    assert card(db, CARD_C).balance_minor == 300
    assert jobs.job_stored_value_expiry(engine, clock)["expired_accounts"] == 0  # idempotent
    spec = jobs.JOB_SCHEDULE["stored_value_expiry"]
    assert (spec.cron, spec.stale_after) == ({"hour": 1, "minute": 45}, timedelta(hours=36))
    # the ledger check: Σ entries = balance, for every card
    assert stored_value.verify_stored_value_ledger(db.connection()) == []
    assert jobs.job_verify_ledger(engine)["stored_value_mismatches"] == 0
    db.execute(
        text("update stored_value_accounts set balance_minor = 5 where code = :c"), {"c": CARD_C}
    )
    assert stored_value.verify_stored_value_ledger(db.connection()) == [
        stored_value.StoredValueMismatch(card(db, CARD_C).id, 5, 300)
    ]
    with pytest.raises(RuntimeError, match="1 card balance"):
        jobs.job_verify_ledger(engine)


def test_z_identity_holds_with_loads(client, db, clock):
    store, till, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    p = product(db, clock, store, "JAM", "2.50")
    add(client, p, 2)
    b = loaded(client, CARD_A, 1000)
    assert complete(client, b, [cash(1500)]).status_code == 201  # 5.00 goods + 10.00 load
    sell_load(client, CARD_B, 500)
    sale = sell(client, p, 2, [gift(CARD_A, 400), cash(100)])
    r = refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A)
    assert r.status_code == 201, r.text
    for till_id in (None, till.id):
        report = z_report(db, store.id, date(2026, 12, 18), till_id)
        check_identity(report)
        assert (report.sales.total_minor, report.sales.card_loads_minor) == (2500, 1500)
        assert report.sales.goods_total_minor == 1000
        assert report.sales.amount_minor == 1000  # prices include tax: amount = goods
        assert report.stored_value.model_dump() == {
            "gift_cards_activated": 2,
            "loads_minor": 1500,
            "redeemed_by_kind": {"gift_card": 400, "store_credit": 0},
            "refunded_to_cards_minor": 250,
            "store_credit_issued_minor": 0,
        }
        by = {t.method: t for t in report.tenders}
        assert (by["gift_card"].sales_minor, by["gift_card"].refunds_minor) == (400, 250)
        assert by["cash"].sales_minor == 1500 + 500 + 100
        assert sum(b.amount_minor for b in report.tax_bands) == 1000 - 250


def test_codes_never_in_audit_in_clear(client, db, clock, client_as):
    store, _, _ = gifted(db, clock, client)
    staff(db, clock, store)
    manager = client_as("manager")
    r = manager.post(BATCHES, json={"name": "Codes", "codes": [CARD_A, CARD_B]})
    assert r.status_code == 201
    p = product(db, clock, store, "PEN", "3.00")
    first = sell_load(client, CARD_A, 1000)
    b = loaded(client, CARD_B, 1000)
    client.post(f"{LOADS}/{b['card_loads'][0]['id']}/void")
    sale = sell(client, p, 2, [gift(CARD_A, 600)])
    assert (
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A).status_code
        == 201
    )
    a = card(db, CARD_A)
    manager.post(f"/api/gift-cards/{a.id}/block", json={"reason": "lost"})
    manager.post(f"/api/gift-cards/{a.id}/unblock", json={"reason": "found"})
    r = manager.post(
        f"/api/gift-cards/{a.id}/adjust",
        json={"amount_minor": -100, "reason": "typo", "idempotency_key": str(uuid4())},
    )
    assert r.status_code == 201, r.text
    client.post(LOOKUP, json={"code": CARD_A})
    client.post(LOOKUP, json={"code": "GIFT-9999-ZZZZ"})  # a miss is recorded, not its code
    logged = audit_text(db)
    for code in (CARD_A, CARD_B, "GIFT-9999-ZZZZ"):
        for form in (code, code.lower(), code.replace("-", "")):
            assert form not in logged, form
    assert "•••• AAAA" in logged and "•••• BBBB" in logged
    actions = {row.action for row in db.scalars(select(AuditLog))}
    assert {
        "gift_cards.register",
        "basket.card_load",
        "basket.card_load_void",
        "sale.complete",
        "refund.issue",
        "gift_cards.block",
        "gift_cards.unblock",
        "gift_cards.adjust",
        "stored_value.lookup_failed",
    } <= actions
    # of three sales, the first one: the card's
    done = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "sale.complete", AuditLog.entity_id == str(first["id"])
        )
    )
    assert done.after["card_loads"] == [{"code": "•••• AAAA", "amount_minor": 1000}]


def test_lookup_is_post_and_masked(client, db, clock, client_as):
    store, _, _ = gifted(db, clock, client)
    register(db, clock, store)
    sell_load(client, CARD_A, 1234)
    assert client.get(LOOKUP, params={"code": CARD_A}).status_code == 405
    r = client.post(LOOKUP, json={"code": CARD_A.lower()})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out == {
        "id": str(card(db, CARD_A).id),
        "kind": "gift_card",
        "status": "active",
        "balance_minor": 1234,
        "expires_at": None,
        "code_masked": "•••• AAAA",
    }
    assert CARD_A not in r.text
    assert client_as("manager").post(LOOKUP, json={"code": CARD_B}).json()["status"] == "inactive"
    assert client_as("stock_clerk").post(LOOKUP, json={"code": CARD_A}).status_code == 403
    # guessing codes: after 10 misses in 10 minutes every lookup is refused for a while
    for n in range(10):
        err(client.post(LOOKUP, json={"code": f"GUESS{n:05d}"}), 404, "stored_value_unknown")
    err(client.post(LOOKUP, json={"code": CARD_A}), 429, "lookup_throttled")
    err(client.post(LOOKUP, json={"code": "GUESS99999"}), 429, "lookup_throttled")
    assert client_as("manager").post(LOOKUP, json={"code": CARD_A}).status_code == 200  # per user
    clock.advance(timedelta(minutes=10, seconds=1))
    sign_in(client, "amal")
    assert client.post(LOOKUP, json={"code": CARD_A}).status_code == 200


# ---- adjust, idempotency, manual sales, settings, privileges --------------------------


def test_adjust_balance_is_idempotent_and_never_negative(client, db, clock, client_as):
    store, _, _ = gifted(db, clock, client)
    register(db, clock, store)
    sell_load(client, CARD_A, 1000)
    manager = client_as("manager")
    a = card(db, CARD_A)
    url = f"/api/gift-cards/{a.id}/adjust"

    def adj(amount, reason="typo", key=None):
        body = {"amount_minor": amount, "reason": reason, "idempotency_key": str(key or uuid4())}
        return manager.post(url, json=body)

    err(adj(0), 422, "amount_invalid")
    assert adj(True).status_code == 422  # StrictInt: a bool is not an amount
    assert manager.post(url, json={"amount_minor": 5, "reason": "x"}).status_code == 422
    err(adj(5, " "), 422, "reason_invalid")
    err(adj(5, "4111 1111 1111 1111"), 422, "card_number")
    e = err(adj(-1001), 409, "stored_value_insufficient")
    assert e["details"] == {"balance_minor": 1000}
    err(
        manager.post(
            f"/api/gift-cards/{card(db, CARD_B).id}/adjust",
            json={"amount_minor": 5, "reason": "x", "idempotency_key": str(uuid4())},
        ),
        409,
        "stored_value_inactive",
    )
    key = uuid4()
    r = adj(-250, key=key)
    assert r.status_code == 201, r.text
    assert (r.json()["kind"], r.json()["amount_minor"], r.json()["balance_after"]) == (
        "adjusted",
        -250,
        750,
    )
    again = adj(-250, " typo ", key=key)
    assert again.status_code == 200
    assert_replay(again.json(), r.json())
    err(adj(-251, key=key), 409, "idempotency_conflict")
    err(adj(-250, "another", key=key), 409, "idempotency_conflict")
    err(
        manager.post(
            f"/api/gift-cards/{card(db, CARD_C).id}/adjust",
            json={"amount_minor": -250, "reason": "typo", "idempotency_key": str(key)},
        ),
        409,
        "idempotency_conflict",
    )
    assert ledger(db, CARD_A) == [("issued", 1000, 1000), ("adjusted", -250, 750)]
    entry = db.scalar(select(StoredValueEntry).where(StoredValueEntry.kind == "adjusted"))
    assert entry.created_by is not None and entry.reason == "typo"
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "gift_cards.adjust")).all()
    assert len(rows) == 1
    assert (rows[0].before, rows[0].after) == (
        {"balance_minor": 1000, "code": "•••• AAAA"},
        {"balance_minor": 750, "amount_minor": -250},
    )
    assert (
        client.post(
            url, json={"amount_minor": 5, "reason": "x", "idempotency_key": str(uuid4())}
        ).status_code
        == 403
    )


def test_replayed_sale_and_refund_write_no_second_entries(client, db, clock):
    store, _, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "3.00")
    key = uuid4()
    b = loaded(client, CARD_A, 1000)
    first = complete(client, b, [cash(1000)], key=key)
    assert first.status_code == 201, first.text
    again = complete(client, b, [cash(1000)], key=key, expected=1000)
    assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
    b = add(client, p, 2)
    skey = uuid4()
    sale = complete(client, b, [gift(CARD_A, 600)], key=skey)
    assert sale.status_code == 201, sale.text
    assert complete(client, b, [gift(CARD_A, 600)], key=skey, expected=600).status_code == 200
    rkey = uuid4()
    r1 = refund(
        client, sale.json(), [(0, 1, "sellable")], method="gift_card", code=CARD_A, key=rkey
    )
    r2 = refund(
        client, sale.json(), [(0, 1, "sellable")], method="gift_card", code=CARD_A, key=rkey
    )
    assert r1.status_code == 201 and (r2.status_code, r2.json()["id"]) == (200, r1.json()["id"])
    assert [k for k, *_ in ledger(db, CARD_A)] == ["issued", "redeemed", "refunded"]
    assert card(db, CARD_A).balance_minor == 700
    assert len(db.scalars(select(SaleCardLoad)).all()) == 1


def test_a_key_sent_again_with_another_card_is_a_conflict_and_no_code_is_kept(client, db, clock):
    """The card is part of what is compared, by the part of its code that receipts show."""
    store, _, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    p = product(db, clock, store, "TOWEL", "3.00")
    for code in (CARD_A, CARD_B):
        assert complete(client, loaded(client, code, 1000), [cash(1000)]).status_code == 201
    b, key = add(client, p, 2), uuid4()
    sale = complete(client, b, [gift(CARD_A, 300), gift(CARD_B, 300)], key=key)
    assert sale.status_code == 201, sale.text
    typed = [gift(CARD_B, 300), gift(f" {CARD_A.lower()} ", 300)]
    assert complete(client, b, typed, key=key, expected=600).status_code == 200
    other = [gift(CARD_A, 400), gift(CARD_B, 200)]
    err(complete(client, b, other, key=key, expected=600), 409, "idempotency_conflict")
    rkey, lines = uuid4(), [(0, 1, "sellable")]
    how = {"method": "gift_card", "key": rkey}
    assert refund(client, sale.json(), lines, code=CARD_A, **how).status_code == 201
    assert refund(client, sale.json(), lines, code=CARD_A, **how).status_code == 200
    err(refund(client, sale.json(), lines, code=CARD_B, **how), 409, "idempotency_conflict")


def test_manual_sale_refuses_gift_card(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    update_checkout_settings(ctx, CheckoutSettingsPatch(tenders=TENDERS))
    register(db, clock, store)
    p = make_product(db, clock, store, sku="TEA")
    body = ManualSaleBody(
        idempotency_key=uuid4(),
        occurred_at=clock.now(),
        lines=[{"product_id": p.id, "quantity": 1, "unit_price_minor": 100}],
        tenders=[TenderBody(method="gift_card", amount_minor=100, code=CARD_A)],
        note="paper slip 12",
    )
    with pytest.raises(ValidationFailed) as e:
        sale_service.create_manual_sale(ctx, body)
    assert e.value.code == "method_not_allowed"  # R7: no stored value on manual sales


def test_gift_card_settings_validated(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    cfg = get_checkout_settings(db, store.id)
    assert (cfg.gift_card_min_load_minor, cfg.gift_card_max_balance_minor) == (100, 100000)
    assert (cfg.gift_card_reload, cfg.gift_card_expiry_months) == (True, 0)
    kwd = get_checkout_settings(db, make_store(db, clock, code="KWD", currency_exponent=3).id)
    assert (kwd.gift_card_min_load_minor, kwd.gift_card_max_balance_minor) == (1000, 1000000)
    for bad, code in (
        ({"gift_card_min_load_minor": 0}, "gift_card_limit_invalid"),
        ({"gift_card_max_balance_minor": 2**53}, "gift_card_limit_invalid"),
        ({"gift_card_min_load_minor": 100001}, "gift_card_limit_invalid"),  # over the maximum
        ({"gift_card_expiry_months": -1}, "gift_card_expiry_invalid"),
        ({"gift_card_expiry_months": 121}, "gift_card_expiry_invalid"),
    ):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(**bad))
        assert e.value.code == code, bad
    for tenders in (
        [*TENDERS, {**GIFT_TENDER, "code": "gift_card2"}],
        [*DEFAULT_TENDERS, {**GIFT_TENDER, "code": "voucher"}],
        [*DEFAULT_TENDERS, {**GIFT_TENDER, "kind": "recorded"}],
        [*DEFAULT_TENDERS, {**GIFT_TENDER, "requires_reference": True}],
    ):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(tenders=tenders))
        assert e.value.code == "tender_gift_card_invalid", tenders
    row = update_checkout_settings(
        ctx,
        CheckoutSettingsPatch(tenders=TENDERS, gift_card_reload=False, gift_card_expiry_months=24),
    )
    assert (row.gift_card_reload, row.gift_card_expiry_months) == (False, 24)
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text("update checkout_settings set gift_card_min_load_minor = 10000000"))


def test_customer_export_lists_cards_masked(client, db, clock, client_as):
    store, _, _ = gifted(db, clock, client)
    register(db, clock, store)
    sell_load(client, CARD_A, 800)
    c = enrol(client, phone="07700900123")
    db.execute(
        text("update stored_value_accounts set customer_id = :c where code = :k"),
        {"c": c["id"], "k": CARD_A},
    )
    data = client_as("manager").post(f"/api/customers/{c['id']}/export").json()
    (acct,) = data["stored_value_accounts"]
    assert (acct["code_masked"], acct["balance_minor"], acct["status"]) == (
        "•••• AAAA",
        800,
        "active",
    )
    assert CARD_A not in json.dumps(data)


@pytest.mark.parametrize(
    "table",
    ["stored_value_entries", "stored_value_accounts", "sale_card_loads", "gift_card_batches"],
)
@pytest.mark.parametrize("verb", ["delete from {t}", "truncate {t}"])
def test_stored_value_tables_cannot_be_deleted_by_sm_app(db, table, verb):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(verb.format(t=table)))


@pytest.mark.parametrize(
    "sql",
    [
        "update stored_value_entries set amount_minor = amount_minor",
        "update stored_value_accounts set code = code",
        "update stored_value_accounts set kind = kind",
        "update sale_card_loads set amount_minor = amount_minor",
        "update basket_card_loads set amount_minor = amount_minor",
        "update gift_card_batches set name = name",
    ],
)
def test_stored_value_rows_are_insert_only_where_they_must_be(db, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def test_inactive_card_cannot_hold_money(db, clock):
    store = make_store(db, clock)
    register(db, clock, store)
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                text("update stored_value_accounts set balance_minor = 5 where code = :c"),
                {"c": CARD_A},
            )
    assert db.scalar(select(GiftCardBatch.card_count)) == 3


def test_one_limit_for_every_code_entry_point(client, db, clock):
    """R29: unknown codes at the lookup, a card load, a gift card tender and a refund to a card
    all count toward one limit, checked before the code is looked at, and each miss is kept
    although its request fails."""
    store, till, _ = gifted(db, clock, client)
    staff(db, clock, store)
    register(db, clock, store)
    p = product(db, clock, store, "SALT", "2.00")
    sell_load(client, CARD_A, 1000)
    sale = sell(client, p, 2, [gift(CARD_A, 400)])
    for n in range(4):
        err(load(client, f"GUESS{n:05d}", 0), 404, "stored_value_unknown")
    assert client.get("/api/baskets/current").json() is None  # a load miss opened no basket
    b = add(client, p, 1)
    for n in range(4, 8):
        err(complete(client, b, [gift(f"GUESS{n:05d}", 200)]), 404, "stored_value_unknown")
    for n in range(8, 10):
        err(
            refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=f"GUESS{n:05d}"),
            422,
            "card_not_in_sale",
        )
    misses = db.scalars(
        select(AuditLog).where(AuditLog.action == "stored_value.lookup_failed")
    ).all()
    assert len(misses) == 10 and "GUESS" not in audit_text(db)
    # now every entry point refuses, even for a good code
    err(client.post(LOOKUP, json={"code": CARD_A}), 429, "lookup_throttled")
    err(load(client, CARD_A, 500), 429, "lookup_throttled")
    err(complete(client, b, [gift(CARD_A, 200)]), 429, "lookup_throttled")
    err(
        refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A),
        429,
        "lookup_throttled",
    )
    current = client.get("/api/baskets/current").json()
    assert current["card_loads"] == [] and len(current["lines"]) == 1
    assert card(db, CARD_A).balance_minor == 600 and next_number(db, till) == 3
    # cash still works, and the limit lifts after the window
    assert complete(client, b, [cash(200)]).status_code == 201
    clock.advance(timedelta(minutes=10, seconds=1))
    sign_in(client, "amal")
    assert client.post(LOOKUP, json={"code": CARD_A}).status_code == 200


def test_miss_is_recorded_in_its_own_transaction(app_engine, owner_engine, clock):
    """A miss survives the failed request's rollback (production sessions roll back on any
    error): it is committed on its own connection."""
    with Session(app_engine) as s:
        user_id = uuid4()
        ctx = Ctx(session=s, clock=clock, actor=Actor(user_id, "probe", "till"), store_id=None)
        assert stored_value.find_or_miss(ctx, "NOSUCHCARD1") is None
        s.rollback()
    with Session(app_engine) as s:
        ctx = Ctx(session=s, clock=clock, actor=Actor(user_id, "probe", "till"), store_id=None)
        assert stored_value.lookup_failures(ctx) == 1


def test_card_history_newest_first_and_paged(client, db, clock, client_as, monkeypatch):
    store, _, _ = gifted(db, clock, client)
    register(db, clock, store)
    sell_load(client, CARD_A, 2000)
    clock.advance(timedelta(minutes=1))
    manager = client_as("manager")
    a = card(db, CARD_A)
    r = manager.post(
        f"/api/gift-cards/{a.id}/adjust",
        json={"idempotency_key": str(uuid4()), "amount_minor": -500, "reason": "till error"},
    )
    assert r.status_code == 201, r.text
    url = f"/api/gift-cards/{a.id}/entries"
    monkeypatch.setattr(stored_value, "ENTRY_PAGE_SIZE", 1)
    first = manager.get(url).json()
    assert [(e["kind"], e["amount_minor"], e["balance_after"]) for e in first["entries"]] == [
        ("adjusted", -500, 1500)
    ]
    assert first["entries"][0]["reason"] == "till error"
    second = manager.get(url, params={"cursor": first["next_cursor"]}).json()
    assert [(e["kind"], e["amount_minor"]) for e in second["entries"]] == [("issued", 2000)]
    assert second["next_cursor"] is None
    assert CARD_A not in str(first) + str(second)
    assert client.get(url).status_code == 403  # a cashier's till session
    err(manager.get(f"/api/gift-cards/{uuid4()}/entries"), 404, "stored_value_unknown")
