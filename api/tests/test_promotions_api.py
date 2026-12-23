from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest
from factories import make_product, make_store, set_price, system_ctx
from sqlalchemy import event, select

from supermarket.audit.models import AuditLog
from supermarket.catalogue import service as catalogue
from supermarket.checkout.rules import Rounding
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.pricing import promotion_service as promos
from supermarket.pricing.promotions import PromoLine, price_basket, targets
from supermarket.stores.models import Store


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code, response.text
    return response.json()["error"]


def iso(dt):
    return dt.isoformat()


@pytest.fixture
def setup(db, clock, client_as):
    admin = client_as("admin")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store)
    set_price(db, clock, store, product, "1.99")
    return admin, store, product


def body(clock, product_ids=(), **over):
    now = clock.now()
    data = {
        "name": {"en": "3 for 5.00"},
        "kind": "x_for_price",
        "x": 3,
        "price_minor": 500,
        "starts_at": iso(now),
        "ends_at": iso(now + timedelta(days=7)),
        "product_ids": [str(p) for p in product_ids],
    }
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


def create(client, clock, product, **over):
    product_ids = over.pop("product_ids", [product.id])
    r = client.post("/api/promotions", json=body(clock, product_ids, **over))
    assert r.status_code == 201, r.text
    return r.json()


def actions(db, promotion_id):
    return db.scalars(
        select(AuditLog.action)
        .where(AuditLog.entity_type == "promotion", AuditLog.entity_id == str(promotion_id))
        .order_by(AuditLog.id)
    ).all()


# ---- create, list, read -----------------------------------------------------------------


def test_create_and_list_by_status(setup, clock, db):
    admin, store, product = setup
    now = clock.now()
    active = create(admin, clock, product)
    assert active["status"] == "active"
    assert active["kind"] == "x_for_price"
    assert active["name"] == {"en": "3 for 5.00"}
    assert active["targets"] == [
        {"type": "product", "product_id": str(product.id), "sku": "P1", "name": product.name}
    ]
    assert active["summary"] == {
        "kind": "x_for_price",
        "x": 3,
        "y": None,
        "percent_bp": None,
        "amount_minor": None,
        "price_minor": 500,
        "min_spend_minor": None,
    }
    assert active["priority"] == 0 and active["stackable"] is False
    assert active["members_only"] is False
    assert active["created_by"] is not None
    upcoming = create(
        admin,
        clock,
        product,
        starts_at=iso(now + timedelta(hours=1)),
        ends_at=iso(now + timedelta(days=2)),
    )
    assert upcoming["status"] == "upcoming"
    cancelled = create(
        admin,
        clock,
        product,
        starts_at=iso(now + timedelta(hours=2)),
        ends_at=iso(now + timedelta(days=2)),
    )
    assert admin.post(f"/api/promotions/{cancelled['id']}/cancel").json()["status"] == "cancelled"
    ended = create(admin, clock, product, starts_at=iso(now - timedelta(seconds=1)))
    clock.advance(timedelta(minutes=1))
    assert admin.post(f"/api/promotions/{ended['id']}/end").json()["status"] == "ended"

    def ids(status=None):
        r = admin.get("/api/promotions", params={"status": status} if status else {})
        assert r.status_code == 200, r.text
        assert r.json()["next_cursor"] is None
        return [p["id"] for p in r.json()["items"]]

    assert ids("active") == [active["id"]]
    assert ids("upcoming") == [upcoming["id"]]
    assert ids("cancelled") == [cancelled["id"]]
    assert ids("ended") == [ended["id"]]
    # starts_at desc, then id desc
    assert ids() == [cancelled["id"], upcoming["id"], active["id"], ended["id"]]
    assert admin.get(f"/api/promotions/{active['id']}").json()["id"] == active["id"]
    assert admin.get("/api/promotions", params={"status": "nope"}).status_code == 422
    assert actions(db, active["id"]) == ["promotion.create"]


def test_list_pages_by_cursor(setup, clock, db):
    admin, store, product = setup
    ctx = system_ctx(db, clock, store.id)
    made = []
    for i in range(51):
        p = promos.create_promotion(
            ctx,
            promos.PromotionIn.model_validate(
                body(clock, [product.id], starts_at=iso(clock.now() + timedelta(minutes=i + 1)))
            ),
        )
        made.append(str(p.id))
    first = admin.get("/api/promotions").json()
    assert len(first["items"]) == 50 and first["next_cursor"]
    second = admin.get("/api/promotions", params={"cursor": first["next_cursor"]}).json()
    assert second["next_cursor"] is None
    got = [p["id"] for p in first["items"] + second["items"]]
    assert got == list(reversed(made))
    err(admin.get("/api/promotions", params={"cursor": "garbage!"}), 422, "invalid_cursor")


def test_category_target_and_unknown_targets(setup, clock, db):
    admin, store, product = setup
    dairy = catalogue.create_category(
        system_ctx(db, clock, store.id), parent_id=None, name={"en": "Dairy"}
    )
    p = create(
        admin,
        clock,
        product,
        kind="percent_off",
        x=None,
        price_minor=None,
        percent_bp=1000,
        product_ids=[],
        category_ids=[str(dairy.id)],
    )
    assert p["targets"] == [{"type": "category", "category_id": str(dairy.id), "name": dairy.name}]
    missing = "00000000-0000-0000-0000-000000000001"
    e = err(
        admin.post("/api/promotions", json=body(clock, [product.id, UUID(missing)])),
        422,
        "target_unknown",
    )
    assert e["details"] == {"product_ids": [missing], "category_ids": []}
    e = err(
        admin.post(
            "/api/promotions",
            json=body(clock, [product.id], category_ids=[missing]),
        ),
        422,
        "target_unknown",
    )
    assert e["details"] == {"product_ids": [], "category_ids": [missing]}


def test_other_store_promotion_is_invisible(setup, clock, db):
    admin, store, product = setup
    other = make_store(db, clock, code="OTHER")
    hidden = promos.create_promotion(
        system_ctx(db, clock, other.id),
        promos.PromotionIn.model_validate(body(clock, [product.id])),
    )
    assert admin.get("/api/promotions").json()["items"] == []
    err(admin.get(f"/api/promotions/{hidden.id}"), 404, "not_found")
    err(admin.post(f"/api/promotions/{hidden.id}/end"), 404, "not_found")
    err(admin.get("/api/promotions/00000000-0000-0000-0000-000000000000"), 404, "not_found")


# ---- validation ---------------------------------------------------------------------------


def _engine_cases(clock):
    now = clock.now()
    return {
        "period_invalid": {"ends_at": iso(now)},
        "stackable_kind": {"stackable": True},
        "targets_forbidden": {
            "kind": "basket_threshold",
            "x": None,
            "price_minor": None,
            "min_spend_minor": 2000,
            "amount_minor": 200,
        },
        "targets_required": {"product_ids": []},
        "x_invalid": {"x": 1},
        "value_missing": {"price_minor": None},
        "percent_invalid": {
            "kind": "percent_off",
            "x": None,
            "price_minor": None,
            "percent_bp": 10_001,
        },
        "amount_invalid": {"price_minor": 0},
    }


@pytest.mark.parametrize(
    "code",
    [
        "period_invalid",
        "stackable_kind",
        "targets_forbidden",
        "targets_required",
        "x_invalid",
        "value_missing",
        "percent_invalid",
        "amount_invalid",
    ],
)
def test_validation_codes_map_to_422(setup, clock, code):
    admin, _, product = setup
    over = _engine_cases(clock)[code]
    product_ids = [] if over.get("product_ids") == [] else [product.id]
    over = {k: v for k, v in over.items() if k != "product_ids"}
    err(admin.post("/api/promotions", json=body(clock, product_ids, **over)), 422, code)


def test_api_level_validation_codes(setup, clock):
    admin, _, product = setup
    now = clock.now()

    def post(**over):
        data = body(clock, [product.id], **over)
        return admin.post("/api/promotions", json=data)

    e = err(post(percent_bp=500), 422, "field_not_allowed")
    assert e["details"] == {"field": "percent_bp"}
    e = err(
        post(kind="percent_off", x=None, price_minor=None, percent_bp=500, y=2),
        422,
        "field_not_allowed",
    )
    assert e["details"] == {"field": "y"}
    e = err(post(min_spend_minor=100), 422, "field_not_allowed")
    assert e["details"] == {"field": "min_spend_minor"}
    threshold = {
        "kind": "basket_threshold",
        "x": None,
        "price_minor": None,
        "min_spend_minor": 2000,
    }
    r = admin.post(
        "/api/promotions",
        json=body(clock, [], **threshold, amount_minor=200, percent_bp=500),
    )
    err(r, 422, "value_conflict")
    ok = admin.post("/api/promotions", json=body(clock, [], **threshold, amount_minor=200))
    assert ok.status_code == 201, ok.text
    err(post(starts_at="2026-12-18T10:00:00"), 422, "datetime_invalid")
    err(post(ends_at="2026-12-30T10:00:00"), 422, "datetime_invalid")
    err(post(starts_at=iso(now - timedelta(seconds=2))), 422, "starts_in_past")
    err(post(priority=1001), 422, "priority_invalid")
    err(post(priority=-1), 422, "priority_invalid")
    assert post(priority=1000).status_code == 201
    err(post(x=10_000), 422, "x_invalid")
    err(post(price_minor=2**53), 422, "amount_invalid")
    err(post(name={"ar": "عرض"}), 422, "missing_default_locale_name")
    err(post(name={"en": "   "}), 422, "missing_default_locale_name")
    err(post(name={"en": "x" * 61}), 422, "name_too_long")
    err(post(name={"en": "ok", "ar": "x" * 61}), 422, "name_too_long")
    assert post(name={"en": "  " + "x" * 60 + " "}).json()["name"] == {"en": "x" * 60}
    err(post(name={"EN!": "x", "en": "y"}), 422, "invalid_locale")
    err(post(price_minor="500"), 422, "invalid_request")
    err(post(x=True), 422, "invalid_request")
    err(post(colour="red"), 422, "invalid_request")


def test_name_with_card_number_refused(setup, clock):
    admin, _, product = setup
    for name in ({"en": "Promo 4111 1111 1111 1111"}, {"en": "ok", "ar": "4111111111111111"}):
        r = admin.post("/api/promotions", json=body(clock, [product.id], name=name))
        err(r, 422, "card_number")


def test_cashier_cannot_create(setup, clock, client_as):
    admin, _, product = setup
    p = create(admin, clock, product)
    cashier = client_as("cashier")
    err(cashier.post("/api/promotions", json=body(clock, [product.id])), 403, "forbidden")
    err(cashier.put(f"/api/promotions/{p['id']}", json=body(clock, [product.id])), 403, "forbidden")
    err(cashier.post(f"/api/promotions/{p['id']}/end"), 403, "forbidden")
    err(cashier.post(f"/api/promotions/{p['id']}/cancel"), 403, "forbidden")
    assert cashier.get("/api/promotions").status_code == 200
    manager = client_as("manager")
    assert manager.post("/api/promotions", json=body(clock, [product.id])).status_code == 201


# ---- update, end, cancel --------------------------------------------------------------------


def test_update_before_start_replaces_and_audits(setup, clock, db):
    admin, store, product = setup
    other = make_product(db, clock, store, sku="P2")
    start = clock.now() + timedelta(hours=1)
    p = create(admin, clock, product, starts_at=iso(start))
    r = admin.put(
        f"/api/promotions/{p['id']}",
        json=body(
            clock,
            [other.id],
            name={"en": "4 for 6.00"},
            x=4,
            price_minor=600,
            starts_at=iso(start),
            priority=5,
        ),
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["x"] == 4 and out["price_minor"] == 600 and out["priority"] == 5
    assert [t["product_id"] for t in out["targets"]] == [str(other.id)]
    assert out["updated_at"] is not None
    row = db.scalar(
        select(AuditLog).where(AuditLog.action == "promotion.update", AuditLog.entity_id == p["id"])
    )
    assert row.before["x"] == 3 and row.after["x"] == 4
    assert row.before["product_ids"] == [str(product.id)]
    assert row.after["product_ids"] == [str(other.id)]
    # the update is validated like a create
    err(
        admin.put(f"/api/promotions/{p['id']}", json=body(clock, [product.id], x=1)),
        422,
        "x_invalid",
    )


def test_update_refused_after_start(setup, clock):
    admin, _, product = setup
    p = create(admin, clock, product, starts_at=iso(clock.now() + timedelta(minutes=10)))
    clock.advance(timedelta(minutes=10))
    future = clock.now() + timedelta(hours=1)
    err(
        admin.put(
            f"/api/promotions/{p['id']}",
            json=body(clock, [product.id], starts_at=iso(future)),
        ),
        409,
        "promotion_started",
    )


def test_end_early_sets_end_now_and_audits(setup, clock, db):
    admin, _, product = setup
    p = create(admin, clock, product)
    clock.advance(timedelta(minutes=5))
    r = admin.post(f"/api/promotions/{p['id']}/end")
    assert r.status_code == 200, r.text
    out = r.json()
    now = clock.now()
    assert out["status"] == "ended"
    assert out["ends_at"] == out["ended_early_at"]
    assert out["ends_at"].replace("Z", "+00:00") == now.isoformat()
    assert actions(db, p["id"]) == ["promotion.create", "promotion.end"]
    row = db.scalar(select(AuditLog).where(AuditLog.action == "promotion.end"))
    assert row.after["ended_early_at"] is not None and row.before["ended_early_at"] is None
    err(admin.post(f"/api/promotions/{p['id']}/end"), 409, "promotion_not_active")
    upcoming = create(admin, clock, product, starts_at=iso(now + timedelta(hours=1)))
    err(admin.post(f"/api/promotions/{upcoming['id']}/end"), 409, "promotion_not_active")


def test_cancel_only_before_start(setup, clock, db):
    admin, _, product = setup
    started = create(admin, clock, product, starts_at=iso(clock.now() - timedelta(seconds=1)))
    err(admin.post(f"/api/promotions/{started['id']}/cancel"), 409, "promotion_started")
    future = create(admin, clock, product, starts_at=iso(clock.now() + timedelta(hours=1)))
    r = admin.post(f"/api/promotions/{future['id']}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cancelled" and r.json()["cancelled_at"] is not None
    assert r.json()["cancelled_by"] is not None
    assert actions(db, future["id"]) == ["promotion.create", "promotion.cancel"]
    err(admin.post(f"/api/promotions/{future['id']}/cancel"), 409, "promotion_cancelled")
    err(
        admin.put(
            f"/api/promotions/{future['id']}",
            json=body(clock, [product.id], starts_at=iso(clock.now() + timedelta(hours=1))),
        ),
        409,
        "promotion_cancelled",
    )
    err(admin.post(f"/api/promotions/{future['id']}/end"), 409, "promotion_not_active")


# ---- active rules -----------------------------------------------------------------------------


def test_active_rules_includes_category_descendants(setup, clock, db):
    admin, store, product = setup
    ctx = system_ctx(db, clock, store.id)
    dairy = catalogue.create_category(ctx, parent_id=None, name={"en": "Dairy"})
    milk = catalogue.create_category(ctx, parent_id=dairy.id, name={"en": "Milk"})
    bakery = catalogue.create_category(ctx, parent_id=None, name={"en": "Bakery"})
    product.category_id = milk.id
    db.flush()
    p = create(
        admin,
        clock,
        product,
        kind="percent_off",
        x=None,
        price_minor=None,
        percent_bp=1000,
        product_ids=[],
        category_ids=[str(dairy.id)],
    )
    tree = promos.category_ancestors(db, [milk.id, bakery.id])
    assert tree == {milk.id: frozenset({milk.id, dairy.id}), bakery.id: frozenset({bakery.id})}

    queries = []

    def count(*_args, **_kw):
        queries.append(1)

    event.listen(db.bind, "before_cursor_execute", count)
    try:
        rules = promos.active_rules(db, store.id, clock.now())
    finally:
        event.remove(db.bind, "before_cursor_execute", count)
    assert len(queries) <= 2
    assert [r.id for r in rules] == [UUID(p["id"])]
    rule = rules[0]
    assert rule.category_ids == frozenset({dairy.id}) and rule.product_ids == frozenset()
    line = PromoLine(
        line_id=UUID(int=1),
        position=1,
        product_id=product.id,
        category_ids=tree[milk.id],
        unit_type="each",
        quantity=1,
        unit_price_minor=199,
        amount_minor=199,
        eligible=True,
    )
    assert targets(rule, line)
    assert not targets(rule, replace(line, category_ids=tree[bakery.id]))


def test_active_rules_filters_cancelled_store_and_window(setup, clock, db):
    admin, store, product = setup
    now = clock.now()
    active = create(admin, clock, product)
    soon = create(
        admin,
        clock,
        product,
        starts_at=iso(now + timedelta(hours=23)),
        ends_at=iso(now + timedelta(days=2)),
    )
    create(
        admin,
        clock,
        product,
        starts_at=iso(now + timedelta(hours=25)),
        ends_at=iso(now + timedelta(days=2)),
    )
    cancelled = create(admin, clock, product, starts_at=iso(now + timedelta(hours=1)))
    admin.post(f"/api/promotions/{cancelled['id']}/cancel")
    ended = create(admin, clock, product, starts_at=iso(now - timedelta(seconds=1)))
    clock.advance(timedelta(minutes=1))
    admin.post(f"/api/promotions/{ended['id']}/end")
    other = make_store(db, clock, code="OTHER")
    promos.create_promotion(
        system_ctx(db, clock, other.id),
        promos.PromotionIn.model_validate(body(clock, [product.id])),
    )
    got = {str(r.id) for r in promos.active_rules(db, store.id, clock.now())}
    assert got == {active["id"], soon["id"]}


# ---- preview ----------------------------------------------------------------------------------


def test_preview_matches_engine(setup, clock, db):
    admin, store, product = setup
    p = create(admin, clock, product)
    r = admin.post(
        "/api/promotions/preview",
        json={"lines": [{"product_id": str(product.id), "quantity": 4}], "is_member": False},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["subtotal_minor"] == 796
    assert out["discount_minor"] == 97
    assert out["total_minor"] == 699
    assert out["tax_minor"] == 91  # 699 * 1500 / 11500, half-up
    [line] = out["lines"]
    assert line["sku"] == "P1" and line["name"] == product.name
    assert line["quantity"] == 4 and line["unit_price_minor"] == 199
    assert line["amount_minor"] == 796 and line["net_minor"] == 699
    assert line["discount_minor"] == 97
    assert line["applications"] == [{"promotion_id": p["id"], "discount_minor": 97}]
    assert out["applied"] == [
        {
            "promotion_id": p["id"],
            "kind": "x_for_price",
            "name": {"en": "3 for 5.00"},
            "saving_minor": 97,
            "line_positions": [1],
        }
    ]
    # same answer as the engine called directly
    rules = promos.active_rules(db, store.id, clock.now())
    engine = price_basket(
        [
            PromoLine(UUID(int=1), 1, product.id, frozenset(), "each", 4, 199, 796, True),
        ],
        rules,
        at=clock.now(),
        is_member=False,
        mode=Rounding(get_checkout_settings(db, store.id).tax_rounding),
    )
    assert engine.discount_minor == out["discount_minor"]
    # nothing is written
    assert actions(db, p["id"]) == ["promotion.create"]


def test_preview_at_members_and_errors(setup, clock, db):
    admin, store, product = setup
    now = clock.now()
    create(
        admin,
        clock,
        product,
        members_only=True,
        starts_at=iso(now + timedelta(hours=1)),
    )
    line = [{"product_id": str(product.id), "quantity": 3}]

    def preview(**over):
        return admin.post("/api/promotions/preview", json={"lines": line, **over})

    assert preview().json()["discount_minor"] == 0
    later = iso(now + timedelta(hours=2))
    assert preview(at=later).json()["discount_minor"] == 0
    assert preview(at=later, is_member=True).json()["discount_minor"] == 97
    err(preview(at="2026-12-18T12:00:00"), 422, "datetime_invalid")
    no_price = make_product(db, clock, store, sku="P2")
    e = err(
        admin.post(
            "/api/promotions/preview",
            json={"lines": [{"product_id": str(no_price.id), "quantity": 1}]},
        ),
        409,
        "no_price",
    )
    assert e["details"] == {"product_id": str(no_price.id)}
    for quantity in (0, 10_000):
        err(
            admin.post(
                "/api/promotions/preview",
                json={"lines": [{"product_id": str(product.id), "quantity": quantity}]},
            ),
            422,
            "quantity_invalid",
        )
    weighed = make_product(db, clock, store, sku="W1", unit_type="weight")
    set_price(db, clock, store, weighed, "2.00")
    ok = admin.post(
        "/api/promotions/preview",
        json={"lines": [{"product_id": str(weighed.id), "quantity": 100_000}]},
    )
    assert ok.status_code == 200 and ok.json()["total_minor"] == 20_000
    err(
        admin.post(
            "/api/promotions/preview",
            json={"lines": [{"product_id": str(weighed.id), "quantity": 100_001}]},
        ),
        422,
        "quantity_invalid",
    )
    err(
        admin.post(
            "/api/promotions/preview",
            json={"lines": [{"product_id": "00000000-0000-0000-0000-000000000000", "quantity": 1}]},
        ),
        404,
        "not_found",
    )
