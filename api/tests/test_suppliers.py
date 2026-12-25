"""Suppliers, the products they supply, case barcodes, stock levels and the stock scan."""

import dataclasses
import threading
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from factories import (
    assert_purged,
    make_pin_user,
    make_product,
    make_store,
    make_till,
    purge_store,
    set_price,
    system_ctx,
)
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_markdowns import sticker
from test_sales import device, sign_in

from supermarket.audit.models import AuditLog
from supermarket.auth import service as auth
from supermarket.catalogue.barcodes import gtin_check_digit
from supermarket.core.errors import Conflict
from supermarket.customers import service as customers
from supermarket.pricing import codes
from supermarket.stores.models import Store
from supermarket.suppliers import service
from supermarket.suppliers.models import SupplierProduct

BARCODE = "4006381333931"
CASE = "14006381333938"
MICRO = 1_000_000


def ean(body: str) -> str:
    return body + str(gtin_check_digit(body))


@pytest.fixture
def world(db, clock, client_as):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store, sku="MILK-1", barcodes=[BARCODE])
    return manager, store, product


def costed_ctx(session, clock, store_id):
    ctx = system_ctx(session, clock, store_id)
    return dataclasses.replace(ctx, permissions=frozenset({"costs.view"}))


def new_supplier(client, code="ACME", **extra):
    response = client.post("/api/suppliers", json={"code": code, "name": f"{code} Ltd"} | extra)
    assert response.status_code == 201, response.text
    return response.json()


def put_product(client, supplier, product, **body):
    """Saves over the row as it is now, unless `expected_updated_at` says otherwise."""
    if "expected_updated_at" not in body:
        read = client.get(f"/api/products/{product.id}/supply")
        rows = read.json()["suppliers"] if read.status_code == 200 else []
        mine = (r["updated_at"] for r in rows if r["supplier_id"] == supplier["id"])
        body["expected_updated_at"] = next(mine, None)
    return client.put(
        f"/api/suppliers/{supplier['id']}/products/{product.id}",
        json={"pack_size": 12} | body,
    )


def supply(client, product):
    response = client.get(f"/api/products/{product.id}/supply")
    assert response.status_code == 200, response.text
    return response.json()


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code, response.text
    return response.json()["error"]


def audits(db, action):
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def test_supplier_crud_and_audit(world, db):
    manager, _, _ = world
    created = new_supplier(
        manager,
        code=" acme-1 ",
        contact_name="Sara Contact",
        phone="+964 750 1234567",
        email="Sara@Acme.example",
        address="1 Mill Road",
        notes="closed Fridays",
    )
    assert created["code"] == "ACME-1"
    assert created["lead_time_days"] == 1 and created["active"] is True
    assert created["email"] == "sara@acme.example"

    body = {k: created[k] for k in created if k not in ("id", "created_at", "updated_at")}
    changed = body | {"lead_time_days": 3, "phone": "0750 7654321", "active": False}
    updated = manager.put(f"/api/suppliers/{created['id']}", json=changed)
    assert updated.status_code == 200, updated.text
    assert updated.json()["lead_time_days"] == 3 and updated.json()["active"] is False
    assert manager.get(f"/api/suppliers/{created['id']}").json() == updated.json()

    (made,) = audits(db, "supplier.created")
    (changed_row,) = audits(db, "supplier.updated")
    assert made.after["code"] == "ACME-1"
    assert changed_row.before["lead_time_days"] == 1
    assert changed_row.after["lead_time_days"] == 3 and changed_row.after["active"] is False
    assert changed_row.after["fields"] == ["phone"]
    logged = f"{made.before}{made.after}{changed_row.before}{changed_row.after}"
    for private in ("Sara", "1234567", "7654321", "acme.example", "Mill Road", "Fridays"):
        assert private not in logged

    assert manager.delete(f"/api/suppliers/{created['id']}").status_code == 405
    error(manager.get(f"/api/suppliers/{uuid4()}"), 404, "not_found")


def test_supplier_list_pages_by_code(world):
    manager, _, _ = world
    for code in ("CCC", "AAA", "BBB"):
        new_supplier(manager, code)
    first = manager.get("/api/suppliers", params={"limit": 2}).json()
    assert [s["code"] for s in first["items"]] == ["AAA", "BBB"]
    second = manager.get(
        "/api/suppliers", params={"limit": 2, "cursor": first["next_cursor"]}
    ).json()
    assert [s["code"] for s in second["items"]] == ["CCC"] and second["next_cursor"] is None
    error(manager.get("/api/suppliers", params={"cursor": "no such"}), 422, "invalid_cursor")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"code": "a b"}, "supplier_code_invalid"),
        ({"code": "X" * 21}, "supplier_code_invalid"),
        ({"code": "ß"}, "supplier_code_invalid"),
        ({"name": "  "}, "name_invalid"),
        ({"name": "n" * 121}, "name_invalid"),
        ({"notes": "n" * 1001}, "supplier_field_too_long"),
        ({"notes": "card 4111111111111111"}, "card_number"),
        ({"contact_name": "4111111111111111"}, "card_number"),
        ({"phone": "nope"}, "phone_invalid"),
        ({"phone": "4111 1111 1111 1111"}, "phone_invalid"),
        ({"email": "nope"}, "email_invalid"),
        ({"lead_time_days": 366}, "lead_time_invalid"),
        ({"lead_time_days": -1}, "lead_time_invalid"),
    ],
)
def test_supplier_input_is_checked(world, body, code):
    manager, _, _ = world
    error(manager.post("/api/suppliers", json={"code": "OK", "name": "Ok"} | body), 422, code)


def test_supplier_code_is_unique(world):
    manager, _, _ = world
    new_supplier(manager, "ACME")
    other = new_supplier(manager, "OTHER")
    body = {"code": "acme", "name": "Again"}
    error(manager.post("/api/suppliers", json=body), 409, "supplier_code_taken")
    error(manager.put(f"/api/suppliers/{other['id']}", json=body), 409, "supplier_code_taken")


def test_one_preferred_supplier_per_product(world, db):
    manager, _, product = world
    a, b, c = (new_supplier(manager, code) for code in ("AAA", "BBB", "CCC"))
    assert put_product(manager, a, product).json()["is_preferred"] is True
    assert put_product(manager, b, product).json()["is_preferred"] is False
    # an edit that says nothing about it keeps it
    assert put_product(manager, a, product, pack_size=6).json()["is_preferred"] is True
    assert put_product(manager, b, product, is_preferred=True).json()["is_preferred"] is True
    rows = {s["supplier_id"]: s["is_preferred"] for s in supply(manager, product)["suppliers"]}
    assert rows == {a["id"]: False, b["id"]: True}
    lost = [e for e in audits(db, "supplier_product.updated") if e.before["is_preferred"]]
    assert any(e.after["supplier_id"] == a["id"] and not e.after["is_preferred"] for e in lost)

    removed = manager.delete(f"/api/suppliers/{b['id']}/products/{product.id}")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"product_id": str(product.id), "preferred_supplier_id": None}
    assert supply(manager, product)["preferred_supplier_id"] is None
    # not the first supplier of the product: it does not become preferred by itself
    assert put_product(manager, c, product).json()["is_preferred"] is False
    assert put_product(manager, c, product, is_preferred=True).json()["is_preferred"] is True
    assert put_product(manager, c, product, is_preferred=False).json()["is_preferred"] is False
    assert supply(manager, product)["preferred_supplier_id"] is None
    error(manager.delete(f"/api/suppliers/{b['id']}/products/{product.id}"), 404, "not_found")
    assert len(audits(db, "supplier_product.removed")) == 1


def test_pack_cost_gives_unit_cost(world, db, clock):
    manager, store, product = world
    a, b = new_supplier(manager, "AAA"), new_supplier(manager, "BBB")
    row = put_product(manager, a, product, pack_size=12, pack_cost_minor=1000).json()
    assert row["pack_cost_minor"] == 1000 and row["unit_cost_micro"] == 83_333_333
    cheese = make_product(db, clock, store, sku="CHEESE", unit_type="weight")
    by_kg = put_product(manager, a, cheese, pack_size=1000, pack_cost_minor=850).json()
    assert by_kg["unit_cost_micro"] == 850_000  # a gram

    last = service.last_cost
    assert last(db, product.id, None) == 83_333_333
    put_product(manager, b, product, pack_size=1)  # no cost known
    assert last(db, product.id, UUID(b["id"])) == 83_333_333  # falls back to the preferred
    put_product(manager, b, product, pack_size=2, pack_cost_minor=0)
    assert last(db, product.id, UUID(b["id"])) == 0
    assert last(db, product.id, UUID(a["id"])) == 83_333_333
    assert last(db, uuid4(), None) is None

    # a cost left out is kept; null clears it
    assert put_product(manager, a, product, pack_size=10).json()["pack_cost_minor"] == 1000
    cleared = put_product(manager, a, product, pack_cost_minor=None).json()
    assert cleared["pack_cost_minor"] is None and cleared["unit_cost_micro"] is None
    change = audits(db, "supplier_product.updated")[-1]
    assert change.before["pack_cost_minor"] == 1000 and change.after["pack_cost_minor"] is None

    error(put_product(manager, a, product, pack_size=0), 422, "pack_size_invalid")
    error(put_product(manager, a, product, pack_size=1_000_001), 422, "pack_size_invalid")
    error(put_product(manager, a, product, pack_cost_minor=-1), 422, "pack_cost_invalid")
    error(put_product(manager, a, product, pack_cost_minor=10**12 + 1), 422, "pack_cost_invalid")
    error(put_product(manager, a, product, supplier_sku="s" * 61), 422, "supplier_field_too_long")
    error(put_product(manager, a, product, supplier_sku="4111111111111111"), 422, "card_number")

    listed = manager.get(f"/api/suppliers/{a['id']}/products", params={"limit": 1}).json()
    assert [i["sku"] for i in listed["items"]] == ["CHEESE"]
    rest = manager.get(
        f"/api/suppliers/{a['id']}/products", params={"cursor": listed["next_cursor"]}
    ).json()
    assert [i["sku"] for i in rest["items"]] == ["MILK-1"] and rest["next_cursor"] is None


def test_case_barcode_clashes_both_ways(world, db, clock):
    manager, store, product = world
    a, b = new_supplier(manager, "AAA"), new_supplier(manager, "BBB")
    other = make_product(db, clock, store, sku="OTHER", barcodes=["OTHER-CODE"])
    # R15: no product barcode, not even the product's own, in any GTIN form
    for taken in (BARCODE, "0" + BARCODE, "other-code"):
        found = error(put_product(manager, a, product, case_barcode=taken), 409, "code_in_use")
        assert found["details"] == {"kind": "product"}
    ctx = system_ctx(db, clock, store.id)
    customers.create_customer(ctx, customers.CustomerIn(card_code="MEMBER123"))
    found = error(put_product(manager, a, product, case_barcode="member123"), 409, "code_in_use")
    assert found["details"] == {"kind": "member_card"}
    error(put_product(manager, a, product, case_barcode="bad code!"), 422, "invalid_barcode")

    saved = put_product(manager, a, product, case_barcode=CASE)
    assert saved.status_code == 200 and saved.json()["case_barcode"] == CASE
    assert put_product(manager, a, product, case_barcode=CASE).status_code == 200  # unchanged
    assert codes.code_in_use(db, CASE) == "case"
    assert codes.shop_codes_in_use(db, [CASE, "FREE"]) == {CASE: "case"}
    for supplier in (a, b):
        found = error(put_product(manager, supplier, other, case_barcode=CASE), 409, "code_in_use")
        assert found["details"] == {"kind": "case", "reason": "product"}
    # and the other way round: nothing else may take it
    added = manager.post(f"/api/products/{other.id}/barcodes", json={"code": CASE})
    assert error(added, 409, "code_in_use")["details"] == {"kind": "case"}
    put_product(manager, a, other, case_barcode="CASE12345678")
    with pytest.raises(Conflict) as caught:
        customers.create_customer(ctx, customers.CustomerIn(card_code="CASE12345678"))
    assert caught.value.details == {"kind": "case"}
    cards = {"name": "Cards", "codes": ["CASE12345678"]}
    refused = manager.post("/api/gift-cards/batches", json=cards)
    assert error(refused, 409, "code_in_use")["details"]["kind"] == "case"
    imported = manager.post(
        "/api/catalogue/import",
        files={"file": ("p.csv", f"sku,name,barcodes\nOTHER,Other,{CASE}\n".encode(), "text/csv")},
    )
    (problem,) = error(imported, 422, "import_invalid")["details"]["errors"]
    assert problem["code"] == "code_in_use" and "case barcode" in problem["message"]

    # clearing frees the code
    put_product(manager, a, product, case_barcode=None)
    assert codes.code_in_use(db, CASE) is None


def scan(client, code):
    return client.post("/api/stock/scan", json={"code": code})


def test_scan_product_case_scale_and_plu(world, db, clock, client_as):
    manager, store, product = world
    supplier = new_supplier(manager)
    put_product(manager, supplier, product, pack_size=24, case_barcode=CASE)
    cheese = make_product(db, clock, store, sku="CHEESE-9", unit_type="weight")
    assert manager.patch(f"/api/products/{cheese.id}", json={"plu": "42"}).status_code == 200

    found = scan(manager, BARCODE).json()
    assert found == {
        "product_id": str(product.id),
        "sku": "MILK-1",
        "name": product.name,
        "unit_type": "each",
        "track_expiry": False,
        "quantity": 1,
        "source": "barcode",
    }
    case = scan(manager, CASE).json()
    assert (case["source"], case["quantity"], case["sku"]) == ("case", 24, "MILK-1")
    by_plu = scan(manager, "00042").json()
    assert (by_plu["source"], by_plu["quantity"], by_plu["sku"]) == ("plu", None, "CHEESE-9")
    by_sku = scan(manager, "milk-1").json()
    assert (by_sku["source"], by_sku["quantity"]) == ("sku", 1)
    scale = client_as("admin")
    layouts = [{"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"}]
    settings = scale.get("/api/settings/checkout").json()
    saved = scale.put("/api/settings/checkout", json=settings | {"scale_layouts": layouts})
    assert saved.status_code == 200, saved.text
    label = ean("21" + "00042" + "01250")
    read = scan(manager, label).json()
    assert (read["source"], read["quantity"], read["sku"]) == ("scale", 1250, "CHEESE-9")
    error(scan(manager, label[:-1] + str((int(label[-1]) + 1) % 10)), 404, "unknown_barcode")
    error(scan(manager, ean("21" + "99999" + "01250")), 404, "unknown_barcode")

    ctx = system_ctx(db, clock, store.id)
    customers.create_customer(ctx, customers.CustomerIn(card_code="MEMBER123"))
    # a SKU that is also a member card: the card wins, and nothing more is said
    make_product(db, clock, store, sku="MEMBER123")
    batch = manager.post("/api/gift-cards/batches", json={"name": "c", "codes": ["GIFT12345678"]})
    assert batch.status_code == 201, batch.text
    for hidden in ("MEMBER123", "GIFT12345678", "nothing", "", "x" * 200, "42 4"):
        found = error(scan(manager, hidden), 404, "unknown_barcode")
        assert not found.get("details")

    assert scan(client_as("stock_clerk"), BARCODE).status_code == 200
    error(scan(client_as("cashier"), BARCODE), 403, "forbidden")
    error(manager.post("/api/stock/scan", json={"code": "a\x00"}), 422, "invalid_request")


def test_costs_hidden_from_a_clerk(world, db, clock, client_as):
    manager, store, product = world
    supplier = new_supplier(manager)
    put_product(manager, supplier, product, pack_cost_minor=1000)
    clerk = client_as("stock_clerk")
    url = f"/api/suppliers/{supplier['id']}/products"
    for row in (clerk.get(url).json()["items"][0], supply(clerk, product)["suppliers"][0]):
        assert row["pack_cost_minor"] is None and row["unit_cost_micro"] is None
    error(put_product(clerk, supplier, product), 403, "forbidden")  # no suppliers.manage
    error(clerk.post("/api/suppliers", json={"code": "Z", "name": "Z"}), 403, "forbidden")
    cashier = client_as("cashier")
    for path in ("/api/suppliers", url, f"/api/products/{product.id}/supply"):
        error(cashier.get(path), 403, "forbidden")

    # a role that manages suppliers without seeing costs
    admin = system_ctx(db, clock, store.id)
    auth.set_role_permissions(admin, "stock_clerk", ["suppliers.manage", "goods_in.receive"])
    buyer = client_as("stock_clerk")
    for cost in (500, None):
        error(put_product(buyer, supplier, product, pack_cost_minor=cost), 403, "forbidden")
    # a new pack size would change the unit cost, and removing the row would lose the cost
    error(put_product(buyer, supplier, product, pack_size=6), 403, "forbidden")
    removal = f"/api/suppliers/{supplier['id']}/products/{product.id}"
    error(buyer.delete(removal), 403, "forbidden")
    kept = put_product(buyer, supplier, product, supplier_sku="M-12")
    assert kept.status_code == 200 and kept.json()["pack_cost_minor"] is None
    row = db.execute(select(SupplierProduct.pack_cost_minor, SupplierProduct.pack_size)).one()
    assert tuple(row) == (1000, 12)
    # with no known cost there is nothing to protect
    other = make_product(db, clock, store, sku="NOCOST")
    assert put_product(buyer, supplier, other).status_code == 200
    assert put_product(buyer, supplier, other, pack_size=6).status_code == 200
    gone = buyer.delete(f"/api/suppliers/{supplier['id']}/products/{other.id}")
    assert gone.status_code == 200, gone.text


def put_supply(client, product, **body):
    return client.put(f"/api/products/{product.id}/supply", json=body)


def test_reorder_level_not_below_minimum(world, db, client_as):
    manager, _, product = world
    empty = supply(manager, product)
    assert empty["levels"] is None and empty["suppliers"] == []
    assert empty["track_expiry"] is None and empty["tracks_expiry"] is False

    for levels in (
        {"min_level": 10, "reorder_level": 9},
        {"min_level": -1, "reorder_level": 3},
        {"min_level": 0, "reorder_level": 10**12 + 1},
    ):
        error(put_supply(manager, product, levels=levels), 422, "levels_invalid")
    saved = put_supply(manager, product, levels={"min_level": 10, "reorder_level": 10})
    assert saved.status_code == 200, saved.text
    assert saved.json()["levels"] == {"min_level": 10, "reorder_level": 10}
    again = put_supply(manager, product, levels={"min_level": 2, "reorder_level": 8})
    assert again.json()["levels"] == {"min_level": 2, "reorder_level": 8}
    tracked = put_supply(manager, product, track_expiry=True).json()
    assert tracked["track_expiry"] is True and tracked["tracks_expiry"] is True
    assert tracked["levels"] == {"min_level": 2, "reorder_level": 8}  # not sent, kept
    assert put_supply(manager, product, levels=None).json()["levels"] is None
    last = audits(db, "product.levels_updated")[-1]
    assert last.before == {"min_level": 2, "reorder_level": 8}
    assert last.after == {"min_level": None, "reorder_level": None}
    assert audits(db, "product.updated")[-1].after["track_expiry"] is True
    error(manager.get(f"/api/products/{uuid4()}/supply"), 404, "not_found")
    error(manager.put(f"/api/products/{uuid4()}/supply", json={}), 404, "not_found")

    # levels need suppliers.manage, track_expiry needs catalogue.edit
    clerk = client_as("stock_clerk")
    error(put_supply(clerk, product, levels=None), 403, "forbidden")
    error(put_supply(clerk, product, track_expiry=False), 403, "forbidden")


def test_supply_fields_need_their_own_permission(world, db, clock, client_as):
    _, store, product = world
    admin = system_ctx(db, clock, store.id)
    auth.set_role_permissions(admin, "stock_clerk", ["suppliers.manage"])
    buyer = client_as("stock_clerk")
    levels = {"min_level": 1, "reorder_level": 2}
    assert put_supply(buyer, product, levels=levels).status_code == 200
    error(put_supply(buyer, product, levels=levels, track_expiry=True), 403, "forbidden")
    auth.set_role_permissions(admin, "stock_clerk", ["catalogue.edit"])
    editor = client_as("stock_clerk")
    assert put_supply(editor, product, track_expiry=True).status_code == 200
    error(put_supply(editor, product, levels=None), 403, "forbidden")


def test_inactive_supplier_keeps_history(world, db):
    manager, _, product = world
    a, b = new_supplier(manager, "AAA"), new_supplier(manager, "BBB")
    put_product(manager, a, product, pack_cost_minor=1200)
    put_product(manager, b, product)

    def activate(supplier, active):
        body = {"code": supplier["code"], "name": supplier["name"], "active": active}
        assert manager.put(f"/api/suppliers/{supplier['id']}", json=body).status_code == 200

    def shown():
        found = supply(manager, product)
        rows = [
            (r["supplier_code"], r["supplier_active"], r["is_preferred"])
            for r in found["suppliers"]
        ]
        return rows, found["preferred_supplier_id"]

    activate(a, False)
    activate(b, False)
    assert shown() == ([("AAA", False, False), ("BBB", False, False)], None)
    assert service.last_cost(db, product.id, None) is None
    assert service.last_cost(db, product.id, UUID(a["id"])) == 100 * MICRO  # asked by name
    for supplier in (a, b):
        refused = put_product(manager, supplier, product, is_preferred=True)
        error(refused, 409, "supplier_inactive")
    # an edit that says nothing about it keeps the stored choice, which returns
    assert put_product(manager, a, product).json()["is_preferred"] is False
    removed = manager.delete(f"/api/suppliers/{b['id']}/products/{product.id}")
    assert removed.json()["preferred_supplier_id"] is None
    activate(a, True)
    assert shown() == ([("AAA", True, True)], a["id"])
    assert service.last_cost(db, product.id, None) == 100 * MICRO


def test_inactive_supplier_never_becomes_preferred_by_being_first(world):
    manager, _, product = world
    supplier = new_supplier(manager, active=False)
    assert put_product(manager, supplier, product).json()["is_preferred"] is False


@pytest.mark.parametrize("first", [True, False], ids=["first_supplier", "switch_preferred"])
def test_two_managers_setting_preferred_at_once(owner_engine, app_engine, clock, first):
    """The second waits for the first; exactly one supplier ends up preferred."""
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONSUP")
            product = make_product(setup, clock, store, sku="CONSUP-1")
            ctx = system_ctx(setup, clock, store.id)
            suppliers = [
                service.create_supplier(ctx, service.SupplierIn(code=c, name=c))
                for c in ("CONSUP-A", "CONSUP-B", "CONSUP-C")
            ]
            ids.update(store=store.id, product=product.id, s=[s.id for s in suppliers])
            if not first:
                for s in suppliers:
                    service.put_supplier_product(
                        ctx,
                        s.id,
                        product.id,
                        service.SupplierProductIn(pack_size=1, expected_updated_at=None),
                    )
            setup.commit()

        errors: list[BaseException] = []
        body = service.SupplierProductIn(
            pack_size=1,
            is_preferred=None if first else True,
            expected_updated_at=None if first else clock.now(),
        )

        def put(session, supplier_id):
            ctx = system_ctx(session, clock, ids["store"])
            service.put_supplier_product(ctx, supplier_id, ids["product"], body)

        def second() -> None:
            try:
                with Session(app_engine) as s:
                    put(s, ids["s"][2])
                    s.commit()
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        thread = threading.Thread(target=second)
        with Session(app_engine) as s:
            put(s, ids["s"][1])
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), errors or "the second must wait"
            s.commit()
        thread.join(timeout=30)
        assert not thread.is_alive() and not errors, errors

        with Session(app_engine) as check:
            preferred = check.scalars(
                select(SupplierProduct.supplier_id).where(
                    SupplierProduct.product_id == ids["product"], SupplierProduct.is_preferred
                )
            ).all()
            assert preferred == [ids["s"][1] if first else ids["s"][2]]
            count = check.scalar(
                select(func.count())
                .select_from(SupplierProduct)
                .where(SupplierProduct.product_id == ids["product"])
            )
            assert count == (2 if first else 3)
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONSUP-1"], tax_codes=["STD"])
        with owner_engine.begin() as conn:  # suppliers belong to no store
            conn.execute(text("delete from suppliers where code like 'CONSUP-%'"))
        assert_purged(owner_engine, ids.get("store"), skus=["CONSUP-1"], tax_codes=["STD"])


def test_case_barcode_shared_by_suppliers_of_one_product(world, db, clock):
    manager, store, product = world
    a, b = new_supplier(manager, "AAA"), new_supplier(manager, "BBB")
    other = make_product(db, clock, store, sku="OTHER")
    assert put_product(manager, a, product, case_barcode=CASE).status_code == 200
    shared = put_product(manager, b, product, case_barcode=CASE)
    assert shared.status_code == 200, shared.text
    assert scan(manager, CASE).json()["quantity"] == 12

    refused = put_product(manager, b, product, pack_size=24, case_barcode=CASE)
    details = error(refused, 409, "code_in_use")["details"]
    assert details == {"kind": "case", "reason": "pack_size"}
    refused = put_product(manager, b, other, case_barcode=CASE)
    details = error(refused, 409, "code_in_use")["details"]
    assert details == {"kind": "case", "reason": "product"}
    # alone on the code, the pack size may change
    put_product(manager, b, product, case_barcode=None)
    assert put_product(manager, a, product, pack_size=24, case_barcode=CASE).status_code == 200


def test_case_barcodes_checked_for_many_rows(world, db, clock):
    """The rule as a bulk import uses it: rows also clash with each other."""
    manager, store, product = world
    a, b = (UUID(new_supplier(manager, c)["id"]) for c in ("AAA", "BBB"))
    other = make_product(db, clock, store, sku="OTHER").id
    use = service.CaseUse
    found = service.case_barcode_problems(
        db,
        [
            use(a, product.id, "C-1", 12, None),
            use(b, product.id, "C-1", 12, None),
            use(a, other, "C-1", 12, None),
            use(b, other, "C-2", 6, None),
            use(a, uuid4(), BARCODE.zfill(14), 6, None),
        ],
    )
    assert found == [
        None,
        None,
        {"kind": "case", "reason": "product"},
        None,
        {"kind": "product"},
    ]


def test_13_and_14_digit_forms_of_a_case_barcode(world, db, clock):
    manager, store, product = world
    supplier = new_supplier(manager)
    other = make_product(db, clock, store, sku="OTHER")
    short = ean("500000000001")
    long = "0" + short
    assert put_product(manager, supplier, product, case_barcode=short).status_code == 200
    for form in (short, long):
        assert scan(manager, form).json()["source"] == "case"
        added = manager.post(f"/api/products/{other.id}/barcodes", json={"code": form})
        assert error(added, 409, "code_in_use")["details"] == {"kind": "case"}
        assert codes.code_in_use(db, form) == "case"
    put_product(manager, supplier, product, case_barcode=None)
    for registered, asked in ((short, long), (long, short)):
        url = f"/api/products/{other.id}/barcodes"
        assert manager.post(url, json={"code": registered}).status_code == 201
        refused = put_product(manager, supplier, product, case_barcode=asked)
        assert error(refused, 409, "code_in_use")["details"] == {"kind": "product"}
        assert manager.delete(f"{url}/{registered}").status_code == 204


def test_stickers_and_gift_cards_and_case_barcodes(world, db, clock):
    manager, store, product = world
    supplier = new_supplier(manager)
    set_price(db, clock, store, product, "2.00")
    _, (label,) = sticker(db, clock, store, product, "1.00")
    batch = manager.post("/api/gift-cards/batches", json={"name": "c", "codes": ["GIFT12345678"]})
    assert batch.status_code == 201, batch.text
    error(scan(manager, label), 404, "unknown_barcode")
    for taken, kind in (
        (label, "markdown"),
        ("0" + label, "markdown"),
        ("gift12345678", "stored_value"),
    ):
        refused = put_product(manager, supplier, product, case_barcode=taken)
        assert error(refused, 409, "code_in_use")["details"] == {"kind": kind}


def test_stock_scan_is_not_for_till_sessions(world, db, clock, client):
    _, store, _ = world
    _, token = make_till(db, clock, store)
    make_pin_user(db, clock, store, role_code="manager", username="mona")
    device(client, token)
    sign_in(client, "mona")
    error(scan(client, BARCODE), 403, "forbidden")


@pytest.mark.parametrize("held", ["supplier", "levels"])
def test_unit_type_is_fixed_while_supplied(world, db, held):
    manager, _, product = world
    if held == "supplier":
        put_product(manager, new_supplier(manager), product)
    else:
        put_supply(manager, product, levels={"min_level": 1, "reorder_level": 2})
    url = f"/api/products/{product.id}"
    error(manager.patch(url, json={"unit_type": "weight"}), 409, "unit_type_in_use")
    imported = manager.post(
        "/api/catalogue/import",
        files={"file": ("p.csv", b"sku,name,unit_type\nMILK-1,Milk,weight\n", "text/csv")},
    )
    (problem,) = error(imported, 422, "import_invalid")["details"]["errors"]
    assert problem["code"] == "unit_type_in_use"
    assert manager.patch(url, json={"unit_type": "each"}).status_code == 200


@pytest.mark.parametrize("size", [12, 24], ids=["same_size", "other_size"])
def test_two_products_taking_one_case_barcode_at_once(owner_engine, app_engine, clock, size):
    """Different products hold different supply locks: the lock on the code decides."""
    ids: dict = {}
    skus = ["CONSUP-1", "CONSUP-2"]
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONSUP")
            products = [make_product(setup, clock, store, sku=sku).id for sku in skus]
            ctx = system_ctx(setup, clock, store.id)
            supplier = service.create_supplier(ctx, service.SupplierIn(code="CONSUP-A", name="A"))
            ids.update(store=store.id, products=products, supplier=supplier.id)
            setup.commit()

        outcome: list[object] = []

        def put(session, product_id, pack_size):
            body = service.SupplierProductIn(
                pack_size=pack_size, case_barcode="CONSUP-CASE", expected_updated_at=None
            )
            ctx = system_ctx(session, clock, ids["store"])
            service.put_supplier_product(ctx, ids["supplier"], product_id, body)

        def second() -> None:
            try:
                with Session(app_engine) as s:
                    put(s, ids["products"][1], size)
                    s.commit()
                    outcome.append("saved")
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                outcome.append(exc)

        thread = threading.Thread(target=second)
        with Session(app_engine) as s:
            put(s, ids["products"][0], 12)
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), outcome or "the second must wait"
            s.commit()
        thread.join(timeout=30)
        (refused,) = outcome
        assert isinstance(refused, Conflict), refused
        assert refused.details == {"kind": "case", "reason": "product"}
    finally:
        purge_store(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])
        with owner_engine.begin() as conn:
            conn.execute(text("delete from suppliers where code like 'CONSUP-%'"))
        assert_purged(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])


def test_supply_answer_hides_suppliers_without_a_read_permission(world, db, clock, client_as):
    manager, store, product = world
    put_product(manager, new_supplier(manager), product)
    auth.set_role_permissions(system_ctx(db, clock, store.id), "stock_clerk", ["catalogue.edit"])
    saved = put_supply(client_as("stock_clerk"), product, track_expiry=True)
    assert saved.status_code == 200, saved.text
    assert saved.json()["suppliers"] is None and saved.json()["preferred_supplier_id"] is None


def test_suppliers_manage_alone_can_read(world, db, clock, client_as):
    manager, store, product = world
    supplier = new_supplier(manager)
    put_product(manager, supplier, product)
    auth.set_role_permissions(system_ctx(db, clock, store.id), "stock_clerk", ["suppliers.manage"])
    buyer = client_as("stock_clerk")
    base = f"/api/suppliers/{supplier['id']}"
    for path in ("/api/suppliers", base, f"{base}/products", f"/api/products/{product.id}/supply"):
        assert buyer.get(path).status_code == 200, path


def test_a_stale_edit_of_a_supplier_product_is_refused(world, db, clock):
    """R65: the pack size and the cost belong together, so an edit is for the row that was read."""
    manager, _, product = world
    acme, other = new_supplier(manager), new_supplier(manager, "OTHER")
    read = put_product(
        manager, acme, product, pack_size=24, pack_cost_minor=1200, expected_updated_at=None
    ).json()
    clock.advance(timedelta(seconds=1))
    newer = put_product(manager, acme, product, pack_size=12, pack_cost_minor=700).json()
    assert newer["updated_at"] != read["updated_at"]

    # the first reader edits only the supplier's code: 24 at 7.00 must not come of it
    stale = {"pack_size": 24, "supplier_sku": "A-1"}
    refused = put_product(manager, acme, product, expected_updated_at=read["updated_at"], **stale)
    assert error(refused, 409, "offer_changed")["details"] == {"current": newer}
    # someone who believes there is none does not write over it either
    refused = put_product(manager, acme, product, expected_updated_at=None, **stale)
    assert error(refused, 409, "offer_changed")["details"] == {"current": newer}
    assert supply(manager, product)["suppliers"] == [newer]
    # nor does an edit bring back a row that was removed, or was never there
    refused = put_product(manager, other, product, expected_updated_at=read["updated_at"])
    assert error(refused, 409, "offer_changed")["details"] == {"current": None}
    assert len(audits(db, "supplier_product.updated")) == 1

    again = put_product(manager, acme, product, expected_updated_at=newer["updated_at"], **stale)
    assert again.status_code == 200 and again.json()["pack_size"] == 24

    # losing the preference to another supplier is a change too
    clock.advance(timedelta(seconds=1))
    assert put_product(manager, other, product, is_preferred=True).status_code == 200
    late = put_product(manager, acme, product, expected_updated_at=again.json()["updated_at"])
    details = error(late, 409, "offer_changed")["details"]
    assert details["current"]["is_preferred"] is False

    url = f"/api/suppliers/{acme['id']}/products/{product.id}"
    error(manager.put(url, json={"pack_size": 12}), 422, "invalid_request")


def test_a_stale_edit_shows_no_cost_without_costs_view(world, db, clock, client_as):
    manager, store, product = world
    acme = new_supplier(manager)
    put_product(manager, acme, product, pack_size=24, pack_cost_minor=1200)
    admin = system_ctx(db, clock, store.id)
    auth.set_role_permissions(admin, "stock_clerk", ["suppliers.manage"])
    refused = put_product(
        client_as("stock_clerk"), acme, product, pack_size=6, expected_updated_at=None
    )
    current = error(refused, 409, "offer_changed")["details"]["current"]
    assert current["pack_size"] == 24
    assert current["pack_cost_minor"] is None and current["unit_cost_micro"] is None


@pytest.mark.parametrize("exists", [True, False], ids=["edit", "add"])
def test_two_edits_of_one_supplier_product_at_once(owner_engine, app_engine, clock, exists):
    """Both read the same row (or none). The second waits for the first, then is refused."""
    ids: dict = {}
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONSUP")
            product = make_product(setup, clock, store, sku="CONSUP-1")
            ctx = system_ctx(setup, clock, store.id)
            supplier = service.create_supplier(ctx, service.SupplierIn(code="CONSUP-A", name="A"))
            ids.update(store=store.id, product=product.id, supplier=supplier.id)
            if exists:
                body = service.SupplierProductIn(
                    pack_size=24, pack_cost_minor=1200, expected_updated_at=None
                )
                service.put_supplier_product(
                    costed_ctx(setup, clock, store.id), supplier.id, product.id, body
                )
            setup.commit()
        read_at = clock.now() if exists else None
        clock.advance(timedelta(seconds=1))

        def put(session, **body):
            ctx = costed_ctx(session, clock, ids["store"])
            data = service.SupplierProductIn(expected_updated_at=read_at, **body)
            service.put_supplier_product(ctx, ids["supplier"], ids["product"], data)

        outcome: list[object] = []

        def second() -> None:
            try:
                with Session(app_engine) as s:
                    put(s, pack_size=24, supplier_sku="LATE")
                    s.commit()
                    outcome.append("saved")
            except service.OfferChanged as exc:
                outcome.append(exc.current.row.pack_size if exc.current else None)
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                outcome.append(exc)

        thread = threading.Thread(target=second)
        with Session(app_engine) as s:
            put(s, pack_size=12, pack_cost_minor=700)
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), outcome or "the second must wait"
            s.commit()
        thread.join(timeout=30)
        assert outcome == [12]
        with Session(app_engine) as check:
            row = check.get(SupplierProduct, (ids["supplier"], ids["product"]))
            assert (row.pack_size, row.pack_cost_minor, row.supplier_sku) == (12, 700, None)
    finally:
        purge_store(owner_engine, ids.get("store"), skus=["CONSUP-1"], tax_codes=["STD"])
        with owner_engine.begin() as conn:
            conn.execute(text("delete from suppliers where code like 'CONSUP-%'"))
        assert_purged(owner_engine, ids.get("store"), skus=["CONSUP-1"], tax_codes=["STD"])


def test_a_supplier_phone_may_look_like_a_card_number(world):
    """R62: these digits pass the card check, and are a phone number all the same."""
    manager, _, _ = world
    made = new_supplier(manager, phone="+9647700000002")
    assert made["phone"] == "+9647700000002"
    body = {"code": "ACME", "name": "Acme", "phone": "00 964 770 000 0002"}
    changed = manager.put(f"/api/suppliers/{made['id']}", json=body)
    assert changed.status_code == 200 and changed.json()["phone"] == body["phone"]
    error(
        manager.post("/api/suppliers", json=body | {"notes": "+9647700000002"}), 422, "card_number"
    )


def search(client, supplier, text, **extra):
    return client.post(
        f"/api/suppliers/{supplier['id']}/products/search", json={"search": text} | extra
    )


def test_searching_what_a_supplier_sells(world, db, clock, client_as):
    manager, store, milk = world
    rice = make_product(db, clock, store, sku="RICE-1", name={"en": "Rice", "ar": "أرز"})
    old = make_product(db, clock, store, sku="OLD-RICE", name={"en": "Rice"})
    other = make_product(db, clock, store, sku="RICE-2", name={"en": "Rice"})
    acme, best = new_supplier(manager), new_supplier(manager, "BEST")
    put_product(manager, acme, milk, case_barcode=CASE, supplier_sku="AC_9", pack_cost_minor=600)
    put_product(manager, acme, rice)
    put_product(manager, acme, old)
    put_product(manager, best, other)
    old.status = "discontinued"
    db.flush()

    def found(text, **extra):
        response = search(manager, acme, text, **extra)
        assert response.status_code == 200, response.text
        return [p["sku"] for p in response.json()]

    assert found("rice") == found("أرز") == ["RICE-1"]  # sold by ACME, and still active
    assert found(BARCODE) == found(CASE) == found("ac_9") == found(" milk-1 ") == ["MILK-1"]
    assert found("ACx9") == found("%") == []  # what was typed, not a pattern
    assert found("") == ["MILK-1", "RICE-1"] and found("", limit=1) == ["MILK-1"]
    # a code that is some product's comes first and alone, whatever else has it in its name
    named = make_product(db, clock, store, sku="A-1", name={"en": f"Box {BARCODE} {CASE}"})
    put_product(manager, acme, named)
    assert found(BARCODE) == found(CASE) == ["MILK-1"]
    assert found("box") == ["A-1"]
    assert search(manager, acme, "milk").json()[0]["pack_cost_minor"] == 600
    clerk = client_as("stock_clerk")
    assert search(clerk, acme, "milk").json()[0]["pack_cost_minor"] is None
    error(search(client_as("cashier"), acme, "milk"), 403, "forbidden")
    error(search(manager, {"id": uuid4()}, "milk"), 404, "not_found")
    error(search(manager, acme, "a\x00b"), 422, "invalid_search")
