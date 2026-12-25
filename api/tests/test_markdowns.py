"""Markdown stickers: reduced-to-clear labels that sell once at a reduced price."""

import json
import threading
from datetime import date, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import API_DIR
from factories import (
    assert_purged,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    make_user,
    purge_store,
    set_price,
    system_ctx,
)
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from test_basket_promotions import promo
from test_returns import refund, staff
from test_sales import add, cash, complete, err, product, setup
from test_schema_checks import _scratch_db

from supermarket.audit.models import AuditLog
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.barcodes import gtin_check_digit
from supermarket.checkout import basket_service, sale_service
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale, SaleLine
from supermarket.checkout.sale_service import TenderBody
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    get_checkout_settings,
    update_checkout_settings,
)
from supermarket.checkout.tills_models import TillCounter
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import Conflict, DomainError, ValidationFailed
from supermarket.pricing import codes
from supermarket.pricing import markdown_service as markdowns
from supermarket.pricing.markdown_models import Markdown, MarkdownLabel
from supermarket.shifts.service import open_shift
from supermarket.stock.models import StockMovement

SUE = {"username": "sue", "pin": "4821"}


def clerk_ctx(db, clock, store, *, permissions=("markdowns.create",)):
    user = make_user(db, clock, store, role_code="stock_clerk")
    return Ctx(
        session=db,
        clock=clock,
        actor=Actor(user.id, user.username, "backoffice"),
        store_id=store.id,
        permissions=frozenset(permissions),
    )


def sticker(db, clock, store, p, price, *, count=1, grams=None, reason="near date", **kw):
    """A markdown created through the service by a stock clerk; returns (markdown, codes)."""
    ctx = clerk_ctx(db, clock, store, **kw)
    md, _ = markdowns.create_markdown(
        ctx,
        markdowns.MarkdownIn(
            product_id=p.id,
            price=price,
            quantity_grams=grams,
            use_by=date(2026, 12, 19),
            reason=reason,
            label_count=count,
            idempotency_key=uuid4(),
        ),
    )
    labels = db.scalars(
        select(MarkdownLabel).where(MarkdownLabel.markdown_id == md.id).order_by(MarkdownLabel.code)
    ).all()
    return md, [lb.code for lb in labels]


def make(client, body):
    """Asks for stickers, each time under a new key unless the body has one."""
    return client.post("/api/markdowns", json={"idempotency_key": str(uuid4())} | body)


def scan(client, code):
    return client.post("/api/baskets/current/scan", json={"code": code})


def ok_scan(client, code):
    r = scan(client, code)
    assert r.status_code == 200, r.text
    return r.json()


def label_of(db, code):
    db.expire_all()
    return db.scalar(select(MarkdownLabel).where(MarkdownLabel.code == code))


def test_create_generates_valid_ean13_codes_with_prefix(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "YOGHURT", "2.00")
    clerk = client_as("stock_clerk")
    body = {
        "product_id": str(p.id),
        "price": "1.20",
        "use_by": "2026-12-19",
        "reason": "short date",
        "label_count": 3,
    }
    r = make(clerk, body)
    assert r.status_code == 201, r.text
    md = r.json()
    assert (md["original_minor"], md["price_minor"], md["label_count"]) == (200, 120, 3)
    assert md["unit_type"] == "each" and md["quantity_grams"] is None
    assert md["unsold"] == 3 and md["sold"] == 0 and md["voided"] == 0
    assert "codes" not in md  # codes are never listed; only the print data carries them
    # The print data carries the store's sticker size: a stock clerk cannot read the settings.
    get_checkout_settings(db, store.id).markdown_label_size = "40x30"
    db.commit()
    r = clerk.post(f"/api/markdowns/{md['id']}/labels")
    assert r.status_code == 200, r.text
    assert r.json()["label_size"] == "40x30"
    labels = r.json()["labels"]
    assert len(labels) == 3
    found = [lb["code"] for lb in labels]
    assert len(set(found)) == 3
    for code in found:
        assert len(code) == 13 and code.isdigit() and code.startswith("29")
        assert gtin_check_digit(code[:-1]) == int(code[-1])
    assert labels[0] | {"code": None} == {
        "code": None,
        "name": {"en": "Product YOGHURT"},
        "original_minor": 200,
        "price_minor": 120,
        "use_by": "2026-12-19",
        "quantity_grams": None,
    }
    listed = clerk.get("/api/markdowns").json()
    assert [m["id"] for m in listed["items"]] == [md["id"]]
    actions = db.scalars(select(AuditLog.action).where(AuditLog.entity_id == md["id"])).all()
    assert sorted(actions) == ["markdown.create", "markdown.print"]
    for row in db.scalars(select(AuditLog).where(AuditLog.entity_id == md["id"])):
        assert not any(code in str(row.after) for code in found)  # no codes in audit rows
    # A cashier cannot create markdowns; a missing price is refused.
    err(make(client_as("cashier"), body), 403, "forbidden")
    unpriced = make_product(db, clock, store, sku="NOPRICE")
    err(make(clerk, body | {"product_id": str(unpriced.id)}), 409, "no_price")
    err(make(clerk, body | {"label_count": 201}), 422, "label_count_invalid")
    err(make(clerk, body | {"reason": " "}), 422, "reason_invalid")
    card_reason = body | {"reason": "card 4111 1111 1111 1111"}
    err(make(clerk, card_reason), 422, "card_number")


def test_reduction_over_limit_needs_prices_edit(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "BREAD", "10.00")
    body = {"product_id": str(p.id), "price": "0.50", "reason": "end of day", "label_count": 1}
    e = err(make(client_as("stock_clerk"), body), 403, "markdown_over_limit")
    assert e["details"] == {"max_bp": 9000}
    manager = client_as("manager")  # holds prices.edit
    assert make(manager, body).status_code == 201
    # exactly at the limit (90 % off) is allowed without prices.edit
    at_limit = body | {"price": "1.00"}
    assert make(client_as("stock_clerk"), at_limit).status_code == 201
    not_lower = body | {"price": "10.00"}
    err(make(manager, not_lower), 422, "markdown_not_lower")
    err(make(manager, body | {"price": "1.234"}), 422, "invalid_amount")


def test_scan_sticker_sells_at_reduced_price_without_promotions(client, db, clock):
    store, till, _ = setup(db, clock, client)
    p = product(db, clock, store, "CAKE", "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000)
    md, (code,) = sticker(db, clock, store, p, "1.20")
    add(client, p, 1)  # a shelf-priced unit takes the 10 %
    b = ok_scan(client, code)
    shelf, marked = b["lines"]
    assert shelf["net_minor"] == 180 and shelf["promotion_discount_minor"] == 20
    assert marked["price_source"] == "markdown"
    assert marked["markdown_label_id"] == str(label_of(db, code).id)
    assert (marked["quantity"], marked["unit_price_minor"], marked["amount_minor"]) == (1, 120, 120)
    assert marked["original_price_minor"] == 200 and marked["discount_minor"] == 80
    assert marked["promotion_discount_minor"] == 0 and marked["applications"] == []
    assert b["totals"]["total_minor"] == 300
    r = complete(client, b, [cash(300)])
    assert r.status_code == 201, r.text
    sale = r.json()
    sold = next(ln for ln in sale["lines"] if ln["price_source"] == "markdown")
    assert (sold["amount_minor"], sold["discount_minor"]) == (120, 80)
    label = label_of(db, code)
    assert str(label.sold_sale_id) == sale["id"] and label.sold_at == clock.now()
    err(scan(client, code), 409, "markdown_used")
    assert client.get("/api/baskets/current").json() is None  # the refusal made no basket


def test_weight_sticker_line(client, db, clock):
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    cheese = product(db, clock, store, "CHEESE", "10.00", unit_type="weight")
    bread = product(db, clock, store, "LOAF", "3.00")
    ctx = clerk_ctx(db, clock, store)
    base = {
        "product_id": cheese.id,
        "price": "2.00",
        "reason": "dry edge",
        "label_count": 1,
        "idempotency_key": uuid4(),
    }
    with pytest.raises(ValidationFailed) as e:
        markdowns.create_markdown(ctx, markdowns.MarkdownIn(**base))
    assert e.value.code == "weight_required"
    for grams in (0, 100_001):
        with pytest.raises(ValidationFailed) as e:
            markdowns.create_markdown(ctx, markdowns.MarkdownIn(**base, quantity_grams=grams))
        assert e.value.code == "weight_required"
    with pytest.raises(ValidationFailed) as e:
        markdowns.create_markdown(
            ctx, markdowns.MarkdownIn(**base | {"product_id": bread.id}, quantity_grams=300)
        )
    assert e.value.code == "quantity_invalid"
    md, (code,) = sticker(db, clock, store, cheese, "2.00", grams=350)
    assert (md.original_minor, md.price_minor, md.quantity_grams) == (350, 200, 350)
    b = ok_scan(client, code)
    (line,) = b["lines"]
    assert line["price_source"] == "markdown" and line["unit_type"] == "weight"
    assert (line["quantity"], line["amount_minor"]) == (350, 200)
    assert line["unit_price_minor"] == 571  # 200 * 1000 / 350 = 571.43 per kg
    assert line["original_price_minor"] == 1000 and line["discount_minor"] == 150
    url = f"/api/baskets/current/lines/{line['id']}"
    err(client.patch(url, json={"quantity": 400}), 409, "label_priced")
    override = {"unit_price_minor": 100, "reason": "r", "approval": SUE}
    err(client.post(f"{url}/override", json=override), 409, "label_priced")


def _world(app_engine, clock, code):
    """A committed store with two tills, each with an open shift, and one sticker."""
    with Session(app_engine) as setup_session:
        store = make_store(setup_session, clock, code=code)
        update_checkout_settings(
            system_ctx(setup_session, clock, store.id), CheckoutSettingsPatch(denominations=[100])
        )
        p = make_product(setup_session, clock, store, sku=f"{code}-A")
        set_price(setup_session, clock, store, p, "2.00")
        _, (sticker_code,) = sticker(setup_session, clock, store, p, "1.00")
        who = []
        for i in range(2):
            till, _ = make_till(setup_session, clock, store, code=f"T{i + 1}")
            user = make_pin_user(
                setup_session, clock, store, role_code="cashier", username=f"m{code}{i}"
            )
            who.append((till.id, user.id, user.username))
        setup_session.commit()

        def ctx_for(session, i):
            till_id, user_id, name = who[i]
            return Ctx(
                session=session,
                clock=clock,
                actor=Actor(user_id, name, "till"),
                store_id=store.id,
                permissions=frozenset({"till.sell"}),
                till_id=till_id,
            )

        for i in range(2):
            open_shift(ctx_for(setup_session, i), opening_float_minor=0, counts=None)
        # Till 1 scans the sticker; till 2 gets it by a forced insert (a photocopy scanned at
        # the same moment, before either line was committed).
        first = basket_service.scan(ctx_for(setup_session, 0), sticker_code)
        (line,) = basket_service.lines_of(setup_session, first.id)
        other = basket_service.add_product(ctx_for(setup_session, 1), p.id, 1)
        (copy,) = basket_service.lines_of(setup_session, other.id)
        for field in ("price_source", "unit_price_minor", "amount_minor", "markdown_label_id"):
            setattr(copy, field, getattr(line, field))
        setup_session.commit()
        return store.id, who, [first.id, other.id], ctx_for, sticker_code


def test_sticker_sells_once_across_two_tills(app_engine, owner_engine, clock):
    store_id = None
    skus = ("MDRACE-A",)
    try:
        store_id, who, baskets, ctx_for, code = _world(app_engine, clock, "MDRACE")
        barrier = threading.Barrier(2, timeout=10)
        results: dict[int, tuple] = {}

        def racer(i):
            try:
                with Session(app_engine) as session:
                    barrier.wait()
                    sale, _ = sale_service.complete_basket(
                        ctx_for(session, i),
                        basket_id=baskets[i],
                        idempotency_key=uuid4(),
                        tenders=[TenderBody(method="cash", amount_minor=100)],
                        expected_total_minor=100,
                    )
                    session.commit()
                    results[i] = ("ok", sale.id)
            except DomainError as exc:
                results[i] = ("error", exc.status, exc.code)
            except Exception as exc:  # noqa: BLE001
                results[i] = ("crash", repr(exc))

        threads = [threading.Thread(target=racer, args=(i,), daemon=True) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
            assert not t.is_alive(), "a completion hung"
        outcomes = sorted(results.values())
        assert [o[0] for o in outcomes] == ["error", "ok"], results
        assert outcomes[0][1:] == (409, "markdown_used")
        winner = next(i for i, r in results.items() if r[0] == "ok")
        loser = 1 - winner
        with Session(app_engine) as check:
            sales = check.scalars(select(Sale).where(Sale.store_id == store_id)).all()
            assert [s.id for s in sales] == [results[winner][1]]
            label = check.scalar(select(MarkdownLabel).where(MarkdownLabel.code == code))
            assert label.sold_sale_id == sales[0].id
            # the loser wrote nothing: no receipt number, no stock, basket still open
            assert check.get(TillCounter, who[loser][0]).next_receipt_number == 1
            assert check.get(Basket, baskets[loser]).status == "open"
            moves = check.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(StockMovement.store_id == store_id)
            )
            assert moves == 1
    finally:
        purge_store(owner_engine, store_id, skus=skus, tax_codes=("STD",))
        assert_purged(owner_engine, store_id, skus=skus, tax_codes=("STD",))


def test_second_scan_while_in_basket_refused(client, db, clock):
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "SALAD", "3.00")
    _, (code,) = sticker(db, clock, store, p, "1.50")
    line = ok_scan(client, code)["lines"][0]
    err(scan(client, code), 409, "markdown_in_basket")
    # voiding the line frees the sticker
    url = f"/api/baskets/current/lines/{line['id']}/void"
    assert client.post(url, json={}).status_code == 200
    b = ok_scan(client, code)
    # a suspended basket still holds it
    assert client.post("/api/baskets/current/suspend").status_code == 200
    err(scan(client, code), 409, "markdown_in_basket")
    assert client.get("/api/baskets/current").json() is None  # the refusal made no basket
    assert client.post(f"/api/baskets/{b['id']}/resume").status_code == 200
    # voiding the whole basket frees it too
    r = client.post("/api/baskets/current/void", json={"reason": "left", "approval": SUE})
    assert r.status_code == 204, r.text
    assert ok_scan(client, code)["lines"][0]["price_source"] == "markdown"
    # a sticker from another store is refused
    other = make_store(db, clock, code="OTHER")
    q = product(db, clock, other, "OTHER-SALAD", "3.00")
    _, (foreign,) = sticker(db, clock, other, q, "1.00")
    err(scan(client, foreign), 409, "markdown_other_store")


def test_prefix_clash_with_scale_layout_refused_both_ways(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    layout = {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"}
    clashing = {"pattern": "29IIIIIVVVVVC", "value_kind": "weight_g"}
    update_checkout_settings(ctx, CheckoutSettingsPatch(scale_layouts=[layout]))
    # a new layout on the markdown prefix (default 29)
    with pytest.raises(ValidationFailed) as e:
        update_checkout_settings(ctx, CheckoutSettingsPatch(scale_layouts=[layout, clashing]))
    assert e.value.code == "markdown_prefix_clash"
    # a markdown prefix on an existing layout's prefix
    with pytest.raises(ValidationFailed) as e:
        update_checkout_settings(ctx, CheckoutSettingsPatch(markdown_prefix="21"))
    assert e.value.code == "markdown_prefix_clash"
    for bad in ("30", "19", "2", "2a", "٢٣"):
        with pytest.raises(ValidationFailed) as e:
            update_checkout_settings(ctx, CheckoutSettingsPatch(markdown_prefix=bad))
        assert e.value.code == "markdown_prefix_invalid"
    # moving both at once is checked against each other
    row = update_checkout_settings(
        ctx, CheckoutSettingsPatch(markdown_prefix="28", scale_layouts=[layout, clashing])
    )
    assert row.markdown_prefix == "28"
    with pytest.raises(ValidationFailed) as e:
        update_checkout_settings(ctx, CheckoutSettingsPatch(markdown_max_bp=10_001))
    assert e.value.code == "markdown_max_invalid"
    with pytest.raises(ValidationFailed) as e:
        update_checkout_settings(ctx, CheckoutSettingsPatch(markdown_label_size="100x50"))
    assert e.value.code == "markdown_label_size_invalid"
    row = update_checkout_settings(ctx, CheckoutSettingsPatch(markdown_label_size="40x30"))
    assert (row.markdown_label_size, row.markdown_max_bp) == ("40x30", 9000)


def test_product_barcode_cannot_take_a_sticker_code(client, db, clock):
    store, _, _ = setup(db, clock, client, markdown_prefix="23")
    p = product(db, clock, store, "SOUP", "2.00")
    shelf = make_product(db, clock, store, sku="SHELF", barcodes=["4006381333931"])
    _, (code,) = sticker(db, clock, store, p, "1.00")
    assert code.startswith("23")
    ctx = system_ctx(db, clock, store.id)
    for form in (code, "0" + code):
        with pytest.raises(Conflict) as e:
            catalogue.add_barcode(ctx, p.id, form)
        assert e.value.code == "code_in_use" and e.value.details == {"kind": "markdown"}
    with pytest.raises(Conflict) as e:
        catalogue.add_barcode(ctx, p.id, "4006381333931")
    assert e.value.code == "barcode_taken"
    assert codes.code_in_use(db, code) == "markdown"
    assert codes.code_in_use(db, "0" + code) == "markdown"
    assert codes.code_in_use(db, "4006381333931") == "product"
    assert codes.code_in_use(db, "04006381333931") == "product"
    assert codes.code_in_use(db, "4006381333948") is None
    assert shelf.id is not None
    # a sticker is never issued on a code a product barcode already holds
    taken = code[:2] + str(int(code[2:12]) + 1).zfill(10)
    taken += str(gtin_check_digit(taken))
    catalogue.add_barcode(ctx, shelf.id, taken)
    _, (next_code,) = sticker(db, clock, store, p, "1.00")
    assert next_code != taken and codes.code_in_use(db, next_code) == "markdown"


def test_cancel_voids_unsold_only(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "MEAT", "8.00")
    md, found = sticker(db, clock, store, p, "5.00", count=3)
    b = ok_scan(client, found[0])
    assert complete(client, b, [cash(500)]).status_code == 201
    in_basket = ok_scan(client, found[1])
    clerk = client_as("stock_clerk")
    r = clerk.post(f"/api/markdowns/{md.id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json() == {"voided": 2}
    db.expire_all()
    labels = {lb.code: lb for lb in db.scalars(select(MarkdownLabel))}
    assert labels[found[0]].sold_sale_id is not None and labels[found[0]].voided_at is None
    assert all(labels[c].voided_at == clock.now() for c in found[1:])
    assert all(labels[c].sold_sale_id is None for c in found[1:])
    assert db.get(Markdown, md.id).cancelled_at == clock.now()
    err(scan(client, found[2]), 409, "markdown_void")
    # the sticker already in a basket is refused at completion, and nothing is written
    err(complete(client, in_basket, [cash(500)]), 409, "markdown_void")
    assert db.scalar(select(func.count()).select_from(Sale)) == 1
    err(clerk.post(f"/api/markdowns/{md.id}/cancel"), 409, "already_cancelled")
    assert clerk.post(f"/api/markdowns/{md.id}/labels").json()["labels"] == []
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "markdown.cancel"))
    assert audit.after == {"voided": 2}
    listed = clerk.get("/api/markdowns").json()["items"][0]
    assert (listed["sold"], listed["voided"], listed["unsold"]) == (1, 2, 0)
    assert listed["cancelled_at"] is not None


def test_return_of_sticker_item_refunds_reduced_price(client, db, clock):
    store, _, _ = setup(db, clock, client)
    staff(db, clock, store)
    p = product(db, clock, store, "FISH", "6.00")
    _, (code,) = sticker(db, clock, store, p, "4.00")
    b = ok_scan(client, code)
    r = complete(client, b, [cash(400)])
    assert r.status_code == 201, r.text
    sale = r.json()
    out = refund(client, sale, [(0, 1, "sellable")], approval=SUE)
    assert out.status_code == 201, out.text
    assert out.json()["refund_minor"] == 400
    label = label_of(db, code)
    assert str(label.sold_sale_id) == sale["id"]  # the sticker stays sold
    err(scan(client, code), 409, "markdown_used")
    (line,) = db.scalars(select(SaleLine).where(SaleLine.sale_id == sale["id"])).all()
    assert line.price_source == "markdown"


def test_sticker_scan_order_and_unknown_codes(client, db, clock):
    """A product barcode wins over a sticker; a sticker-shaped code with no sticker is unknown."""
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "JAM", "2.00")
    _, (code,) = sticker(db, clock, store, p, "1.00")
    body = code[:2] + "9999999999"
    err(scan(client, body + str(gtin_check_digit(body))), 404, "unknown_barcode")
    assert ok_scan(client, "0" + code)["lines"][0]["price_source"] == "markdown"
    assert len(client.get("/api/baskets/current").json()["lines"]) == 1


def test_sticker_on_an_expired_suspended_basket_can_be_scanned_again(client, db, clock):
    """R16: a suspended basket past its expiry can never be resumed, so it holds no sticker."""
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "PIE", "4.00")
    _, (code,) = sticker(db, clock, store, p, "2.00")
    ok_scan(client, code)
    r = client.post("/api/baskets/current/suspend")
    assert r.status_code == 200, r.text
    err(scan(client, code), 409, "markdown_in_basket")
    suspended = db.get(Basket, r.json()["id"])
    suspended.expires_at = clock.now() - timedelta(seconds=1)  # the business day has ended
    db.flush()
    err(client.post(f"/api/baskets/{suspended.id}/resume"), 409, "basket_expired")
    b = ok_scan(client, code)
    assert b["id"] != r.json()["id"] and b["lines"][0]["price_source"] == "markdown"


def test_create_refuses_a_prefix_that_clashes_with_a_scale_layout(db, clock):
    """Settings never allow the clash; a row written another way is still refused."""
    store = make_store(db, clock)
    p = product(db, clock, store, "TART", "3.00")
    row = get_checkout_settings(db, store.id)
    row.scale_layouts = [{"pattern": "29IIIIIVVVVVC", "value_kind": "weight_g"}]
    db.flush()
    with pytest.raises(ValidationFailed) as e:
        sticker(db, clock, store, p, "1.00")
    assert e.value.code == "markdown_prefix_clash" and e.value.details == {"prefix": "29"}
    assert db.scalar(select(func.count()).select_from(Markdown)) == 0


def _layouts(*prefixes):
    return json.dumps([{"pattern": f"{x}IIIIIVVVVVC", "value_kind": "weight_g"} for x in prefixes])


def test_migration_moves_the_prefix_off_scale_layouts_and_round_trips(owner_engine):
    """0019 -> 0020 picks 29, 28, ... per store; with no prefix free the upgrade fails loudly
    and changes nothing; downgrade and upgrade again cycle cleanly."""
    admin, name, url = _scratch_db(owner_engine)
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = url
        command.upgrade(cfg, "0019")
        engine = create_engine(url)
        try:
            stores = {
                "FREE": (),
                "S29": ("29",),
                "S29_28": ("29", "28", "21"),
                "FULL": tuple(str(n) for n in range(20, 30)),
            }
            ids = {}
            with engine.begin() as conn:
                for code, prefixes in stores.items():
                    ids[code] = uuid4()
                    conn.execute(
                        text(
                            "insert into stores (id, code, name, currency_code,"
                            " currency_exponent, prices_include_tax, timezone)"
                            " values (:i, :c, 'S', 'USD', 2, true, 'UTC')"
                        ),
                        {"i": ids[code], "c": code},
                    )
                    conn.execute(
                        text(
                            "insert into checkout_settings (store_id, scale_layouts)"
                            " values (:i, cast(:l as jsonb))"
                        ),
                        {"i": ids[code], "l": _layouts(*prefixes)},
                    )
            with pytest.raises(RuntimeError, match="no markdown sticker prefix is free"):
                command.upgrade(cfg, "0020")
            with engine.begin() as conn:
                assert conn.execute(text("select version_num from alembic_version")).scalar() == (
                    "0019"
                )
                conn.execute(
                    text("delete from checkout_settings where store_id = :i"), {"i": ids["FULL"]}
                )
                conn.execute(text("delete from stores where id = :i"), {"i": ids["FULL"]})
            command.upgrade(cfg, "head")
            with engine.connect() as conn:
                got = dict(
                    conn.execute(
                        text(
                            "select s.code, c.markdown_prefix from checkout_settings c"
                            " join stores s on s.id = c.store_id"
                        )
                    ).all()
                )
            assert got == {"FREE": "29", "S29": "28", "S29_28": "27"}
            command.downgrade(cfg, "0019")
            command.upgrade(cfg, "head")
        finally:
            engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
