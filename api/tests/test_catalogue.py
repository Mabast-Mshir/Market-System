import base64

import pytest
from factories import assert_purged, make_product, make_tax_class, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit.models import AuditLog
from supermarket.catalogue import service
from supermarket.catalogue.models import Barcode, Product
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.stores.models import Store


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


@pytest.fixture
def setup(db, clock, client_as):
    """Admin client plus the store and a STD tax class, all in the rolled-back transaction."""
    admin = client_as("admin")
    store = db.scalars(select(Store)).first()
    make_tax_class(db, clock, code="STD")
    return admin, store


def body(sku="MILK-1", **over):
    return {
        "sku": sku,
        "name": {"en": "Milk 1L"},
        "brand": "Dairyco",
        "category_id": None,
        "unit_type": "each",
        "tax_class_code": "STD",
    } | over


def test_create_product_over_api(setup):
    admin, _ = setup
    r = admin.post("/api/products", json=body())
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["sku"] == "MILK-1" and p["name"] == {"en": "Milk 1L"} and p["brand"] == "Dairyco"
    assert p["tax_class_code"] == "STD" and p["status"] == "active" and p["barcodes"] == []
    assert admin.get(f"/api/products/{p['id']}").json() == p
    err(admin.get("/api/products/00000000-0000-7000-8000-000000000000"), 404, "not_found")


def test_create_product_requires_default_locale_name(setup):
    admin, _ = setup
    e = err(
        admin.post("/api/products", json=body(name={"ar": "حليب"})),
        422,
        "missing_default_locale_name",
    )
    assert e["message"]
    err(
        admin.post("/api/products", json=body(name={"en": "  "})),
        422,
        "missing_default_locale_name",
    )


def test_other_locale_names_allowed(setup):
    admin, _ = setup
    r = admin.post("/api/products", json=body(name={"en": "Milk", "ar": "حليب"}))
    assert r.status_code == 201 and r.json()["name"]["ar"] == "حليب"


@pytest.mark.parametrize("sku", ["", "has space", "x" * 41, "bad/slash", "ä"])
def test_invalid_sku(setup, sku):
    admin, _ = setup
    err(admin.post("/api/products", json=body(sku=sku)), 422, "invalid_sku")


def test_unknown_tax_class(setup):
    admin, _ = setup
    err(admin.post("/api/products", json=body(tax_class_code="NOPE")), 422, "unknown_tax_class")


def test_unknown_category(setup):
    admin, _ = setup
    err(
        admin.post("/api/products", json=body(category_id="00000000-0000-7000-8000-000000000000")),
        422,
        "unknown_category",
    )


def test_bad_unit_type_is_request_error(setup):
    admin, _ = setup
    err(admin.post("/api/products", json=body(unit_type="pair")), 422, "invalid_request")


def test_sku_unique_case_insensitive(setup, db):
    admin, _ = setup
    assert admin.post("/api/products", json=body(sku="Milk-1")).status_code == 201
    err(admin.post("/api/products", json=body(sku="MILK-1")), 409, "sku_taken")
    # the failed insert must not poison the surrounding transaction
    assert admin.post("/api/products", json=body(sku="OTHER")).status_code == 201


def test_update_product_and_search_text_sync(setup, db):
    admin, store = setup
    p = admin.post("/api/products", json=body()).json()
    stored = db.get(Product, p["id"])
    assert stored.search_text == "milk-1 milk 1l dairyco"
    r = admin.patch(
        f"/api/products/{p['id']}",
        json={
            "name": {"en": "Oat Drink", "ar": "شوفان"},
            "brand": "Oatly",
            "status": "discontinued",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "discontinued" and r.json()["brand"] == "Oatly"
    db.refresh(stored)
    assert "oat drink" in stored.search_text and "شوفان" in stored.search_text
    assert "oatly" in stored.search_text and "milk 1l" not in stored.search_text
    assert stored.search_text.startswith("milk-1 ")
    assert stored.updated_at >= stored.created_at
    # clearing the brand removes it from the search text
    admin.patch(f"/api/products/{p['id']}", json={"brand": None})
    db.refresh(stored)
    assert "oatly" not in stored.search_text and stored.brand is None


def test_patch_validation_and_sku_immutable(setup):
    admin, _ = setup
    p = admin.post("/api/products", json=body()).json()
    url = f"/api/products/{p['id']}"
    err(admin.patch(url, json={"name": {"ar": "x"}}), 422, "missing_default_locale_name")
    err(admin.patch(url, json={"tax_class_code": "NOPE"}), 422, "unknown_tax_class")
    err(admin.patch(url, json={"sku": "NEW"}), 422, "invalid_request")
    err(admin.patch(url, json={"unit_type": None}), 422, "invalid_request")
    err(
        admin.patch("/api/products/00000000-0000-7000-8000-000000000000", json={"brand": "x"}),
        404,
        "not_found",
    )


def test_barcode_belongs_to_one_product(setup):
    admin, _ = setup
    a = admin.post("/api/products", json=body("A")).json()
    b = admin.post("/api/products", json=body("B")).json()
    r = admin.post(f"/api/products/{a['id']}/barcodes", json={"code": "036000291452"})
    assert r.status_code == 201, r.text
    assert r.json() == {"code": "0036000291452"}
    e = err(
        admin.post(f"/api/products/{b['id']}/barcodes", json={"code": "0036000291452"}),
        409,
        "barcode_taken",
    )
    assert e["details"] == {"product_id": a["id"]}
    err(
        admin.post(f"/api/products/{a['id']}/barcodes", json={"code": "036000291452"}),
        409,
        "barcode_taken",
    )
    assert admin.get(f"/api/products/{a['id']}").json()["barcodes"] == ["0036000291452"]
    # transaction still usable after the conflicts
    assert (
        admin.post(f"/api/products/{b['id']}/barcodes", json={"code": "ABC-1"}).status_code == 201
    )


def test_invalid_barcode_rejected(setup):
    admin, _ = setup
    p = admin.post("/api/products", json=body()).json()
    e = err(
        admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "5901234123458"}),
        422,
        "invalid_barcode",
    )
    assert e["details"] == {"reason": "check_digit"}
    e = err(
        admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "a b"}),
        422,
        "invalid_barcode",
    )
    assert e["details"] == {"reason": "format"}


def test_barcode_on_unknown_product_404(setup):
    admin, _ = setup
    err(
        admin.post(
            "/api/products/00000000-0000-7000-8000-000000000000/barcodes", json={"code": "ABC"}
        ),
        404,
        "not_found",
    )


def test_remove_barcode(setup, db):
    admin, _ = setup
    p = admin.post("/api/products", json=body()).json()
    admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "96385074"})
    assert admin.get(f"/api/products/{p['id']}").json()["barcodes"] == ["96385074"]
    r = admin.delete(f"/api/products/{p['id']}/barcodes/96385074")
    assert r.status_code == 204, r.text
    assert admin.get(f"/api/products/{p['id']}").json()["barcodes"] == []
    err(admin.get("/api/barcodes/96385074"), 404, "not_found")
    # removing again, or an invalid code, is a 404 and not a 500
    err(admin.delete(f"/api/products/{p['id']}/barcodes/96385074"), 404, "not_found")
    err(admin.delete(f"/api/products/{p['id']}/barcodes/bad%20code"), 404, "not_found")
    actions = list(db.scalars(select(AuditLog.action).where(AuditLog.action.like("barcode.%"))))
    assert sorted(actions) == ["barcode.added", "barcode.removed"]


def test_cannot_remove_other_products_barcode(setup):
    admin, _ = setup
    a = admin.post("/api/products", json=body("A")).json()
    b = admin.post("/api/products", json=body("B")).json()
    admin.post(f"/api/products/{a['id']}/barcodes", json={"code": "96385074"})
    err(admin.delete(f"/api/products/{b['id']}/barcodes/96385074"), 404, "not_found")
    assert admin.get("/api/barcodes/96385074").json()["id"] == a["id"]


def test_lookup_upc_matches_ean_registration(setup):
    admin, _ = setup
    p = admin.post("/api/products", json=body()).json()
    admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "0036000291452"})
    r = admin.get("/api/barcodes/036000291452")
    assert r.status_code == 200 and r.json()["id"] == p["id"]
    assert admin.get("/api/barcodes/00036000291452").json()["id"] == p["id"]


def test_lookup_invalid_or_unknown_barcode_is_404(setup):
    admin, _ = setup
    err(admin.get("/api/barcodes/5901234123458"), 404, "not_found")
    err(admin.get("/api/barcodes/not%20valid"), 404, "not_found")
    err(admin.get("/api/barcodes/96385074"), 404, "not_found")


def test_find_by_barcode_none_for_invalid(db, clock, setup):
    assert service.find_by_barcode(db, "!!") is None
    assert service.find_by_barcode(db, "") is None


def test_search_by_name_sku_and_barcode(setup, db, clock):
    admin, store = setup
    milk = make_product(
        db, clock, store, sku="MILK-1", name={"en": "Whole Milk"}, barcodes=["96385074"]
    )
    make_product(db, clock, store, sku="BREAD-1", name={"en": "Brown Bread", "ar": "خبز"})
    make_product(db, clock, store, sku="MILKY-WAY", name={"en": "Chocolate Bar"})

    def skus(**params):
        r = admin.get("/api/products", params=params)
        assert r.status_code == 200, r.text
        return [i["sku"] for i in r.json()["items"]]

    assert skus(search="whole") == ["MILK-1"]
    assert skus(search="MILK") == ["MILK-1", "MILKY-WAY"]
    assert skus(search="milky") == ["MILKY-WAY"]
    assert skus(search="خبز") == ["BREAD-1"]
    assert skus(search="96385074") == ["MILK-1"]
    assert skus(search="00000096385074") == ["MILK-1"]
    assert skus(search="nothing-like-this") == []
    assert skus() == ["BREAD-1", "MILK-1", "MILKY-WAY"]
    assert milk.sku == "MILK-1"

    # the same search with the text in the body, for boxes a card or note may be scanned into
    def posted(**body):
        r = admin.post("/api/products/search", json=body)
        assert r.status_code == 200, r.text
        return r.json()["items"]

    for term in ("whole", "MILK", "خبز", "96385074", "nothing-like-this"):
        listed = admin.get("/api/products", params={"search": term}).json()["items"]
        assert posted(search=term) == listed
    assert [p["sku"] for p in posted(search="milk", limit=1)] == ["MILK-1"]
    assert posted(search="milk", status="discontinued") == []
    err(admin.post("/api/products/search", json={"search": "a\x00b"}), 422, "invalid_search")
    err(admin.post("/api/products/search", json={"search": "a", "limit": 0}), 422, "invalid_limit")


def test_search_escapes_like_wildcards(setup, db, clock):
    admin, store = setup
    make_product(db, clock, store, sku="A1", name={"en": "Plain Juice"})
    make_product(db, clock, store, sku="A2", name={"en": "Sale 50% Off Juice"})
    make_product(db, clock, store, sku="A3", name={"en": "Under_score"})

    def skus(term):
        r = admin.get("/api/products", params={"search": term})
        assert r.status_code == 200, r.text
        return [i["sku"] for i in r.json()["items"]]

    assert skus("50%") == ["A2"]
    assert skus("%") == ["A2"]
    assert skus("_") == ["A3"]
    assert skus("a\\") == []
    assert skus("'; drop table products; --") == []


def test_status_filter(setup, db, clock):
    admin, store = setup
    make_product(db, clock, store, sku="A")
    p = make_product(db, clock, store, sku="B")
    service.update_product(
        system_ctx(db, clock, store.id), p.id, service.ProductPatch(status="discontinued")
    )
    r = admin.get("/api/products", params={"status": "discontinued"}).json()
    assert [i["sku"] for i in r["items"]] == ["B"]
    r = admin.get("/api/products", params={"status": "active"}).json()
    assert [i["sku"] for i in r["items"]] == ["A"]
    err(admin.get("/api/products", params={"status": "bogus"}), 422, "invalid_request")


def test_list_pagination_cursor(setup, db, clock):
    admin, store = setup
    for sku in ["C3", "a1", "E5", "B2", "d4"]:
        make_product(db, clock, store, sku=sku)
    seen, cursor = [], None
    for _ in range(10):
        params = {"limit": 2} | ({"after": cursor} if cursor else {})
        page = admin.get("/api/products", params=params).json()
        seen += [i["sku"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == ["a1", "B2", "C3", "d4", "E5"]


def test_pagination_walks_every_product_once(setup, db, clock):
    admin, store = setup
    expected = sorted((f"p{n:03d}" for n in range(23)), key=str.lower)
    for sku in expected:
        make_product(db, clock, store, sku=sku)
    seen, cursor = [], None
    while True:
        params = {"limit": 5} | ({"after": cursor} if cursor else {})
        page = admin.get("/api/products", params=params).json()
        assert len(page["items"]) <= 5
        seen += [i["sku"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == expected and len(set(seen)) == 23


def test_exact_page_boundary_has_no_next_cursor(setup, db, clock):
    admin, store = setup
    for sku in ["A", "B"]:
        make_product(db, clock, store, sku=sku)
    page = admin.get("/api/products", params={"limit": 2}).json()
    assert len(page["items"]) == 2 and page["next_cursor"] is None


def test_garbled_cursor_is_422(setup):
    admin, _ = setup
    bad = [
        "!!!not-base64!!!",
        "bm90IGpzb24",  # base64 of "not json"
        base64.urlsafe_b64encode(b'{"a": 1}').decode(),
        base64.urlsafe_b64encode(b'["x", "not-a-uuid"]').decode(),
        base64.urlsafe_b64encode(b"[1, 2]").decode(),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        "",
    ]
    for cursor in bad:
        r = admin.get("/api/products", params={"after": cursor})
        if cursor == "":
            assert r.status_code == 200  # empty means first page
            continue
        err(r, 422, "invalid_cursor")


@pytest.mark.parametrize("limit", [0, -1, 201, "abc"])
def test_limit_out_of_range_is_422(setup, limit):
    admin, _ = setup
    err(admin.get("/api/products", params={"limit": limit}), 422, "invalid_request")


def test_limit_200_is_allowed(setup):
    admin, _ = setup
    assert admin.get("/api/products", params={"limit": 200}).status_code == 200


def test_service_rejects_bad_limit(db, setup):
    for limit in (0, 201):
        with pytest.raises(ValidationFailed) as exc:
            service.search_products(db, search=None, status=None, after=None, limit=limit)
        assert exc.value.code == "invalid_limit"


def test_cashier_can_view_but_not_create(client_as, db, clock):
    admin = client_as("admin")
    make_tax_class(db, clock, code="STD")
    p = admin.post("/api/products", json=body()).json()
    cashier = client_as("cashier")
    assert cashier.get("/api/products").status_code == 200
    assert cashier.get(f"/api/products/{p['id']}").status_code == 200
    assert cashier.get("/api/categories").status_code == 200
    assert cashier.get("/api/barcodes/96385074").status_code == 404
    err(cashier.post("/api/products", json=body("X")), 403, "forbidden")
    err(cashier.patch(f"/api/products/{p['id']}", json={"brand": "x"}), 403, "forbidden")
    err(cashier.post(f"/api/products/{p['id']}/barcodes", json={"code": "ABC"}), 403, "forbidden")
    err(cashier.delete(f"/api/products/{p['id']}/barcodes/ABC"), 403, "forbidden")
    err(cashier.post("/api/categories", json={"name": {"en": "Dairy"}}), 403, "forbidden")


def test_unauthenticated_is_401(client):
    err(client.get("/api/products"), 401, "not_authenticated")
    err(client.get("/api/barcodes/ABC"), 401, "not_authenticated")


def test_category_path_created_once(db, clock, setup):
    _, store = setup
    ctx = system_ctx(db, clock, store.id)
    a = service.get_or_create_category_path(ctx, ["Dairy", "Milk"])
    b = service.get_or_create_category_path(ctx, ["Dairy", "Milk"])
    c = service.get_or_create_category_path(ctx, ["dairy", " MILK "])
    assert a.id == b.id == c.id
    assert a.name == {"en": "Milk"}
    parent = service.get_or_create_category_path(ctx, ["Dairy"])
    assert a.parent_id == parent.id and parent.parent_id is None


def test_empty_category_path_rejected(db, clock, setup):
    _, store = setup
    with pytest.raises(ValidationFailed) as exc:
        service.get_or_create_category_path(system_ctx(db, clock, store.id), [])
    assert exc.value.code == "invalid_category"


def test_category_api(setup):
    admin, _ = setup
    r = admin.post("/api/categories", json={"name": {"en": "Dairy"}})
    assert r.status_code == 201, r.text
    dairy = r.json()
    assert dairy["parent_id"] is None and dairy["name"] == {"en": "Dairy"}
    r = admin.post("/api/categories", json={"parent_id": dairy["id"], "name": {"en": "Milk"}})
    assert r.status_code == 201
    listing = admin.get("/api/categories").json()
    assert {(c["name"]["en"], c["parent_id"]) for c in listing} == {
        ("Dairy", None),
        ("Milk", dairy["id"]),
    }
    err(admin.post("/api/categories", json={"name": {"en": "dairy"}}), 409, "category_exists")
    # same name under a different parent is fine
    assert (
        admin.post(
            "/api/categories", json={"parent_id": dairy["id"], "name": {"en": "Dairy"}}
        ).status_code
        == 201
    )
    err(
        admin.post("/api/categories", json={"name": {"ar": "ألبان"}}),
        422,
        "missing_default_locale_name",
    )
    err(
        admin.post(
            "/api/categories",
            json={"parent_id": "00000000-0000-7000-8000-000000000000", "name": {"en": "X"}},
        ),
        404,
        "not_found",
    )


def test_category_depth_limit(db, clock, setup):
    _, store = setup
    ctx = system_ctx(db, clock, store.id)
    leaf = service.get_or_create_category_path(ctx, [f"L{i}" for i in range(6)])
    with pytest.raises(ValidationFailed) as exc:
        service.create_category(ctx, parent_id=leaf.id, name={"en": "too deep"})
    assert exc.value.code == "category_too_deep"
    with pytest.raises(ValidationFailed):
        service.get_or_create_category_path(ctx, [f"L{i}" for i in range(7)])


def test_product_in_category(setup, db, clock):
    admin, store = setup
    cat = service.get_or_create_category_path(system_ctx(db, clock, store.id), ["Dairy"])
    r = admin.post("/api/products", json=body(category_id=str(cat.id)))
    assert r.status_code == 201 and r.json()["category_id"] == str(cat.id)


def test_product_changes_audited(setup, db):
    admin, _ = setup
    p = admin.post("/api/products", json=body()).json()
    admin.patch(f"/api/products/{p['id']}", json={"brand": "New"})
    admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "96385074"})
    rows = list(
        db.scalars(select(AuditLog).where(AuditLog.entity_id == p["id"]).order_by(AuditLog.id))
    )
    assert [r.action for r in rows] == ["product.created", "product.updated", "barcode.added"]
    assert rows[0].after["sku"] == "MILK-1" and rows[0].actor_label
    assert rows[1].before["brand"] == "Dairyco" and rows[1].after["brand"] == "New"
    assert rows[2].after["code"] == "00000096385074"


def test_service_conflict_leaves_session_usable(db, clock, setup):
    _, store = setup
    make_product(db, clock, store, sku="DUP")
    with pytest.raises(Conflict) as exc:
        make_product(db, clock, store, sku="dup")
    assert exc.value.code == "sku_taken"
    make_product(db, clock, store, sku="FINE")


@pytest.mark.parametrize("table", ["products", "categories"])
def test_app_role_cannot_delete_catalogue_rows(db, clock, setup, table):
    _, store = setup
    make_product(db, clock, store)
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(f"delete from {table}"))


def test_search_text_index_exists(owner_conn):
    row = owner_conn.execute(
        text("select indexdef from pg_indexes where indexname = 'products_search_trgm'")
    ).scalar()
    assert row and "gin_trgm_ops" in row


def test_barcode_race_maps_integrity_error_to_conflict(db, clock, setup, monkeypatch):
    """If the pre-check misses (a concurrent insert), the unique violation is still a 409."""
    _, store = setup
    a = make_product(db, clock, store, sku="A", barcodes=["96385074"])
    b = make_product(db, clock, store, sku="B")
    real_get = db.get
    monkeypatch.setattr(
        db,
        "get",
        lambda entity, ident, **kw: None if entity is Barcode else real_get(entity, ident, **kw),
    )
    with pytest.raises(Conflict) as exc:
        service.add_barcode(system_ctx(db, clock, store.id), b.id, "96385074")
    assert exc.value.code == "barcode_taken" and exc.value.details == {"product_id": str(a.id)}
    monkeypatch.undo()
    assert service.add_barcode(system_ctx(db, clock, store.id), b.id, "ABC") == "ABC"


def test_nul_characters_are_rejected_not_500(setup):
    admin, _ = setup
    err(admin.get("/api/products", params={"search": "a\x00b"}), 422, "invalid_search")
    err(admin.post("/api/products", json=body(name={"en": "a\x00b"})), 422, "invalid_text")
    err(admin.post("/api/products", json=body(brand="a\x00b")), 422, "invalid_text")
    err(admin.post("/api/categories", json={"name": {"en": "a\x00b"}}), 422, "invalid_text")
    err(admin.get("/api/barcodes/a%00b"), 404, "not_found")


def test_nul_in_keys_and_codes_is_rejected_not_500(setup):
    admin, _ = setup
    err(
        admin.post("/api/products", json=body(name={"en": "M", "a\u0000": "x"})),
        422,
        "invalid_locale",
    )
    err(admin.post("/api/products", json=body(tax_class_code="S\u0000")), 422, "unknown_tax_class")
    p = admin.post("/api/products", json=body()).json()
    err(
        admin.patch(f"/api/products/{p['id']}", json={"tax_class_code": "a\u0000"}),
        422,
        "unknown_tax_class",
    )
    err(
        admin.post("/api/categories", json={"name": {"en": "Dairy", "\u0000": "x"}}),
        422,
        "invalid_locale",
    )
    err(admin.post("/api/products", json=body(sku="a\u0000b")), 422, "invalid_sku")
    err(
        admin.post(f"/api/products/{p['id']}/barcodes", json={"code": "a\u0000b"}),
        422,
        "invalid_barcode",
    )
    err(admin.delete(f"/api/products/{p['id']}/barcodes/a%00b"), 404, "not_found")
    err(admin.get("/api/products", params={"after": "AAAA\u0000"}), 422, "invalid_cursor")
    err(
        admin.post("/api/products", json=body(name={"en": "M", "x" * 5000: "y"})),
        422,
        "invalid_locale",
    )


def test_service_category_path_rejects_nul(db, clock, setup):
    _, store = setup
    with pytest.raises(ValidationFailed) as exc:
        service.get_or_create_category_path(system_ctx(db, clock, store.id), ["Da\x00iry"])
    assert exc.value.code == "invalid_text"


def test_sku_prefix_search_still_finds_product(setup, db, clock):
    admin, store = setup
    make_product(db, clock, store, sku="ZED-100", name={"en": "Thing"})
    make_product(db, clock, store, sku="OTHER", name={"en": "Other"})
    r = admin.get("/api/products", params={"search": "zed-1"}).json()
    assert [i["sku"] for i in r["items"]] == ["ZED-100"]


def test_concurrent_patches_keep_search_text_current(app_engine, owner_engine, clock):
    import threading
    import time

    from factories import make_store
    from sqlalchemy.orm import Session

    from supermarket.core.context import Actor, Ctx

    ids: dict = {}
    with Session(app_engine) as setup_s:
        store = make_store(setup_s, clock, code="CONCP")
        make_tax_class(setup_s, clock, code="CONCT")
        ctx0 = system_ctx(setup_s, clock, store.id)
        prod = service.create_product(
            ctx0,
            service.ProductInput(
                sku="CONC-1", name={"en": "Old Name"}, unit_type="each", tax_class_code="CONCT"
            ),
        )
        ids["store"] = store.id
        ids["product"] = prod.id
        setup_s.commit()

    def ctx_for(session):
        return Ctx(
            session=session, clock=clock, actor=Actor(None, "t", "cli"), store_id=ids["store"]
        )

    def second(session):
        service.update_product(ctx_for(session), ids["product"], service.ProductPatch(brand="Acme"))
        session.commit()

    try:
        with Session(app_engine) as s1, Session(app_engine) as s2:
            service.update_product(
                ctx_for(s1), ids["product"], service.ProductPatch(name={"en": "Fresh Name"})
            )
            worker = threading.Thread(target=second, args=(s2,))
            worker.start()
            time.sleep(1)
            assert worker.is_alive(), "second patch should wait on the row lock"
            s1.commit()
            worker.join(timeout=10)
            assert not worker.is_alive()
        with Session(app_engine) as check:
            row = check.get(Product, ids["product"])
            assert row.name == {"en": "Fresh Name"} and row.brand == "Acme"
            assert row.search_text == "conc-1 fresh name acme"
            before = check.scalars(
                select(AuditLog.before)
                .where(
                    AuditLog.entity_id == str(ids["product"]), AuditLog.action == "product.updated"
                )
                .order_by(AuditLog.occurred_at, AuditLog.id)
            ).all()
            assert before[-1]["name"] == {"en": "Fresh Name"}
    finally:
        from factories import purge_store

        purge_store(owner_engine, ids.get("store"), skus=["CONC-1"], tax_codes=["CONCT"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONC-1"], tax_codes=["CONCT"])


def test_category_name_cannot_contain_path_separator(db, clock, setup):
    admin, store = setup
    err(
        admin.post("/api/categories", json={"name": {"en": "Kids > 3 yrs"}}),
        422,
        "invalid_category",
    )
    err(
        admin.post("/api/categories", json={"name": {"en": "Ok", "ar": "a>b"}}),
        422,
        "invalid_category",
    )
    ctx = system_ctx(db, clock, store.id)
    with pytest.raises(ValidationFailed) as exc:
        service.get_or_create_category_path(ctx, ["A>B"])
    assert exc.value.code == "invalid_category"
    with pytest.raises(ValidationFailed):
        service.create_category(ctx, parent_id=None, name={"en": "x>y"})


def test_unit_type_change_refused_once_stock_has_moved(setup, db, clock):
    from factories import system_ctx

    from supermarket.catalogue.models import Product
    from supermarket.stock import service as stock
    from supermarket.stock.rules import MovementType

    admin, store = setup
    p = admin.post("/api/products", json=body()).json()
    url = f"/api/products/{p['id']}"
    # before any movement the unit type may still change
    r = admin.patch(url, json={"unit_type": "weight"})
    assert r.status_code == 200 and r.json()["unit_type"] == "weight"
    stock.record_movement(
        system_ctx(db, clock, store.id), product_id=p["id"],
        movement_type=MovementType.RECEIVED, quantity_delta=5, reason=None,
    )  # fmt: skip
    err(admin.patch(url, json={"unit_type": "each", "brand": "Other"}), 422, "unit_type_locked")
    stored = db.get(Product, p["id"])
    db.refresh(stored)
    assert (stored.unit_type, stored.brand) == ("weight", "Dairyco")  # nothing changed
    # sending the same unit type is no change, so the rest of the patch still applies
    r = admin.patch(url, json={"unit_type": "weight", "brand": "Other"})
    assert r.status_code == 200 and r.json()["brand"] == "Other"


def test_plu_round_trip_and_uniqueness(setup, db):
    admin, _ = setup
    a = admin.post("/api/products", json=body("A", plu="00123", unit_type="weight"))
    assert a.status_code == 201, a.text
    assert a.json()["plu"] == "123"
    assert admin.get(f"/api/products/{a.json()['id']}").json()["plu"] == "123"
    assert admin.post("/api/products", json=body("N")).json()["plu"] is None
    err(admin.post("/api/products", json=body("B", plu="123")), 409, "plu_taken")
    b = admin.post("/api/products", json=body("B")).json()
    err(admin.patch(f"/api/products/{b['id']}", json={"plu": "0123"}), 409, "plu_taken")
    err(admin.patch(f"/api/products/{b['id']}", json={"plu": "12x"}), 422, "plu_invalid")
    ok = admin.patch(f"/api/products/{b['id']}", json={"plu": "7"})
    assert ok.status_code == 200 and ok.json()["plu"] == "7"
    cleared = admin.patch(f"/api/products/{b['id']}", json={"plu": None})
    assert cleared.json()["plu"] is None
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "product.updated")).all()
    assert any(row.after["plu"] is None and row.before["plu"] == "7" for row in audit)
