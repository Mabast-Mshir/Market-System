"""Import and export of supplier products and stock levels by CSV."""

import dataclasses
import hashlib
import threading
import time
from uuid import uuid4

import pytest
from conftest import login
from factories import (
    assert_purged,
    assert_replay,
    make_product,
    make_store,
    make_user,
    purge_store,
    system_ctx,
)
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_import import count_statements
from test_suppliers import BARCODE, CASE, audits, error, new_supplier, put_product, put_supply

from supermarket.app import create_app
from supermarket.audit import service as audit_service
from supermarket.auth import service as auth
from supermarket.auth.permissions import Permission
from supermarket.catalogue.importer import import_products
from supermarket.catalogue.models import Product
from supermarket.core.errors import Conflict
from supermarket.stock import service as stock
from supermarket.stock.rules import MovementType
from supermarket.stores.models import Store
from supermarket.suppliers import service, supply_csv
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct

CHECK = "/api/supply/import/check"
APPLY = "/api/supply/import/apply"
EXPORT = "/api/supply/export"
HEADER = (
    "sku,supplier_code,supplier_sku,pack_size,pack_cost,case_barcode,preferred,"
    "min_level,reorder_level,track_expiry\n"
)
COUNTS = ("offers_added", "offers_changed", "levels_changed", "expiry_changed")


def check(client, content):
    data = content.encode() if isinstance(content, str) else content
    return client.post(CHECK, files={"file": ("supply.csv", data)})


def apply(client, content, rows=None, batch_id=None, name="supply.csv"):
    data = content.encode() if isinstance(content, str) else content
    rows = data.count(b"\n") - 1 if rows is None else rows
    form = {"expected_rows": rows, "batch_id": str(batch_id or uuid4())}
    return client.post(APPLY, data=form, files={"file": (name, data)})


def problems(response):
    assert response.status_code == 200, response.text
    return [(e["line"], e["column"], e["code"]) for e in response.json()["errors"]]


def counts(response):
    assert response.status_code == 200, response.text
    return tuple(response.json()[c] for c in COUNTS)


def offers(db):
    """{(sku, supplier code): (supplier sku, pack size, cost, case barcode, preferred)}"""
    rows = db.execute(
        select(
            Product.sku,
            Supplier.code,
            SupplierProduct.supplier_sku,
            SupplierProduct.pack_size,
            SupplierProduct.pack_cost_minor,
            SupplierProduct.case_barcode,
            SupplierProduct.is_preferred,
        )
        .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
        .join(Product, Product.id == SupplierProduct.product_id)
    )
    return {(r[0], r[1]): tuple(r[2:]) for r in rows}


def preferred(db):
    return {key for key, row in offers(db).items() if row[-1]}


def levels(db):
    rows = db.execute(
        select(Product.sku, ProductStockLevel.min_level, ProductStockLevel.reorder_level).join(
            Product, Product.id == ProductStockLevel.product_id
        )
    )
    return {r[0]: tuple(r[1:]) for r in rows}


def expiry(db):
    return {sku: track for sku, track in db.execute(select(Product.sku, Product.track_expiry))}


@pytest.fixture
def world(db, clock, client_as):
    """A manager, products A1 and B2, and suppliers ACME, BEST and (inactive) OLD."""
    manager = client_as("manager")
    store = db.scalars(select(Store)).first()
    a = make_product(db, clock, store, sku="A1", barcodes=[BARCODE])
    b = make_product(db, clock, store, sku="B2")
    suppliers = {code: new_supplier(manager, code) for code in ("ACME", "BEST")}
    suppliers["OLD"] = new_supplier(manager, "OLD", active=False)
    return manager, store, a, b, suppliers


def buyer_with(db, clock, store, client_as, *permissions):
    ctx = system_ctx(db, clock, store.id)
    auth.set_role_permissions(ctx, "stock_clerk", [str(p) for p in permissions])
    return client_as("stock_clerk")


def full_ctx(session, clock, store_id):
    ctx = system_ctx(session, clock, store_id)
    return dataclasses.replace(ctx, permissions=frozenset(str(p) for p in Permission))


def test_check_reports_errors_with_lines(world, db, clock):
    manager, store, *_ = world
    make_product(db, clock, store, sku="C3")
    content = HEADER + (
        "NOPE,,,,,,,,,\n"  # 2
        ",ACME,,1,,,,,,\n"  # 3
        "A1,NOBODY,,1,,,,,,\n"  # 4
        "A1,,X-1,,,,yes,,,\n"  # 5: supplier columns without a supplier
        "A1,ACME,,1.5,1.234,bad code!,maybe,x,-1,perhaps\n"  # 6
        "B2,ACME,,,,,,,,\n"  # 7: a new row needs a pack size
        f"B2,BEST,{'s' * 61},1000001,10000000000.01,,,5,4,\n"  # 8
        "b2,best,,1,,,,,,\n"  # 9: the same product and supplier as line 8
        "C3,BEST,4111111111111111,1,,,,7,,\n"  # 10: levels need both the first time
        f"A1,OLD,,1,,{BARCODE},yes,,,\n"  # 11
    )
    r = check(manager, content)
    assert problems(r) == [
        (2, "sku", "unknown_sku"),
        (3, "sku", "required"),
        (4, "supplier_code", "unknown_supplier"),
        (5, "supplier_code", "required"),
        (6, "pack_size", "pack_size_invalid"),
        (6, "pack_cost", "pack_cost_invalid"),
        (6, "case_barcode", "invalid_barcode"),
        (6, "preferred", "invalid_value"),
        (6, "min_level", "quantity_invalid"),
        (6, "reorder_level", "quantity_invalid"),
        (6, "track_expiry", "invalid_value"),
        (7, "pack_size", "required"),
        (8, "supplier_sku", "supplier_field_too_long"),
        (8, "pack_size", "pack_size_invalid"),
        (8, "pack_cost", "pack_cost_invalid"),
        (8, "reorder_level", "levels_invalid"),
        (9, "supplier_code", "duplicate_supplier_row"),
        (10, "supplier_sku", "card_number"),
        (10, "reorder_level", "required"),
        (11, "preferred", "supplier_inactive"),
        (11, "case_barcode", "code_in_use"),
    ]
    body = r.json()
    assert body["rows"] == 10
    assert all(e["message"] for e in body["errors"])
    assert counts(r) == (0, 0, 0, 0)
    assert "4111111111111111" not in r.text
    assert offers(db) == {} and levels(db) == {}


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("", "empty_file"),
        (HEADER, "no_rows"),
        ("supplier_code\nACME\n", "missing_column"),
        ("sku,colour\nA1,red\n", "unknown_column"),
        ("sku,sku\nA1,A1\n", "duplicate_column"),
        ("sku\nA1,extra\n", "column_count"),
        ('sku\n"A1\n', "malformed_csv"),
        ("sku\nA\x001\n", "invalid_text"),
    ],
)
def test_file_level_errors(world, content, code):
    assert [c for _, _, c in problems(check(world[0], content))] == [code]


def test_encoding_size_and_row_limits(world):
    manager, *_ = world
    error(check(manager, b"sku\n\xff\n"), 422, "encoding")
    r = check(manager, "sku\n" + "A1\n" * 100_001)
    assert problems(r) == [(100_002, None, "too_many_rows")]
    assert r.json()["rows"] == supply_csv.MAX_ROWS == 100_000
    manager.app.state.settings.max_upload_mb = 1
    big = "sku\n" + "A1\n" * 400_000
    error(check(manager, big), 413, "file_too_large")
    error(apply(manager, big), 413, "file_too_large")


def test_apply_is_all_or_nothing_and_replays(world, db):
    manager, store, a, b, suppliers = world
    good = HEADER + (
        f"a1,acme,AC-1,12,10.50,{CASE},,5,20,yes\nA1,BEST,,6,,,,,,\nB2,BEST,,1000,0,,,,,no\n"
    )
    body = error(apply(manager, good + "NOPE,,,,,,,,,\n"), 422, "supply_import_invalid")
    assert [(e["line"], e["code"]) for e in body["details"]["errors"]] == [(5, "unknown_sku")]
    assert body["details"]["rows"] == 4
    error(apply(manager, good, rows=4), 409, "supply_import_changed")
    assert offers(db) == {} and levels(db) == {} and expiry(db) == {"A1": None, "B2": None}
    assert audits(db, "supply.imported") == []

    checked = check(manager, good)
    assert counts(checked) == (3, 0, 1, 2) and offers(db) == {}
    batch_id = uuid4()
    r = apply(manager, good, batch_id=batch_id, name="january.csv")
    assert counts(r) == (3, 0, 1, 2)
    assert r.json()["batch_id"] == str(batch_id) and r.json()["rows"] == 3
    stored = {
        ("A1", "ACME"): ("AC-1", 12, 1050, CASE, True),  # the first supplier is preferred
        ("A1", "BEST"): (None, 6, None, None, False),
        ("B2", "BEST"): (None, 1000, 0, None, True),
    }
    assert offers(db) == stored
    assert levels(db) == {"A1": (5, 20)} and expiry(db) == {"A1": True, "B2": False}

    # one audit for the batch, and what a single edit records for every row
    (entry,) = audits(db, "supply.imported")
    assert (entry.entity_type, entry.entity_id) == ("supply_import", str(batch_id))
    assert entry.after["sha256"] == hashlib.sha256(good.encode()).hexdigest()
    assert (entry.after["rows"], entry.after["filename"]) == (3, "january.csv")
    added = audits(db, "supplier_product.added")
    assert {e.entity_id for e in added} == {str(a.id), str(b.id)} and len(added) == 3
    mine = next(e for e in added if e.after["supplier_id"] == suppliers["ACME"]["id"])
    assert mine.before is None
    assert mine.after == {
        "supplier_id": suppliers["ACME"]["id"],
        "supplier_sku": "AC-1",
        "pack_size": 12,
        "pack_cost_minor": 1050,
        "case_barcode": CASE,
        "is_preferred": True,
        "batch_id": str(batch_id),
    }
    (level,) = audits(db, "product.levels_updated")
    assert level.before == {"min_level": None, "reorder_level": None}
    assert (level.after["min_level"], level.after["reorder_level"]) == (5, 20)
    tracked = audits(db, "product.updated")
    assert {(e.before["track_expiry"], e.after["track_expiry"]) for e in tracked} == {
        (None, True),
        (None, False),
    }
    assert {e.after["sku"] for e in tracked} == {"A1", "B2"}

    # the same request again returns the first result, whatever changed since
    put_product(manager, suppliers["ACME"], a, pack_size=99)
    again = apply(manager, good, batch_id=batch_id)
    assert again.status_code == 200
    assert_replay(again.json(), r.json())
    assert offers(db)[("A1", "ACME")][1] == 99
    assert len(audits(db, "supply.imported")) == 1
    error(apply(manager, good, batch_id=batch_id, rows=2), 409, "idempotency_conflict")
    other = good.replace("AC-1", "AC-2")
    error(apply(manager, other, batch_id=batch_id), 409, "idempotency_conflict")


@pytest.mark.parametrize("failing", ["record_many", "record"])
def test_apply_rolls_back_rows_already_written(world, db, monkeypatch, failing):
    """A failure in the second chunk, or at the batch audit, leaves nothing behind."""
    manager, *_ = world
    monkeypatch.setattr(supply_csv, "WRITE_CHUNK", 1)
    real, calls = getattr(audit_service, failing), []

    def boom(*args, **kwargs):
        calls.append(1)
        if failing == "record" or len(calls) == 2:
            raise RuntimeError("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(audit_service, failing, boom)
    with pytest.raises(RuntimeError):
        apply(manager, HEADER + "A1,ACME,,1,,,,1,2,yes\nB2,ACME,,1,,,,1,2,yes\n")
    assert offers(db) == {} and levels(db) == {} and set(expiry(db).values()) == {None}
    assert audits(db, "supplier_product.added") == []


def test_empty_cells_change_nothing(world, db):
    manager, *_ = world
    full = HEADER + f"A1,ACME,AC-1,12,10.50,{CASE},yes,5,20,yes\n"
    assert apply(manager, full).status_code == 200
    before = (offers(db), levels(db), expiry(db))
    trail = len(audits(db, "supplier_product.updated"))
    for same in (HEADER + "A1,ACME,,,,,,,,\n", "sku,supplier_code\nA1,ACME\n", "sku\nA1\n", full):
        assert counts(apply(manager, same)) == (0, 0, 0, 0)
        assert (offers(db), levels(db), expiry(db)) == before
    assert len(audits(db, "supplier_product.updated")) == trail  # nor is anything logged

    # one cell changes one value; one level is enough once both are known
    assert counts(apply(manager, HEADER + "A1,ACME,,,9,,,,30,\n")) == (0, 1, 1, 0)
    assert offers(db)[("A1", "ACME")] == ("AC-1", 12, 900, CASE, True)
    assert levels(db) == {"A1": (5, 30)}
    assert counts(apply(manager, "sku,track_expiry\nA1,INHERIT\n")) == (0, 0, 0, 1)
    assert expiry(db)["A1"] is None
    assert problems(check(manager, "sku,min_level\nA1,31\n")) == [
        (2, "min_level", "levels_invalid")
    ]


def test_export_round_trips(world, db, clock):
    manager, store, a, b, suppliers = world
    make_product(db, clock, store, sku="-DASH")
    make_product(db, clock, store, sku="NOTHING")
    acme, best, old = (suppliers[c] for c in ("ACME", "BEST", "OLD"))
    content = HEADER + (
        f'A1,ACME,"=1+1, ""x""",12,10.50,{CASE},,5,20,yes\n'
        "A1,BEST,'=quoted,6,,,,,,\n"
        "-DASH,ACME,ميم,1,0,,no,,,no\n"
        "B2,,,,,,,1,2,\n"
    )
    assert apply(manager, content).status_code == 200
    # a stored choice of an inactive supplier must survive the round trip too
    put_product(manager, old, b, pack_size=3)
    put_product(manager, best, b, pack_size=3, is_preferred=True)
    body = {"code": "BEST", "name": "BEST Ltd", "active": False}
    assert manager.put(f"/api/suppliers/{best['id']}", json=body).status_code == 200

    r = manager.get(EXPORT)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert "supply.csv" in r.headers["content-disposition"]
    head, *lines = r.text.splitlines(keepends=True)
    assert head == "\ufeff" + HEADER.replace("\n", "\r\n")
    # where the database's collation puts "-DASH" does not matter
    dash = "'-DASH,ACME,ميم,1,0.00,,no,,,no\r\n"
    assert lines.count(dash) == 1
    lines.remove(dash)
    assert "".join(lines) == (
        f'A1,ACME,"\'=1+1, ""x""",12,10.50,{CASE},yes,5,20,yes\r\n'
        "A1,BEST,'=quoted,6,,,no,5,20,yes\r\n"
        "B2,BEST,,3,,,,1,2,inherit\r\n"
        "B2,OLD,,3,,,no,1,2,inherit\r\n"
    )
    before = (offers(db), levels(db), expiry(db))
    assert before[0][("B2", "BEST")][-1] is True
    again = apply(manager, r.content)
    assert counts(again) == (0, 0, 0, 0) and again.json()["rows"] == 5
    assert (offers(db), levels(db), expiry(db)) == before
    assert manager.get(EXPORT).text == r.text


def test_export_lists_products_with_levels_only_and_pages(world, db, clock, monkeypatch):
    manager, store, a, b, suppliers = world
    monkeypatch.setattr(supply_csv, "EXPORT_CHUNK", 1)
    put_supply(manager, b, levels={"min_level": 1, "reorder_level": 2})
    put_product(manager, suppliers["ACME"], a)
    lines = manager.get(EXPORT).text.splitlines()
    assert lines[1:] == ["A1,ACME,,12,,,yes,,,inherit", "B2,,,,,,,1,2,inherit"]


def test_two_preferred_for_one_product_refused(world, db):
    manager, *_ = world
    twice = HEADER + "A1,ACME,,1,,,yes,,,\nA1,BEST,,1,,,yes,,,\n"
    assert problems(check(manager, twice)) == [(3, "preferred", "two_preferred")]
    error(apply(manager, twice), 422, "supply_import_invalid")
    assert offers(db) == {}


def test_preferred_moves_inside_one_file(world, db):
    manager, *_ = world
    assert apply(manager, HEADER + "A1,ACME,,1,,,,,,\nA1,BEST,,1,,,,,,\n").status_code == 200
    assert preferred(db) == {("A1", "ACME")}
    # in either order, and without naming the one that loses it
    move = "sku,supplier_code,preferred\n"
    assert counts(apply(manager, move + "A1,BEST,yes\nA1,ACME,no\n")) == (0, 2, 0, 0)
    assert preferred(db) == {("A1", "BEST")}
    assert counts(apply(manager, move + "A1,ACME,yes\n")) == (0, 2, 0, 0)
    assert preferred(db) == {("A1", "ACME")}
    lost = [e for e in audits(db, "supplier_product.updated") if e.before["is_preferred"]]
    assert len(lost) == 2 and not any(e.after["is_preferred"] for e in lost)
    assert counts(apply(manager, move + "A1,ACME,no\n")) == (0, 1, 0, 0)
    assert preferred(db) == set()


def test_first_supplier_becomes_preferred_as_in_single_edits(world, db):
    manager, *_ = world
    file = HEADER + (
        "A1,OLD,,1,,,,,,\n"  # first, but inactive: nobody
        "A1,ACME,,1,,,,,,\n"
        "B2,ACME,,1,,,,,,\n"  # first, but another is chosen
        "B2,BEST,,1,,,yes,,,\n"
    )
    assert apply(manager, file).status_code == 200
    assert preferred(db) == {("B2", "BEST")}


def test_case_barcodes_are_judged_on_the_whole_file(world, db):
    manager, *_ = world
    head = "sku,supplier_code,pack_size,case_barcode\n"
    assert apply(manager, head + "A1,ACME,12,C-1\nB2,ACME,6,C-2\n").status_code == 200
    swap = apply(manager, head + "A1,ACME,,C-2\nB2,ACME,,C-1\n")
    assert counts(swap) == (0, 2, 0, 0)
    assert offers(db)[("A1", "ACME")][3] == "C-2" and offers(db)[("B2", "ACME")][3] == "C-1"

    # shared by two suppliers of one product in one pack size, also when both change together
    assert apply(manager, head + "A1,BEST,12,C-2\n").status_code == 200
    assert problems(check(manager, head + "A1,ACME,24,\n")) == [
        (2, "case_barcode", "case_pack_size")
    ]
    assert counts(apply(manager, head + "A1,ACME,24,\nA1,BEST,24,\n")) == (0, 2, 0, 0)
    # never by two products: not with a row outside the file, nor inside it
    assert problems(check(manager, head + "B2,BEST,1,C-2\n")) == [
        (2, "case_barcode", "code_in_use")
    ]
    assert problems(check(manager, head + "A1,OLD,1,NEW\nB2,BEST,1,new\n")) == [
        (3, "case_barcode", "code_in_use")
    ]


def test_a_bad_cell_does_not_blame_other_rows(world):
    manager, *_ = world
    head = "sku,supplier_code,pack_size,case_barcode\n"
    assert apply(manager, head + "A1,ACME,12,C-1\nB2,ACME,6,C-2\n").status_code == 200
    swap = "sku,supplier_code,supplier_sku,case_barcode\n"
    found = problems(check(manager, swap + f"A1,ACME,{'s' * 61},C-2\nB2,ACME,,C-1\n"))
    assert found == [(2, "supplier_sku", "supplier_field_too_long")]


def test_levels_and_expiry_repeated_per_supplier_must_agree(world, db):
    manager, *_ = world
    same = HEADER + "A1,ACME,,1,,,,5,20,yes\nA1,BEST,,1,,,,5,20,YES\nA1,,,,,,,,,\n"
    assert problems(check(manager, same)) == []
    differ = HEADER + "A1,ACME,,1,,,,5,20,yes\nA1,BEST,,1,,,,6,21,no\n"
    assert problems(check(manager, differ)) == [
        (3, "min_level", "conflicting_values"),
        (3, "reorder_level", "conflicting_values"),
        (3, "track_expiry", "conflicting_values"),
    ]
    assert apply(manager, "sku,min_level,reorder_level\nA1,5,\nA1,,20\n").status_code == 200
    assert levels(db) == {"A1": (5, 20)}


def test_columns_need_their_permission(world, db, clock, client_as):
    manager, store, a, b, suppliers = world
    file = HEADER + "A1,ACME,,12,10.50,,,,,yes\n"
    assert apply(manager, file).status_code == 200
    buyer = buyer_with(db, clock, store, client_as, Permission.SUPPLIERS_MANAGE)
    assert problems(check(buyer, file)) == [
        (1, "pack_cost", "forbidden_column"),
        (1, "track_expiry", "forbidden_column"),
    ]
    error(apply(buyer, file), 422, "supply_import_invalid")

    # their export leaves both out, and imports back
    exported = buyer.get(EXPORT)
    assert "pack_cost" not in exported.text and "10.50" not in exported.text
    assert "track_expiry" not in exported.text
    assert counts(apply(buyer, exported.content)) == (0, 0, 0, 0)
    assert offers(db)[("A1", "ACME")][2] == 1050

    # as in a single edit: a new pack size would change a cost they cannot see
    sizes = "sku,supplier_code,pack_size\n"
    assert problems(check(buyer, sizes + "A1,ACME,6\n")) == [
        (2, "pack_size", "forbidden_pack_size")
    ]
    assert counts(apply(buyer, sizes + "A1,ACME,12\nB2,ACME,6\n")) == (1, 0, 0, 0)
    assert counts(apply(buyer, sizes + "B2,ACME,7\n")) == (0, 1, 0, 0)

    editor = buyer_with(db, clock, store, client_as, Permission.CATALOGUE_EDIT)
    for refused in (check(editor, "sku\nA1\n"), apply(editor, "sku\nA1\n"), editor.get(EXPORT)):
        error(refused, 403, "forbidden")


def test_pack_cost_follows_the_currency_exponent(db, clock, client_as):
    store = make_store(db, clock, currency_code="IQD", currency_exponent=0)
    manager = client_as("manager")
    make_product(db, clock, store, sku="A1")
    new_supplier(manager)
    head = "sku;supplier_code;pack_size;pack_cost\n"
    assert problems(check(manager, head + "A1;ACME;1;1,000\n")) == [
        (2, "pack_cost", "pack_cost_invalid")
    ]
    assert apply(manager, head + "A1;ACME;١٢;1000\n").status_code == 200
    assert offers(db)[("A1", "ACME")][1:3] == (12, 1000)
    assert ",1000," in manager.get(EXPORT).text


def big_file(prefix, rows):
    lines = [
        f"{prefix}{i // 2},{'ACME' if i % 2 else 'BEST'},S-{i},{i % 24 + 1},{i}.25,"
        f"{prefix}-CASE-{i},,{i // 2},{i // 2 + 5},yes"
        for i in range(rows)
    ]
    return (HEADER + "\n".join(lines) + "\n").encode()


def bulk_products(db, clock, store, prefix, count):
    first = make_product(db, clock, store, sku=f"{prefix}0")
    db.execute(
        text(
            "insert into products (id, sku, name, unit_type, tax_class_id, status, search_text,"
            " created_at, updated_at) select gen_random_uuid(), :p || i, name, unit_type,"
            " tax_class_id, status, lower(:p || i), created_at, updated_at"
            " from products, generate_series(1, :n) i where id = :id"
        ),
        {"p": prefix, "n": count - 1, "id": first.id},
    )


def test_query_count_does_not_grow_with_rows(world, db, clock):
    manager, store, *_ = world
    ctx = full_ctx(db, clock, store.id)
    seen = {}
    for prefix, rows in (("S", 40), ("L", 2000)):
        bulk_products(db, clock, store, prefix, rows // 2)
        data = big_file(prefix, rows)
        n_check, report = count_statements(db, lambda d=data: supply_csv.check_supply(ctx, d))
        assert (report.rows, report.errors) == (rows, [])
        n_apply, result = count_statements(
            db,
            lambda d=data, n=rows: supply_csv.apply_supply(
                ctx, d, batch_id=uuid4(), expected_rows=n
            ),
        )
        assert result.offers_added == rows and result.levels_changed == rows // 2
        n_again, _ = count_statements(db, lambda d=data: supply_csv.check_supply(ctx, d))
        seen[rows] = (n_check, n_apply, n_again)
    assert seen[40] == seen[2000], seen
    assert max(seen[40]) < 35


# ---- on committed data ----------------------------------------------------------------------


@pytest.fixture
def committed(owner_engine, clock):
    """A committed store with two products, each sold by CONSUP-A (preferred) and CONSUP-B."""
    ids: dict = {}
    skus = ["CONSUP-1", "CONSUP-2"]
    try:
        with Session(owner_engine) as setup:
            store = make_store(setup, clock, code="CONSUP")
            ids["store"] = store.id
            ctx = system_ctx(setup, clock, store.id)
            ids["products"] = [make_product(setup, clock, store, sku=sku).id for sku in skus]
            ids["suppliers"] = [
                service.create_supplier(ctx, service.SupplierIn(code=c, name=c)).id
                for c in ("CONSUP-A", "CONSUP-B")
            ]
            for product_id, code in zip(ids["products"], ("CON-1", "CON-2"), strict=True):
                for supplier_id in ids["suppliers"]:
                    body = service.SupplierProductIn(
                        pack_size=1, case_barcode=code, expected_updated_at=None
                    )
                    service.put_supplier_product(ctx, supplier_id, product_id, body)
            setup.commit()
        yield ids
    finally:
        purge_store(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])
        with owner_engine.begin() as conn:
            conn.execute(text("delete from suppliers where code like 'CONSUP-%'"))
        assert_purged(owner_engine, ids.get("store"), skus=skus, tax_codes=["STD"])


# product 1 changes hands and gives up its case barcode, which product 2 takes
IMPORT = (
    b"sku,supplier_code,case_barcode,preferred,min_level,reorder_level,track_expiry\n"
    b"CONSUP-2,CONSUP-A,CON-1,,,,yes\n"
    b"CONSUP-2,CONSUP-B,CON-1,,,,\n"
    b"CONSUP-1,CONSUP-A,CON-9,,3,4,yes\n"
    b"CONSUP-1,CONSUP-B,CON-9,yes,,,\n"
)


@pytest.mark.parametrize("edit", ["case", "preferred", "levels"])
@pytest.mark.parametrize("import_first", [True, False], ids=["import_first", "edit_first"])
def test_an_edit_and_an_import_wait_for_each_other(
    committed, app_engine, clock, import_first, edit
):
    """The second waits, then judges the rules on what the first left: no deadlock, one
    preferred supplier, a case barcode on one product."""
    first_product, second_product = committed["products"]
    supplier_a, supplier_b = committed["suppliers"]

    def run_import(session):
        ctx = full_ctx(session, clock, committed["store"])
        supply_csv.apply_supply(ctx, IMPORT, batch_id=uuid4(), expected_rows=4)

    def run_edit(session):
        ctx = full_ctx(session, clock, committed["store"])
        if edit == "levels":
            data = service.SupplyIn(
                levels=service.LevelsBody(min_level=1, reorder_level=2), track_expiry=False
            )
            service.set_supply(ctx, first_product, data)
            return
        body = service.SupplierProductIn(
            pack_size=1,
            case_barcode="CON-1",
            is_preferred=True if edit == "preferred" else None,
            expected_updated_at=clock.now(),
        )
        service.put_supplier_product(ctx, supplier_a, first_product, body)

    steps = [run_import, run_edit] if import_first else [run_edit, run_import]
    outcome: list[object] = []

    def second() -> None:
        try:
            with Session(app_engine) as s:
                steps[1](s)
                s.commit()
                outcome.append("saved")
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(exc)

    thread = threading.Thread(target=second)
    with Session(app_engine) as s:
        steps[0](s)
        thread.start()
        thread.join(timeout=0.7)
        assert thread.is_alive(), outcome or "the second must wait"
        s.commit()
    thread.join(timeout=30)
    (result,) = outcome
    if import_first and edit != "levels":
        # the import gave the code to the other product
        assert isinstance(result, Conflict), result
        assert result.details == {"kind": "case", "reason": "product"}
    else:
        assert result == "saved", result

    with Session(app_engine) as s:
        rows = s.scalars(select(SupplierProduct)).all()
        chosen = {(r.product_id, r.supplier_id) for r in rows if r.is_preferred}
        assert chosen == {(first_product, supplier_b), (second_product, supplier_a)}
        assert {(r.product_id, r.case_barcode) for r in rows} == {
            (first_product, "CON-9"),
            (second_product, "CON-1"),
        }
        last = (1, 2) if import_first and edit == "levels" else (3, 4)
        assert levels(s) == {"CONSUP-1": last}


def test_supplier_cannot_be_deactivated_under_an_import(committed, app_engine, clock):
    """Making a supplier preferred holds its row, as a single edit does."""
    with Session(app_engine) as s, Session(app_engine) as other:
        ctx = full_ctx(s, clock, committed["store"])
        supply_csv.apply_supply(ctx, IMPORT, batch_id=uuid4(), expected_rows=4)
        other.execute(text("set local lock_timeout = '200ms'"))
        with pytest.raises(Exception, match="lock timeout"):
            other.execute(
                select(Supplier.id)
                .where(Supplier.id == committed["suppliers"][1])
                .with_for_update()
            )
        s.rollback()


def test_a_second_apply_of_a_batch_waits_then_replays(committed, app_engine, clock):
    batch_id = uuid4()
    results: list = []

    def run(session):
        ctx = full_ctx(session, clock, committed["store"])
        done = supply_csv.apply_supply(ctx, IMPORT, batch_id=batch_id, expected_rows=4)
        results.append(done)
        session.commit()

    def twin() -> None:
        with Session(app_engine) as s:
            run(s)

    thread = threading.Thread(target=twin)
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        results.append(supply_csv.apply_supply(ctx, IMPORT, batch_id=batch_id, expected_rows=4))
        thread.start()
        time.sleep(0.5)
        assert len(results) == 1
        s.commit()
    thread.join(timeout=30)
    assert len(results) == 2 and results[0].replayed_at is None
    assert results[1] == dataclasses.replace(results[0], replayed_at=clock.now())
    assert results[0].offers_changed == 4


@pytest.mark.parametrize(
    ("path", "lines"), [(EXPORT, 5), ("/api/catalogue/export.csv", 3)], ids=["supply", "products"]
)
def test_exports_work_on_the_apps_own_sessions(
    committed, owner_engine, settings, clock, monkeypatch, path, lines
):
    """Nothing overridden: the request's session is committed and closed before the body goes
    out, so whatever the body still needs must not hang on it."""
    monkeypatch.setattr(supply_csv, "EXPORT_CHUNK", 1)
    with Session(owner_engine) as s:
        username = make_user(s, clock, s.get(Store, committed["store"])).username
        s.commit()
    app = create_app(settings, clock=clock)
    with TestClient(app) as client:
        login(client, username)
        r = client.get(path)
        assert r.status_code == 200, r.text
        assert len(r.text.splitlines()) == lines and "CONSUP-2" in r.text
        assert app.state.engine.pool.checkedout() == 0


def test_a_supply_and_a_catalogue_import_do_not_deadlock(committed, app_engine, clock, monkeypatch):
    """The catalogue import starts when the supply import has written product 2's levels and is
    about to lock product 1: without a shared lock each would wait for the other."""
    supply = b"sku,min_level,reorder_level,track_expiry\nCONSUP-1,,,yes\nCONSUP-2,1,2,\n"
    products = b"sku,name,brand\nCONSUP-1,One,New\nCONSUP-2,Two,New\n"
    outcome: list[object] = []

    def catalogue_import() -> None:
        try:
            with Session(app_engine) as s:
                ctx = full_ctx(s, clock, committed["store"])
                outcome.append(import_products(ctx, products, dry_run=False).updates)
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(exc)

    thread = threading.Thread(target=catalogue_import)
    real = supply_csv._write_expiry

    def meanwhile(*args, **kwargs):
        thread.start()
        thread.join(timeout=0.7)
        assert thread.is_alive(), outcome
        return real(*args, **kwargs)

    monkeypatch.setattr(supply_csv, "_write_expiry", meanwhile)
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        supply_csv.apply_supply(ctx, supply, batch_id=uuid4(), expected_rows=2)
        s.commit()
    thread.join(timeout=30)
    assert outcome == [2]
    with Session(app_engine) as s:
        rows = s.execute(select(Product.sku, Product.brand, Product.track_expiry)).all()
        assert sorted(rows) == [("CONSUP-1", "New", True), ("CONSUP-2", "New", None)]


def test_a_supply_import_waits_for_a_catalogue_import(committed, app_engine, clock):
    done: list[int] = []

    def supply_import() -> None:
        with Session(app_engine) as s:
            ctx = full_ctx(s, clock, committed["store"])
            result = supply_csv.apply_supply(ctx, IMPORT, batch_id=uuid4(), expected_rows=4)
            s.commit()
            done.append(result.offers_changed)

    thread = threading.Thread(target=supply_import)
    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        import_products(ctx, b"sku,name\nCONSUP-1,One\n", dry_run=False)
        thread.start()
        thread.join(timeout=0.7)
        assert thread.is_alive()
        s.commit()
    thread.join(timeout=30)
    assert done == [4]


def test_products_can_be_sold_while_an_import_is_uncommitted(committed, app_engine, clock):
    """Only a product whose expiry tracking really changes is held, not its neighbours."""
    content = (
        b"sku,supplier_code,supplier_sku,min_level,reorder_level,track_expiry\n"
        b"CONSUP-1,,,,,yes\nCONSUP-2,CONSUP-A,S-7,3,4,inherit\n"
    )
    tracked, plain = committed["products"]

    def sell(product_id):
        with Session(app_engine) as till:
            till.execute(text("set local lock_timeout = '300ms'"))
            ctx = full_ctx(till, clock, committed["store"])
            stock.record_movement(
                ctx,
                product_id=product_id,
                movement_type=MovementType.SOLD,
                quantity_delta=-1,
                reason=None,
            )
            till.rollback()

    with Session(app_engine) as s:
        ctx = full_ctx(s, clock, committed["store"])
        supply_csv.apply_supply(ctx, content, batch_id=uuid4(), expected_rows=2)
        sell(plain)
        with pytest.raises(OperationalError, match="lock timeout"):
            sell(tracked)
        s.rollback()


def test_a_replay_is_for_the_store_not_the_user(world, db, clock, client_as):
    manager, store, *_ = world
    file = HEADER + "A1,ACME,,1,,,,,,\n"
    batch_id = uuid4()
    first = apply(manager, file, batch_id=batch_id)
    assert first.status_code == 200, first.text
    again = apply(client_as("manager"), file, batch_id=batch_id)
    assert again.status_code == 200
    assert_replay(again.json(), first.json())

    elsewhere = make_store(db, clock, code="OTHER")
    user = make_user(db, clock, elsewhere)
    stranger = TestClient(manager.app)
    login(stranger, user.username)
    error(apply(stranger, file, batch_id=batch_id), 409, "idempotency_conflict")
    assert len(audits(db, "supply.imported")) == 1
