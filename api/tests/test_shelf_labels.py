"""Shelf labels: what a label says, its content hash, what is out of date and what was printed."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from factories import make_product, make_store, make_user, set_price, system_ctx
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError
from test_basket_promotions import promo
from test_sales import product

from supermarket.audit.models import AuditLog
from supermarket.catalogue import service as catalogue
from supermarket.checkout.settings_service import (
    CheckoutSettingsPatch,
    get_checkout_settings,
    update_checkout_settings,
)
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.pricing import service as pricing
from supermarket.pricing import shelf_labels as labels
from supermarket.stores.models import Store

# The test clock reads 2026-12-18 13:00 in Baghdad; the next business day starts at 04:00 local.
NEXT_START = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)


def staff_ctx(db, clock, store):
    user = make_user(db, clock, store, role_code="manager")
    return Ctx(
        session=db,
        clock=clock,
        actor=Actor(user.id, user.username, "backoffice"),
        store_id=store.id,
    )


def content(db, clock, store, *products, at=None):
    return labels.label_content(db, store.id, [p.id for p in products], at or clock.now())


def one(db, clock, store, p, at=None):
    [label] = content(db, clock, store, p, at=at)
    return label


def stale(ctx, *, at=None, **kw):
    return labels.out_of_date(ctx, at=at or ctx.clock.now(), **kw)


def stale_skus(ctx, *, at=None, **kw):
    return [x.sku for x in stale(ctx, at=at, **kw).items]


def print_all(ctx, *items):
    return labels.record_printed(
        ctx,
        [labels.PrintedIn(product_id=x.product_id, content_hash=x.content_hash) for x in items],
    )


def test_content_shows_price_promotion_and_member_price(db, clock):
    store = make_store(db, clock)
    p = make_product(
        db, clock, store, sku="SODA", barcodes=["4006381333931"], name={"en": "Soda", "ar": "صودا"}
    )
    set_price(db, clock, store, p, "2.00")
    promo(db, clock, store, "percent_off", products=[p], percent_bp=500, priority=1)
    top = promo(db, clock, store, "x_for_price", products=[p], x=3, price_minor=500, priority=9)
    promo(db, clock, store, "fixed_price", products=[p], price_minor=120)
    promo(
        db,
        clock,
        store,
        "percent_off",
        products=[p],
        percent_bp=100,
        members_only=True,
        priority=20,
    )
    promo(db, clock, store, "fixed_price", products=[p], price_minor=180, members_only=True)
    promo(db, clock, store, "fixed_price", products=[p], price_minor=150, members_only=True)

    label = one(db, clock, store, p)

    assert (label.product_id, label.sku, label.name) == (p.id, "SODA", "Soda")
    assert (label.unit_type, label.unit_price_text_kind) == ("each", "each")
    assert label.price_minor == 200
    assert label.barcode == "4006381333931"
    assert label.member_price_minor == 150
    assert label.promotion is not None
    assert (label.promotion.summary.kind, label.promotion.summary.x) == ("x_for_price", 3)
    assert label.promotion.summary.price_minor == 500
    assert label.promotion.ends_at == top.ends_at
    canonical = json.dumps(
        label.model_dump(mode="json", exclude={"content_hash"}),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert label.content_hash == hashlib.sha256(canonical.encode()).hexdigest()
    assert '"ends_at":"2026-12-25T10:00:00Z"' in canonical


def test_category_promotion_reaches_subcategory_and_skips_each_only_kinds_on_weight(db, clock):
    store = make_store(db, clock)
    admin = system_ctx(db, clock, store.id)
    food = catalogue.create_category(admin, parent_id=None, name={"en": "Food"})
    fruit = catalogue.create_category(admin, parent_id=food.id, name={"en": "Fruit"})
    p = product(db, clock, store, "APPLE", "3.00", unit_type="weight")
    p.category_id = fruit.id
    db.flush()
    promo(db, clock, store, "amount_off", categories=[food.id], amount_minor=50, priority=9)
    promo(db, clock, store, "percent_off", categories=[food.id], percent_bp=1000)
    label = one(db, clock, store, p)
    assert label.promotion.summary.kind == "percent_off"


def test_fixed_price_that_is_no_reduction_is_not_shown(db, clock):
    store = make_store(db, clock)
    p = product(db, clock, store, "SODA", "2.00")
    promo(db, clock, store, "fixed_price", products=[p], price_minor=200, priority=9)
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000)
    promo(db, clock, store, "fixed_price", products=[p], price_minor=250, members_only=True)
    label = one(db, clock, store, p)
    assert label.promotion.summary.kind == "percent_off"
    assert label.member_price_minor is None
    promo(db, clock, store, "fixed_price", products=[p], price_minor=170, members_only=True)
    assert one(db, clock, store, p).member_price_minor == 170


def test_fixed_price_is_not_shown_without_a_shelf_price(db, clock):
    store = make_store(db, clock)
    p = make_product(db, clock, store, sku="NOPRICE")
    promo(db, clock, store, "fixed_price", products=[p], price_minor=100)
    promo(db, clock, store, "fixed_price", products=[p], price_minor=90, members_only=True)
    label = one(db, clock, store, p)
    assert label.promotion is None and label.member_price_minor is None


def test_discontinued_products_are_not_listed_but_still_have_content(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = product(db, clock, store, "OLD", "1.00")
    p.status = "discontinued"
    db.flush()
    assert stale_skus(ctx) == []
    assert one(db, clock, store, p).price_minor == 100


def test_weight_product_label_is_per_kg(db, clock):
    store = make_store(db, clock)
    p = product(db, clock, store, "APPLE", "3.00", unit_type="weight")
    label = one(db, clock, store, p)
    assert (label.unit_type, label.unit_price_text_kind, label.price_minor) == (
        "weight",
        "per_kg",
        300,
    )
    assert label.barcode is None and label.promotion is None and label.member_price_minor is None


def test_name_falls_back_when_the_default_locale_has_none(db, clock):
    store = make_store(db, clock)
    p = product(db, clock, store, "A", "1.00")
    p.name = {"ar": "تفاح"}
    db.flush()
    assert one(db, clock, store, p).name == "تفاح"


def test_scheduled_price_tomorrow_makes_label_out_of_date_for_tomorrow(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = product(db, clock, store, "MILK", "1.00")
    print_all(ctx, one(db, clock, store, p))
    pricing.schedule_price(
        system_ctx(db, clock, store.id),
        p.id,
        amount="1.50",
        effective_from=clock.now() + timedelta(hours=12),
        effective_to=None,
    )
    assert labels.default_at(db, store.id, clock.now()) == NEXT_START
    assert stale_skus(ctx) == []
    page = stale(ctx, at=NEXT_START)
    assert [(x.sku, x.price_minor) for x in page.items] == [("MILK", 150)]


def test_printed_label_drops_out_until_content_changes(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = product(db, clock, store, "MILK", "1.00")
    assert stale_skus(ctx) == ["MILK"]  # never printed
    assert print_all(ctx, one(db, clock, store, p)) == 1
    assert stale_skus(ctx) == []
    clock.advance(timedelta(minutes=1))
    catalogue.add_barcode(system_ctx(db, clock, store.id), p.id, "4006381333931")
    assert stale_skus(ctx) == ["MILK"]
    print_all(ctx, one(db, clock, store, p))  # a second print replaces the record
    assert stale_skus(ctx) == []
    row = db.execute(select(labels.ShelfLabelPrint)).scalar_one()
    db.refresh(row)
    assert (row.printed_at, row.printed_by) == (clock.now(), ctx.actor.user_id)
    audits = db.scalars(select(AuditLog).where(AuditLog.action == "shelf_labels.printed")).all()
    assert [a.after for a in audits] == [{"count": 1}, {"count": 1}]


def test_promotion_end_changes_hash(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = product(db, clock, store, "SODA", "2.00")
    ends = clock.now() + timedelta(days=1)
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, ends_at=ends)
    during = one(db, clock, store, p)
    print_all(ctx, during)
    assert stale_skus(ctx) == []
    after = one(db, clock, store, p, at=ends)  # ends_at is exclusive
    assert after.promotion is None and after.content_hash != during.content_hash
    assert stale_skus(ctx, at=ends) == ["SODA"]


def test_promotion_not_yet_started_is_not_shown(db, clock):
    store = make_store(db, clock)
    p = product(db, clock, store, "SODA", "2.00")
    start = clock.now() + timedelta(hours=1)
    promo(db, clock, store, "percent_off", products=[p], percent_bp=1000, starts_at=start)
    assert one(db, clock, store, p).promotion is None
    assert one(db, clock, store, p, at=start).promotion is not None


def test_products_without_a_price_are_not_listed(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = make_product(db, clock, store, sku="NOPRICE")
    assert one(db, clock, store, p).price_minor is None
    assert stale_skus(ctx) == []


def test_out_of_date_is_paged_in_category_then_sku_order(db, clock, monkeypatch):
    monkeypatch.setattr(labels, "PAGE_SIZE", 3)
    monkeypatch.setattr(labels, "CHUNK", 2)
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    admin = system_ctx(db, clock, store.id)
    bakery = catalogue.create_category(admin, parent_id=None, name={"en": "bakery"})
    drinks = catalogue.create_category(admin, parent_id=None, name={"en": "Drinks"})
    juice = catalogue.create_category(admin, parent_id=drinks.id, name={"en": "Juice"})
    made = {}
    for sku, category in [
        ("z-none", None),
        ("J1", juice),
        ("D2", drinks),
        ("d1", drinks),
        ("B9", bakery),
        ("A-none", None),
    ]:
        made[sku] = product(db, clock, store, sku, "1.00")
        made[sku].category_id = category.id if category else None
    db.flush()
    print_all(ctx, one(db, clock, store, made["D2"]))

    first = stale(ctx)
    assert [x.sku for x in first.items] == ["B9", "d1", "J1"]
    second = stale(ctx, cursor=first.next_cursor)
    assert [x.sku for x in second.items] == ["A-none", "z-none"]  # no category: last
    assert second.next_cursor is None
    assert stale_skus(ctx, category_id=drinks.id) == ["d1", "J1"]  # includes subcategories
    assert stale_skus(ctx, category_id=uuid4()) == []


@pytest.mark.parametrize("cursor", ["x", "W10", "WzEsMl0"])
def test_bad_cursor_is_refused(db, clock, cursor):
    store = make_store(db, clock)
    with pytest.raises(ValidationFailed) as e:
        stale(staff_ctx(db, clock, store), cursor=cursor)
    assert e.value.code == "invalid_cursor"


def test_record_refuses_unknown_products_and_counts_each_product_once(db, clock):
    store = make_store(db, clock)
    ctx = staff_ctx(db, clock, store)
    p = product(db, clock, store, "A", "1.00")
    missing = uuid4()
    with pytest.raises(ValidationFailed) as e:
        labels.record_printed(
            ctx,
            [
                labels.PrintedIn(product_id=p.id, content_hash="a" * 64),
                labels.PrintedIn(product_id=missing, content_hash="a" * 64),
            ],
        )
    assert e.value.code == "product_unknown"
    assert e.value.details == {"product_ids": [str(missing)]}
    assert db.scalar(select(func.count()).select_from(labels.ShelfLabelPrint)) == 0
    current = one(db, clock, store, p)
    items = [
        labels.PrintedIn(product_id=p.id, content_hash="a" * 64),
        labels.PrintedIn(product_id=p.id, content_hash=current.content_hash),
    ]
    assert labels.record_printed(ctx, items) == 1
    assert stale_skus(ctx) == []  # the last entry for a product wins


def test_record_needs_catalogue_edit(client, db, clock, client_as):
    manager = client_as("manager")  # creates the store
    store = db.execute(select(Store)).scalar_one()
    p = product(db, clock, store, "MILK", "1.00")

    # Both responses carry the store's sheet: a stock clerk cannot read the settings.
    get_checkout_settings(db, store.id).shelf_label_sheet = "a4_2x7"
    db.commit()
    stock_clerk = client_as("stock_clerk")
    r = stock_clerk.post("/api/shelf-labels/content", json={"product_ids": [str(p.id)]})
    assert r.status_code == 200, r.text
    assert r.json()["sheet"] == "a4_2x7"
    [label] = r.json()["labels"]
    assert label["price_minor"] == 100
    r = stock_clerk.get("/api/shelf-labels/out-of-date")
    assert r.status_code == 200, r.text
    assert r.json() == {"sheet": "a4_2x7", "items": [label], "next_cursor": None}
    supervisor = client_as("supervisor")

    body = {"items": [{"product_id": str(p.id), "content_hash": label["content_hash"]}]}
    r = supervisor.post("/api/shelf-labels/printed", json=body)
    assert r.status_code == 403, r.text
    r = manager.post("/api/shelf-labels/printed", json=body)
    assert r.status_code == 200, r.text
    assert r.json() == {"count": 1}
    assert manager.get("/api/shelf-labels/out-of-date").json()["items"] == []


def test_routes_validate_their_input(client, db, clock, client_as):
    manager = client_as("manager")
    many = [str(uuid4()) for _ in range(501)]
    r = manager.post("/api/shelf-labels/content", json={"product_ids": many})
    assert r.status_code == 422, r.text
    r = manager.post("/api/shelf-labels/content", json={"product_ids": many[:1]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "product_unknown", r.text
    r = manager.get("/api/shelf-labels/out-of-date", params={"at": "2026-12-19T04:00:00"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "datetime_invalid", r.text
    items = [{"product_id": many[0], "content_hash": "not a hash"}]
    r = manager.post("/api/shelf-labels/printed", json={"items": items})
    assert r.status_code == 422, r.text
    items = [{"product_id": i, "content_hash": "a" * 64} for i in many]
    r = manager.post("/api/shelf-labels/printed", json={"items": items})
    assert r.status_code == 422, r.text


def test_shelf_label_sheet_setting(db, clock):
    store = make_store(db, clock)
    assert get_checkout_settings(db, store.id).shelf_label_sheet == "a4_3x8"
    ctx = system_ctx(db, clock, store.id)
    with pytest.raises(ValidationFailed) as e:
        update_checkout_settings(ctx, CheckoutSettingsPatch(shelf_label_sheet="a4_1x1"))
    assert e.value.code == "shelf_label_sheet_invalid"
    for sheet in ("a4_3x7", "a4_2x7", "a4_4x10", "a4_3x8"):
        row = update_checkout_settings(ctx, CheckoutSettingsPatch(shelf_label_sheet=sheet))
        assert row.shelf_label_sheet == sheet


def test_sm_app_cannot_delete_print_records(db):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text("delete from shelf_label_prints"))
