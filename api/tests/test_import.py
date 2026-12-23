import dataclasses
import hashlib
import subprocess
import sys
import time
from datetime import timedelta

import pytest
from factories import make_product, make_tax_class, set_price, system_ctx
from sqlalchemy import event, func, select

from supermarket.audit.models import AuditLog
from supermarket.auth.permissions import Permission
from supermarket.catalogue import import_writer, importer
from supermarket.catalogue.importer import import_products
from supermarket.catalogue.models import Barcode, Category, Product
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


def race_after_validation(monkeypatch, action):
    """Run `action(session)` right after validation, as a concurrent commit would."""
    real = importer._validate

    def validate(ctx, *args):
        result = real(ctx, *args)
        action(ctx)
        return result

    monkeypatch.setattr(importer, "_validate", validate)


TWO = "sku,name,unit_type,tax_class,barcodes\nW1,One,each,STD,SHELF-1\nW2,Two,each,STD,SHELF-2\n"


def test_barcode_registered_meanwhile_rolls_the_whole_import_back(env, db, clock, monkeypatch):
    client, store = env
    other = make_product(db, clock, store, sku="OTHER")
    race_after_validation(
        monkeypatch,
        lambda ctx: db.add(Barcode(code="SHELF-2", product_id=other.id, created_at=clock.now())),
    )
    err(upload(client, TWO, dry_run=False), 409, "barcode_taken")
    assert count(db, Product) == 1 and count(db, Barcode) == 1
    assert "catalogue.imported" not in audit_actions(db)


def test_sku_created_meanwhile_rolls_the_whole_import_back(env, db, clock, monkeypatch):
    client, store = env
    race_after_validation(monkeypatch, lambda ctx: make_product(db, clock, store, sku="w2"))
    err(upload(client, TWO, dry_run=False), 409, "sku_taken")
    assert db.scalar(select(Product).where(Product.sku == "W1")) is None
    assert count(db, Barcode) == 0


def test_stock_movement_recorded_meanwhile_blocks_unit_type_change(env, db, clock, monkeypatch):
    client, store = env
    p = make_product(db, clock, store, sku="LK2", unit_type="each")
    race_after_validation(
        monkeypatch,
        lambda ctx: stock.record_movement(
            system_ctx(db, clock, store.id),
            product_id=p.id,
            movement_type=MovementType.RECEIVED,
            quantity_delta=1,
            reason=None,
        ),
    )
    text = "sku,name,unit_type,brand\nLK2,Product LK2,weight,Acme\n"
    err(upload(client, text, dry_run=False), 422, "unit_type_locked")
    db.refresh(p)
    assert p.unit_type == "each" and p.brand is None


# ---- export -----------------------------------------------------------------------------


def test_export_then_import_is_a_no_op(env, db, clock):
    client, store = env
    assert upload(client, BASIC, dry_run=False).status_code == 200
    odd = make_product(db, clock, store, sku="ODD", name={"en": "-50% off", "ar": "=حليب"})
    set_price(db, clock, store, odd, "0.50")
    exported = client.get("/api/catalogue/export.csv")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM, for Excel (I7)
    lines = exported.text.splitlines()
    assert lines[0] == (
        "\ufeffsku,name,name:ar,category,brand,unit_type,tax_class,barcodes,plu,price,status"
    )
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
    milk = db.scalar(select(Product).where(Product.sku == "A1"))
    db.refresh(milk)
    assert milk.name == {"en": "Milk 1L", "ar": "حليب"}  # Arabic survives the round trip


def test_export_of_empty_catalogue_is_just_a_header(env):
    client, _ = env
    r = client.get("/api/catalogue/export.csv")
    assert r.text.strip() == (
        "\ufeffsku,name,category,brand,unit_type,tax_class,barcodes,plu,price,status"
    )


# ---- scale ------------------------------------------------------------------------------


def big_csv(n, existing=(), prefix="N"):
    lines = ["sku,name,category,brand,unit_type,tax_class,barcodes,price,status"]
    for sku in existing:
        lines.append(f"{sku},Existing {sku} changed,Food > Dairy,Acme,each,STD,,3.00,active")
    for i in range(n):
        lines.append(f"{prefix}{i},Item {i},Food > Dairy,Acme,each,STD,{prefix}BC-{i},1.50,active")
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


# ---- upload limit before the body is read -----------------------------------------------


def test_oversize_content_length_rejected_before_body_is_read(client):
    import asyncio

    client.app.state.settings.max_upload_mb = 1
    sent: list[dict] = []

    async def receive():
        raise AssertionError("the body must not be read")

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "headers": [
            (b"content-type", b"multipart/form-data; boundary=x"),
            (b"content-length", str(60 * 1024 * 1024).encode()),
        ],
        "app": client.app,
        "scheme": "http",
        "server": ("t", 80),
        "client": ("c", 1),
        "http_version": "1.1",
        "root_path": "",
    }
    asyncio.run(client.app(scope, receive, send))
    assert sent[0]["status"] == 413
    assert b'"file_too_large"' in sent[1]["body"]


def test_anonymous_chunked_oversize_is_413(client):
    client.app.state.settings.max_upload_mb = 1

    def chunks():
        for _ in range(5):
            yield b"x" * (512 * 1024)

    r = client.post(
        URL, content=chunks(), headers={"content-type": "multipart/form-data; boundary=x"}
    )
    err(r, 413, "file_too_large")


def test_anonymous_small_upload_still_gets_401_and_normal_upload_works(env, client):
    manager, _ = env
    from fastapi.testclient import TestClient

    anon = TestClient(manager.app)
    err(upload(anon, BASIC, dry_run=True), 401, "not_authenticated")
    assert upload(manager, BASIC, dry_run=True).status_code == 200


# ---- bulk write path --------------------------------------------------------------------


def snapshot_state(db):
    """Everything an import writes, with ids replaced by names so two runs can be compared."""
    from supermarket.audit.models import AuditLog

    skus = {p.id: p.sku for p in db.scalars(select(Product))}
    cats = {c.id: c.name for c in db.scalars(select(Category))}
    price_ids = {p.id: "price" for p in db.scalars(select(Price))}

    def norm(value):
        if isinstance(value, dict):
            return {k: norm(v) for k, v in value.items()}
        if isinstance(value, str):
            for table in (skus, price_ids):
                for key, name in table.items():
                    if value == str(key):
                        return f"<{name}>"
            for key, name in cats.items():
                if value == str(key):
                    return f"<category {name}>"
        return value

    products = sorted(
        (
            p.sku,
            p.name,
            p.brand,
            norm({"c": str(p.category_id)})["c"],
            p.unit_type,
            p.tax_class.code,
            p.status,
            p.search_text,
            p.created_at,
            p.updated_at,
        )
        for p in db.scalars(select(Product))
    )
    barcodes = sorted(
        (b.code, skus[b.product_id], b.created_at) for b in db.scalars(select(Barcode))
    )
    prices = sorted(
        (
            skus[p.product_id],
            p.amount_minor,
            p.effective_from,
            p.effective_to,
            p.created_by,
            p.created_at,
            p.cancelled_at,
        )
        for p in db.scalars(select(Price))
    )
    audit = sorted(
        (
            a.action,
            a.entity_type,
            norm({"e": a.entity_id})["e"],
            str(norm(a.before)),
            str(norm(a.after)),
            a.store_id,
            a.actor_label,
            a.source,
            a.occurred_at,
        )
        for a in db.scalars(select(AuditLog))
        if a.action != "catalogue.imported"
        and a.entity_type in ("product", "price", "category")
        and a.action != "store.created"
    )
    return products, barcodes, prices, audit


PARITY_CSV = (
    "sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status\n"
    "NEW1,Milk,حليب,Food > Dairy,Acme,each,STD,036000291452|SHELF-1,1.25,discontinued\n"
    "NEW2,Rice,,Food,,weight,LOW,,0,\n"
    "EX1,Renamed,,Food > Dairy,Beta,weight,LOW,SHELF-9,2.00,discontinued\n"
    "EX2,Product EX2,,,,,,,1.00,\n"
)


def parity_setup(db, clock, store):
    make_tax_class(db, clock, code="LOW", rate="5")
    ex1 = make_product(
        db, clock, store, sku="EX1", name={"en": "Old", "ar": "قديم"}, barcodes=["SHELF-5"]
    )
    set_price(db, clock, store, ex1, "1.00")
    ex2 = make_product(db, clock, store, sku="EX2")
    set_price(db, clock, store, ex2, "1.00")


def via_services(ctx):
    from supermarket.catalogue import service as cat
    from supermarket.pricing import service as pricing

    dairy = cat.get_or_create_category_path(ctx, ["Food", "Dairy"])
    food = cat.get_or_create_category_path(ctx, ["Food"])
    new1 = cat.create_product(
        ctx,
        cat.ProductInput(
            sku="NEW1",
            name={"en": "Milk", "ar": "حليب"},
            brand="Acme",
            category_id=dairy.id,
            unit_type="each",
            tax_class_code="STD",
            status="discontinued",
        ),
    )
    cat.add_barcode(ctx, new1.id, "036000291452")
    cat.add_barcode(ctx, new1.id, "SHELF-1")
    pricing.schedule_price(ctx, new1.id, amount="1.25", effective_from=None, effective_to=None)
    new2 = cat.create_product(
        ctx,
        cat.ProductInput(
            sku="NEW2",
            name={"en": "Rice"},
            category_id=food.id,
            unit_type="weight",
            tax_class_code="LOW",
        ),
    )
    pricing.schedule_price(ctx, new2.id, amount="0.00", effective_from=None, effective_to=None)
    ex1 = db_product(ctx, "EX1")
    cat.update_product(
        ctx,
        ex1.id,
        cat.ProductPatch(
            name={"en": "Renamed", "ar": "قديم"},
            brand="Beta",
            category_id=dairy.id,
            unit_type="weight",
            tax_class_code="LOW",
            status="discontinued",
        ),
    )
    cat.add_barcode(ctx, ex1.id, "SHELF-9")
    pricing.schedule_price(ctx, ex1.id, amount="2.00", effective_from=None, effective_to=None)


def db_product(ctx, sku):
    return ctx.session.scalar(select(Product).where(Product.sku == sku))


def test_bulk_write_matches_the_services(db, clock):
    from factories import make_store

    store = make_store(db, clock)
    make_tax_class(db, clock, code="STD")
    parity_setup(db, clock, store)
    base = dataclasses.replace(
        system_ctx(db, clock, store.id), permissions=frozenset({Permission.PRICES_EDIT})
    )
    clock.advance(timedelta(minutes=5))

    db.flush()
    sp = db.begin_nested()
    via_services(base)
    expected = snapshot_state(db)
    sp.rollback()

    report = import_products(base, PARITY_CSV.encode(), dry_run=False)
    assert report.valid, report.errors
    assert (report.creates, report.updates, report.price_changes) == (2, 1, 3)
    actual = snapshot_state(db)
    assert all(len(x) >= 3 for x in expected)
    for name, e, a in zip(
        ("products", "barcodes", "prices", "audit"), expected, actual, strict=True
    ):
        assert a == e, name


def test_products_are_locked_in_id_order_across_chunks(env, db, monkeypatch):
    """A price list share-locks products in id order: a later chunk must not go back."""
    client, _ = env
    head = "sku,name,unit_type,tax_class\n"
    skus = ["L1", "L2", "L3"]
    created = head + "".join(f"{s},Old,each,STD\n" for s in skus)
    assert upload(client, created, dry_run=False).json()["creates"] == 3
    monkeypatch.setattr(import_writer, "WRITE_CHUNK", 1)
    seen, real = [], import_writer._lock_and_refresh

    def spy(ctx, chunk, category_of):
        seen.extend(p.existing.id if p.existing else None for p in chunk)
        return real(ctx, chunk, category_of)

    monkeypatch.setattr(import_writer, "_lock_and_refresh", spy)
    changed = head + "".join(f"{s},New,each,STD\n" for s in ["L9", *reversed(skus)])
    r = upload(client, changed, dry_run=False)
    assert (r.json()["creates"], r.json()["updates"]) == (1, 3)
    ids = sorted(db.scalars(select(Product.id).where(Product.sku.in_(skus))))
    assert seen == [*ids, None]


def test_commit_statement_count_does_not_scale_per_row(manager_ctx, db, clock):
    ctx, store = manager_ctx
    for prefix in ("E", "F"):
        for i in range(5):
            p = make_product(db, clock, store, sku=f"{prefix}{i}")
            set_price(db, clock, store, p, "1.00")
    small = big_csv(200, [f"E{i}" for i in range(5)], prefix="S").encode()
    large = big_csv(4000, [f"F{i}" for i in range(5)], prefix="L").encode()
    n_small, r_small = count_statements(db, lambda: import_products(ctx, small, dry_run=False))
    n_large, r_large = count_statements(db, lambda: import_products(ctx, large, dry_run=False))
    assert (r_small.creates, r_large.creates) == (200, 4000)
    assert (r_small.updates, r_large.updates) == (5, 5)
    print(f"commit statements: 200 rows={n_small}, 4000 rows={n_large}")
    assert n_large < 80  # one write chunk of every kind, however many rows it holds
    assert n_large - n_small <= 20  # 4000 rows span a few insert pages, 200 rows one


@pytest.mark.slow
def test_commit_20000_rows_under_60s(manager_ctx, db):
    ctx, _ = manager_ctx
    first = import_products(ctx, big_csv(2000, prefix="X").encode(), dry_run=False)
    assert first.valid
    # 2,000 updates (existing X rows with new names) and 20,000 creates
    lines = [big_csv(20_000, prefix="Y").rstrip("\n")]
    lines += [f"X{i},Changed {i},Food > Dairy,Beta,each,STD,,2.00,active" for i in range(2000)]
    data = ("\n".join(lines) + "\n").encode()
    started = time.perf_counter()
    report = import_products(ctx, data, dry_run=False)
    elapsed = time.perf_counter() - started
    print(f"commit of 22000 rows (20000 creates, 2000 updates): {elapsed:.2f}s")
    assert (report.valid, report.creates, report.updates) == (True, 20_000, 2000)
    assert count(db, Product) == 22_000
    assert elapsed < 60


def test_price_over_bigint_is_a_row_error_in_the_dry_run(env):
    client, _ = env
    text = (
        "sku,name,unit_type,tax_class,price\nOK,Fine,each,STD,1.00\n"
        "BIG,Huge,each,STD,999999999999999999\n"
    )
    body = err(upload(client, text, dry_run=True), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (3, "price", "invalid_price")
    ]


def test_price_over_the_js_safe_integer_is_a_row_error_in_the_dry_run(env):
    client, _ = env
    text = (
        "sku,name,unit_type,tax_class,price\nOK,Fine,each,STD,90071992547409.91\n"
        "BIG,Huge,each,STD,90071992547409.92\n"
    )
    body = err(upload(client, text, dry_run=True), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (3, "price", "invalid_price")
    ]


def test_category_with_separator_cannot_exist_so_round_trip_holds(env, db, clock):
    from supermarket.catalogue import service as cat
    from supermarket.core.errors import ValidationFailed

    client, store = env
    with pytest.raises(ValidationFailed):
        cat.create_category(
            system_ctx(db, clock, store.id), parent_id=None, name={"en": "Kids > 3 yrs"}
        )
    assert upload(client, BASIC, dry_run=False).status_code == 200
    exported = client.get("/api/catalogue/export.csv").content
    r = upload(client, exported, dry_run=True).json()
    assert (r["creates"], r["updates"], r["price_changes"]) == (0, 0, 0)


def test_thousands_formatted_price_is_a_row_error_and_nothing_is_written(env, db):
    # Excel writes 250,000; it must not be imported as 2500.00 (R37a)
    client, _ = env
    text = 'sku,name,unit_type,tax_class,price\nOK,Fine,each,STD,1.00\nTH,Rice,each,STD,"250,000"\n'
    body = err(upload(client, text, dry_run=False), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (3, "price", "invalid_price")
    ]
    assert count(db, Product) == count(db, Price) == 0


def test_import_plu_column(env, db, clock):
    client, store = env
    make_product(db, clock, store, sku="OWN")
    text = "sku,name,unit_type,tax_class,plu\nA1,Apples,weight,STD,00042\nA2,Pears,weight,STD,\n"
    assert upload(client, text, dry_run=False).status_code == 200
    assert db.scalar(select(Product.plu).where(Product.sku == "A1")) == "42"
    assert db.scalar(select(Product.plu).where(Product.sku == "A2")) is None
    # update an existing product's PLU
    text = "sku,name,plu\nA2,Pears,9\n"
    assert upload(client, text, dry_run=False).status_code == 200
    assert db.scalar(select(Product.plu).where(Product.sku == "A2")) == "9"
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "product.updated")).all()
    assert any(a.after["plu"] == "9" and a.before["plu"] is None for a in audit)
    exported = client.get("/api/catalogue/export.csv").content.decode("utf-8-sig")
    header, *lines = exported.splitlines()
    column = header.split(",").index("plu")
    by_sku = {line.split(",")[0]: line.split(",")[column] for line in lines}
    assert by_sku == {"A1": "42", "A2": "9", "OWN": ""}


def test_import_leaves_track_expiry_alone(env, db, clock):
    client, store = env
    make_product(db, clock, store, sku="A1").track_expiry = True
    db.flush()
    text = "sku,name,brand,unit_type,tax_class\nA1,Milk,Acme,each,STD\nA2,Rice,,each,STD\n"
    assert upload(client, text, dry_run=False).status_code == 200
    settings = db.execute(select(Product.sku, Product.track_expiry, Product.brand)).all()
    assert sorted(map(tuple, settings)) == [("A1", True, "Acme"), ("A2", None, None)]
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "product.updated")).one()
    assert entry.before["track_expiry"] is entry.after["track_expiry"] is True


def test_import_duplicate_plu_in_file_reports_both_lines(env):
    client, _ = env
    text = (
        "sku,name,unit_type,tax_class,plu\n"
        "A1,Apples,weight,STD,42\n"
        "A2,Pears,weight,STD,0042\n"
        "A3,Figs,weight,STD,abc\n"
    )
    body = err(upload(client, text, dry_run=True), 422, "import_invalid")
    errors = [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]]
    assert errors == [(3, "plu", "duplicate_plu"), (4, "plu", "invalid_plu")]
    assert "line 2" in body["details"]["errors"][0]["message"]


def test_import_plu_owned_by_other_product_rejected(env, db, clock):
    client, store = env
    other = make_product(db, clock, store, sku="OWN")
    other.plu = "5"
    db.flush()
    text = "sku,name,unit_type,tax_class,plu\nNEW,New,weight,STD,005\n"
    body = err(upload(client, text, dry_run=False), 422, "import_invalid")
    assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
        (2, "plu", "plu_taken")
    ]


def test_import_refuses_shop_issued_codes(env, db, clock):
    """R17: an imported barcode may not take a markdown sticker's or a member card's code."""
    from test_markdowns import sticker

    from supermarket.customers import service as customers

    client, store = env
    p = make_product(db, clock, store, sku="YOG")
    set_price(db, clock, store, p, "2.00")
    _, (sticker_code,) = sticker(db, clock, store, p, "1.00")
    for card in ("96385074", "MEMBERX1"):
        customers.create_customer(
            system_ctx(db, clock, store.id), customers.CustomerIn(card_code=card)
        )
    text = (
        "sku,name,unit_type,tax_class,barcodes\n"
        f"N1,One,each,STD,{sticker_code}\n"
        "N2,Two,each,STD,96385074|036000291452\n"
        "N3,Three,each,STD,memberx1\n"
    )
    for dry_run in (True, False):
        body = err(upload(client, text, dry_run=dry_run), 422, "import_invalid")
        assert [(e["line"], e["column"], e["code"]) for e in body["details"]["errors"]] == [
            (2, "barcodes", "code_in_use"),
            (3, "barcodes", "code_in_use"),
            (4, "barcodes", "code_in_use"),
        ]
    assert db.scalar(select(Product).where(Product.sku == "N2")) is None


def test_shop_code_check_is_batched(manager_ctx, db):
    """The shop-issued code check costs the same number of statements for 10 rows as for 1000."""
    from supermarket.catalogue.barcodes import gtin_check_digit

    ctx, _ = manager_ctx

    def csv(n):
        rows = ["sku,name,unit_type,tax_class,barcodes"]
        for i in range(n):
            body = f"5{i:011d}"
            rows.append(f"B{i},Item,each,STD,{body}{gtin_check_digit(body)}")
        return ("\n".join(rows) + "\n").encode()

    n_small, _ = count_statements(db, lambda: import_products(ctx, csv(10), dry_run=True))
    n_large, _ = count_statements(db, lambda: import_products(ctx, csv(1000), dry_run=True))
    assert n_small == n_large
