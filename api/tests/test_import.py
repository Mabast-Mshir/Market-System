import dataclasses
import hashlib
import subprocess
import sys
import time

import pytest
from factories import make_product, make_tax_class, set_price, system_ctx
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from supermarket.audit.models import AuditLog
from supermarket.auth.permissions import Permission
from supermarket.catalogue import importer
from supermarket.catalogue.importer import import_products
from supermarket.catalogue.models import Barcode, Category, Product
from supermarket.core.errors import Conflict
from supermarket.pricing.models import Price
from supermarket.stock import service as stock
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store

URL = "/api/catalogue/import"


def err(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()["error"]
    assert body["code"] == code
    return body


def upload(client, content, *, dry_run, name="products.csv"):
    data = content.encode() if isinstance(content, str) else content
    return client.post(URL, params={"dry_run": str(dry_run).lower()}, files={"file": (name, data)})


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


@pytest.fixture
def env(db, clock, client_as):
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    make_tax_class(db, clock, code="STD")
    return manager, store


def audit_actions(db):
    return [
        a
        for (a,) in db.execute(select(AuditLog.action).order_by(AuditLog.occurred_at, AuditLog.id))
    ]


BASIC = (
    "sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status\n"
    "A1,Milk 1L,حليب,Food > Dairy,Acme,each,STD,036000291452|SHELF-1,1.25,active\n"
    "A2,Rice,,Food,,weight,STD,,2.5,\n"
)


def test_dry_run_writes_nothing(env, db):
    client, _ = env
    r = upload(client, BASIC, dry_run=True)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "valid": True,
        "rows": 2,
        "creates": 2,
        "updates": 0,
        "price_changes": 2,
        "errors": [],
    }
    assert count(db, Product) == count(db, Barcode) == count(db, Price) == count(db, Category) == 0
    assert "catalogue.imported" not in audit_actions(db)


def test_dry_run_is_the_default(env, db):
    client, _ = env
    assert client.post(URL, files={"file": ("p.csv", BASIC.encode())}).status_code == 200
    assert count(db, Product) == 0


def test_commit_creates_products_barcodes_prices_and_audit(env, db, clock):
    client, _ = env
    r = upload(client, BASIC, dry_run=False)
    assert r.status_code == 200, r.text
    assert (r.json()["creates"], r.json()["price_changes"]) == (2, 2)
    milk = db.scalar(select(Product).where(Product.sku == "A1"))
    assert milk.name == {"en": "Milk 1L", "ar": "حليب"}
    assert (milk.brand, milk.unit_type, milk.tax_class.code) == ("Acme", "each", "STD")
    assert [b.code for b in milk.barcodes] == ["00036000291452", "SHELF-1"]
    dairy = db.get(Category, milk.category_id)
    assert dairy.name == {"en": "Dairy"} and db.get(Category, dairy.parent_id).name == {
        "en": "Food"
    }
    rice = db.scalar(select(Product).where(Product.sku == "A2"))
    assert db.get(Category, rice.category_id).name == {"en": "Food"}
    prices = {
        p.sku: price.amount_minor
        for p, price in db.execute(
            select(Product, Price).join(Price, Price.product_id == Product.id)
        )
    }
    assert prices == {"A1": 125, "A2": 250}
    actions = audit_actions(db)
    for action in ("product.created", "barcode.added", "price.scheduled", "category.created"):
        assert action in actions
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "catalogue.imported")).one()
    assert entry.after == {
        "sha256": hashlib.sha256(BASIC.encode()).hexdigest(),
        "rows": 2,
        "creates": 2,
        "updates": 0,
        "price_changes": 2,
    }


def test_any_error_aborts_whole_import(env, db):
    client, _ = env
    text = "sku,name,unit_type,tax_class\nGOOD,Good,each,STD\nBAD,Bad,each,NOPE\n"
    body = err(upload(client, text, dry_run=False), 422, "import_invalid")
    report = body["details"]
    assert report["valid"] is False and report["rows"] == 2
    assert report["errors"] == [
        {
            "line": 3,
            "column": "tax_class",
            "code": "unknown_tax_class",
            "message": report["errors"][0]["message"],
        }
    ]
    assert count(db, Product) == 0
    assert "catalogue.imported" not in audit_actions(db)


def test_new_product_needs_unit_type_and_tax_class(env, db):
    client, _ = env
    body = err(upload(client, "sku,name\nA1,Milk\n", dry_run=True), 422, "import_invalid")
    assert [(e["column"], e["code"]) for e in body["details"]["errors"]] == [
        ("unit_type", "required_for_new"),
        ("tax_class", "required_for_new"),
    ]


def test_barcode_owned_by_other_product_rejected(env, db, clock):
    client, store = env
    make_product(db, clock, store, sku="OWN", barcodes=["036000291452"])
    text = "sku,name,unit_type,tax_class,barcodes\nNEW,New,each,STD,036000291452\n"
    body = err(upload(client, text, dry_run=False), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (2, "barcodes", "barcode_taken")
    ]
    assert db.scalar(select(Product).where(Product.sku == "NEW")) is None


def test_update_existing_merges_names_and_adds_barcodes_never_removes(env, db, clock):
    client, store = env
    p = make_product(
        db, clock, store, sku="U1", name={"en": "Old", "ar": "قديم"}, barcodes=["SHELF-1"]
    )
    text = "sku,name,brand,barcodes\nu1,New name,Acme,SHELF-2\n"
    r = upload(client, text, dry_run=False)
    assert r.status_code == 200, r.text
    assert (r.json()["creates"], r.json()["updates"], r.json()["price_changes"]) == (0, 1, 0)
    db.refresh(p)
    assert p.name == {"en": "New name", "ar": "قديم"} and p.brand == "Acme"
    assert [b.code for b in p.barcodes] == ["SHELF-1", "SHELF-2"]
    assert "product.updated" in audit_actions(db)


def test_unchanged_price_creates_no_price_row(env, db, clock):
    client, store = env
    p = make_product(db, clock, store, sku="PR1")
    set_price(db, clock, store, p, "1.25")
    r = upload(client, "sku,name,price\nPR1,Product PR1,1.25\n", dry_run=False)
    assert r.json()["price_changes"] == 0 and r.json()["updates"] == 0
    assert count(db, Price) == 1
    r = upload(client, "sku,name,price\nPR1,Product PR1,1.30\n", dry_run=False)
    assert r.json()["price_changes"] == 1 and r.json()["updates"] == 0
    assert count(db, Price) == 2


def test_unit_type_change_with_movements_rejected(env, db, clock):
    client, store = env
    p = make_product(db, clock, store, sku="LK1", unit_type="each")
    ctx = system_ctx(db, clock, store.id)
    stock.record_movement(
        ctx, product_id=p.id, movement_type=MovementType.RECEIVED, quantity_delta=5, reason=None
    )
    body = err(
        upload(client, "sku,name,unit_type\nLK1,Product LK1,weight\n", dry_run=True),
        422,
        "import_invalid",
    )
    assert [(e["column"], e["code"]) for e in body["details"]["errors"]] == [
        ("unit_type", "unit_type_locked")
    ]
    # the same unit type is no change, so it is fine
    assert (
        upload(client, "sku,name,unit_type\nLK1,Product LK1,each\n", dry_run=True).status_code
        == 200
    )


def test_price_change_requires_prices_edit(env, db, clock, client_as):
    admin = client_as("admin")
    admin.put(
        "/api/roles/manager/permissions",
        json={"permissions": ["catalogue.view", "catalogue.import"]},
    )
    clerk = client_as("manager")
    text = "sku,name,unit_type,tax_class,price\nA1,Milk,each,STD,1.00\nA2,Tea,each,STD,\n"
    body = err(upload(clerk, text, dry_run=False), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (2, "price", "forbidden_price_change")
    ]
    # without any price change the same role may import
    assert (
        upload(clerk, "sku,name,unit_type,tax_class\nA2,Tea,each,STD\n", dry_run=False).status_code
        == 200
    )


def test_import_needs_catalogue_import_permission(client_as):
    cashier = client_as("cashier")
    err(upload(cashier, BASIC, dry_run=True), 403, "forbidden")
    assert cashier.get("/api/catalogue/export.csv").status_code == 200  # catalogue.view suffices


def test_upload_too_large(env, client_as):
    client, _ = env
    client.app.state.settings.max_upload_mb = 1
    big = "sku,name\n" + "A1,x\n" * 300_000
    assert len(big) > 1024 * 1024
    err(upload(client, big, dry_run=True), 413, "file_too_large")


def test_missing_file_field_is_422(env):
    client, _ = env
    r = client.post(URL, data={"other": "x"})
    err(r, 422, "invalid_request")


def test_bad_input_never_500(env, db):
    client, _ = env
    err(upload(client, b"sku,name\nA1,\xff\xfe\n", dry_run=True), 422, "encoding")
    err(upload(client, b"", dry_run=True), 422, "import_invalid")
    assert (
        upload(client, b"", dry_run=True).json()["error"]["details"]["errors"][0]["code"]
        == "empty_file"
    )
    body = err(upload(client, "sku,name\n", dry_run=True), 422, "import_invalid")
    assert body["details"]["errors"][0]["code"] == "no_rows"
    body = err(upload(client, 'sku,name\nA1,"x"y\n', dry_run=True), 422, "import_invalid")
    assert body["details"]["errors"][0]["code"] == "malformed_csv"
    body = err(upload(client, "sku,name\nA1,a\x00b\n", dry_run=True), 422, "import_invalid")
    assert body["details"]["errors"][0]["code"] == "invalid_text"


def test_invalid_sku_is_a_row_error(env):
    client, _ = env
    text = "sku,name,unit_type,tax_class\nbad sku!,x,each,STD\n"
    body = err(upload(client, text, dry_run=True), 422, "import_invalid")
    assert [(e["column"], e["code"]) for e in body["details"]["errors"]] == [("sku", "invalid_sku")]


def test_failure_during_write_rolls_the_whole_import_back(env, db, monkeypatch):
    client, _ = env
    text = (
        "sku,name,unit_type,tax_class,barcodes\nW1,One,each,STD,SHELF-1\nW2,Two,each,STD,SHELF-2\n"
    )
    real = importer.add_barcode

    def flaky(ctx, product_id, raw):
        if raw == "SHELF-2":
            raise IntegrityError("insert", {}, Exception("concurrent insert"))
        return real(ctx, product_id, raw)

    monkeypatch.setattr(importer, "add_barcode", flaky)
    err(upload(client, text, dry_run=False), 409, "import_conflict")
    assert count(db, Product) == count(db, Barcode) == 0
    assert "catalogue.imported" not in audit_actions(db)

    def taken(ctx, product_id, raw):
        raise Conflict("taken", code="barcode_taken")

    monkeypatch.setattr(importer, "add_barcode", taken)
    err(upload(client, text, dry_run=False), 409, "barcode_taken")
    assert count(db, Product) == 0


# ---- export -----------------------------------------------------------------------------


def test_export_then_import_is_a_no_op(env, db, clock):
    client, store = env
    assert upload(client, BASIC, dry_run=False).status_code == 200
    odd = make_product(db, clock, store, sku="ODD", name={"en": "-50% off", "ar": "=حليب"})
    set_price(db, clock, store, odd, "0.50")
    exported = client.get("/api/catalogue/export.csv")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    lines = exported.text.splitlines()
    assert lines[0] == "sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status"
    assert "'-50% off" in exported.text and "'=حليب" in exported.text
    assert "Food > Dairy" in exported.text and "036000291452|SHELF-1" in exported.text
    r = upload(client, exported.content, dry_run=True)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "valid": True,
        "rows": 3,
        "creates": 0,
        "updates": 0,
        "price_changes": 0,
        "errors": [],
    }
    # and a real import of it changes nothing either
    before = count(db, AuditLog)
    assert upload(client, exported.content, dry_run=False).status_code == 200
    assert db.scalar(select(Product).where(Product.sku == "ODD")).name["en"] == "-50% off"
    assert count(db, AuditLog) == before + 1  # only catalogue.imported


def test_export_of_empty_catalogue_is_just_a_header(env):
    client, _ = env
    r = client.get("/api/catalogue/export.csv")
    assert r.text.strip() == "sku,name,category,brand,unit_type,tax_class,barcodes,price,status"


# ---- scale ------------------------------------------------------------------------------


def big_csv(n, existing=()):
    lines = ["sku,name,category,brand,unit_type,tax_class,barcodes,price,status"]
    for sku in existing:
        lines.append(f"{sku},Existing {sku} changed,Food > Dairy,Acme,each,STD,,3.00,active")
    for i in range(n):
        lines.append(f"N{i},Item {i},Food > Dairy,Acme,each,STD,BC-{i},1.50,active")
    return "\n".join(lines) + "\n"


@pytest.fixture
def manager_ctx(db, clock):
    from factories import make_store

    store = db.scalars(select(Store)).first() or make_store(db, clock)
    make_tax_class(db, clock, code="STD")
    ctx = system_ctx(db, clock, store.id)
    return dataclasses.replace(ctx, permissions=frozenset({Permission.PRICES_EDIT})), store


def count_statements(db, fn):
    n = 0

    def bump(*_):
        nonlocal n
        n += 1

    engine = db.get_bind().engine if hasattr(db.get_bind(), "engine") else db.get_bind()
    event.listen(engine, "before_cursor_execute", bump)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", bump)
    return n, result


def test_dry_run_statement_count_does_not_depend_on_row_count(manager_ctx, db, clock):
    ctx, store = manager_ctx
    existing = []
    for i in range(5):
        p = make_product(db, clock, store, sku=f"E{i}", barcodes=[])
        set_price(db, clock, store, p, "1.00")
        existing.append(p.sku)
    small = big_csv(200, existing).encode()
    large = big_csv(2000, existing).encode()
    n_small, r_small = count_statements(db, lambda: import_products(ctx, small, dry_run=True))
    n_large, r_large = count_statements(db, lambda: import_products(ctx, large, dry_run=True))
    assert (r_small.valid, r_large.valid) == (True, True)
    assert (r_small.creates, r_large.creates) == (200, 2000)
    assert (r_small.updates, r_large.updates) == (5, 5)
    assert n_small == n_large < 15


@pytest.mark.slow
def test_dry_run_20000_rows_under_20s(manager_ctx):
    ctx, _ = manager_ctx
    data = big_csv(20_000).encode()
    started = time.perf_counter()
    report = import_products(ctx, data, dry_run=True)
    elapsed = time.perf_counter() - started
    print(f"dry run of 20000 rows: {elapsed:.2f}s")
    assert report.valid and report.creates == 20_000
    assert elapsed < 20


def test_csv_io_imports_no_framework_modules():
    code = (
        "import sys, supermarket.catalogue.csv_io\n"
        "banned = ('sqlalchemy', 'fastapi', 'psycopg')\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in banned]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
