"""Customers: enrolment at the till, exact lookups, the back office and personal-data rights."""

import json
from datetime import timedelta
from uuid import UUID

from factories import make_product, system_ctx
from sqlalchemy import select
from test_markdowns import sticker
from test_sales import add, cash, complete, err, product, setup

from supermarket.audit.models import AuditLog
from supermarket.checkout.rules import is_card_number
from supermarket.checkout.sale_models import Sale
from supermarket.customers import service as customers
from supermarket.customers.models import Customer
from supermarket.pricing import codes

LOOKUP = "/api/till/customers/lookup"
ENROL = "/api/till/customers"


def enrol(client, **body):
    body.setdefault("name", "Layla Hassan")
    body.setdefault("email_receipts", False)
    body.setdefault("marketing_consent", False)
    r = client.post(ENROL, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def lookup(client, **body):
    r = client.post(LOOKUP, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def attach(client, customer_id):
    r = client.post("/api/baskets/current/customer", json={"customer_id": customer_id})
    assert r.status_code == 200, r.text
    return r.json()


def audit_text(db) -> str:
    db.expire_all()
    rows = db.scalars(select(AuditLog)).all()
    return json.dumps(
        [[r.action, r.before, r.after, r.reason, r.entity_id] for r in rows], ensure_ascii=False
    )


def test_phone_lookup_exact_digits_only(client, db, clock):
    setup(db, clock, client)
    c = enrol(client, phone="+44 7700 900123")
    assert lookup(client, phone="447700900123") == [
        {"id": c["id"], "name": "Layla Hassan", "phone_last4": "0123"}
    ]
    assert lookup(client, phone="(44) 7700-900123")[0]["id"] == c["id"]  # same digits
    assert lookup(client, phone="07700900123") == []  # other digits
    assert lookup(client, phone="7700900123") == []  # a partial number
    err(client.post(LOOKUP, json={"phone": "0123"}), 422, "phone_invalid")
    err(client.post(LOOKUP, json={}), 422, "contact_required")


def test_lookup_returns_name_and_last4_only(client, db, clock):
    setup(db, clock, client)
    c = enrol(
        client,
        phone="0790 123 4567",
        email="Layla@Example.com",
        card_code="mc123456",
        marketing_consent=True,
    )
    assert c == {"id": c["id"], "name": "Layla Hassan", "phone_last4": "4567"}
    for found in (lookup(client, phone="07901234567"), lookup(client, card_code=" MC123456 ")):
        assert found == [{"id": c["id"], "name": "Layla Hassan", "phone_last4": "4567"}]
    stored = db.get(Customer, c["id"])
    assert (stored.email, stored.card_code, stored.phone_digits) == (
        "layla@example.com",
        "MC123456",
        "07901234567",
    )
    # at most five matches, and never by e-mail or name
    for i in range(6):
        enrol(client, name=f"Twin {i}", phone="0790 999 0000")
    assert len(lookup(client, phone="07909990000")) == 5
    err(client.post(LOOKUP, json={"email": "layla@example.com"}), 422, "invalid_request")


def test_enrol_validation(client, db, clock):
    setup(db, clock, client)
    base = {"name": "Sam", "email_receipts": False, "marketing_consent": False}
    for body, code in (
        ({"phone": "0770#900123"}, "phone_invalid"),
        ({"phone": "123456"}, "phone_invalid"),
        ({"phone": "1" * 16}, "phone_invalid"),
        ({"phone": "+" + "1 " * 11}, "phone_invalid"),  # over 20 characters
        ({"email": "not-an-email"}, "email_invalid"),
        ({"email": "a@b"}, "email_invalid"),
        ({"email": "x" * 250 + "@a.io"}, "email_invalid"),
        ({"card_code": "AB12"}, "card_code_invalid"),
        ({"card_code": "AB-12345"}, "card_code_invalid"),
        ({"card_code": "A" * 21}, "card_code_invalid"),
        ({"card_code": "4111111111111111"}, "card_code_invalid"),  # a payment card number
        ({"phone": "378 282246310005"}, "phone_invalid"),  # 15 digits passing Luhn
        ({"phone": "4111 1111 1111 9"}, "phone_invalid"),
        ({"phone": "+4111 1111 1111 1111"}, "phone_invalid"),  # 16 digits: no phone
        ({}, "contact_required"),
        ({"phone": " ", "email": ""}, "contact_required"),
    ):
        err(client.post(ENROL, json=base | body), 422, code)
    err(client.post(ENROL, json=base | {"name": " ", "phone": "07700900123"}), 422, "name_invalid")
    err(
        client.post(ENROL, json=base | {"name": "N" * 81, "phone": "07700900123"}),
        422,
        "name_invalid",
    )
    err(
        client.post(ENROL, json=base | {"name": "4111 1111 1111 1111", "phone": "07700900123"}),
        422,
        "card_number",
    )
    assert db.scalars(select(Customer)).all() == []


def test_card_code_clashing_with_barcode_refused(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    make_product(db, clock, store, sku="MILK", barcodes=["036000291452"])
    body = {"name": "Sam", "email_receipts": False, "marketing_consent": False}
    # a product barcode, in any of its GTIN forms
    for code in ("036000291452", "0036000291452", "00036000291452"):
        e = err(client.post(ENROL, json=body | {"card_code": code}), 409, "code_in_use")
        assert e["details"] == {"kind": "product"}
    # a markdown sticker
    p = product(db, clock, store, "YOGHURT", "2.00")
    _, (sticker_code,) = sticker(db, clock, store, p, "1.00")
    while is_card_number(sticker_code):  # one in ten looks like a bank card: refused for that
        _, (sticker_code,) = sticker(db, clock, store, p, "1.00")
    e = err(client.post(ENROL, json=body | {"card_code": sticker_code}), 409, "code_in_use")
    assert e["details"] == {"kind": "markdown"}
    # another member's card
    enrol(client, card_code="MEMBER01")
    e = err(client.post(ENROL, json=body | {"card_code": "member01"}), 409, "code_in_use")
    assert e["details"] == {"kind": "member_card"}
    # and the other way round: a barcode cannot take a member card's code
    assert codes.code_in_use(db, "member01") == "member_card"
    manager = client_as("manager")
    r = manager.post(f"/api/products/{p.id}/barcodes", json={"code": "MEMBER01"})
    e = err(r, 409, "code_in_use")
    assert e["details"] == {"kind": "member_card"}
    # a numeric card is matched in its GTIN forms too
    enrol(client, card_code="96385074")
    assert codes.code_in_use(db, "00000096385074") == "member_card"
    r = manager.post(f"/api/products/{p.id}/barcodes", json={"code": "0000096385074"})
    err(r, 409, "code_in_use")


def test_audit_rows_hold_no_phone_or_email(client, db, clock, client_as):
    setup(db, clock, client)
    c = enrol(
        client,
        name="Layla Hassan",
        phone="+44 7700 900123",
        email="layla@example.com",
        card_code="LOYAL98765",
    )
    lookup(client, phone="447700900123")
    attach(client, c["id"])
    manager = client_as("manager")
    r = manager.put(
        f"/api/customers/{c['id']}",
        json={
            "name": "Layla H",
            "phone": "+44 7700 900124",
            "email": "layla2@example.com",
            "card_code": "LOYAL98766",
            "email_receipts": True,
            "marketing_consent": True,
        },
    )
    assert r.status_code == 200, r.text
    assert manager.post(f"/api/customers/{c['id']}/export").status_code == 200
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked to be forgotten"})
    assert r.status_code == 200, r.text
    text = audit_text(db)
    for secret in (
        "Layla",
        "7700",
        "900123",
        "900124",
        "example.com",
        "LOYAL98765",
        "LOYAL98766",
        "LOYAL",
    ):
        assert secret not in text, secret
    actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.occurred_at))]
    for action in (
        "customer.create",
        "basket.customer_attach",
        "customer.update",
        "customer.export",
        "customer.delete",
    ):
        assert action in actions
    created = db.scalar(select(AuditLog).where(AuditLog.action == "customer.create"))
    assert created.after == {
        "fields": ["card_code", "email", "name", "phone"],
        "card_code": "•••• 8765",
    }
    updated = db.scalar(select(AuditLog).where(AuditLog.action == "customer.update"))
    assert updated.after["fields"] == [
        "card_code",
        "email",
        "email_receipts",
        "marketing_consent",
        "name",
        "phone",
    ]
    assert updated.after["card_code"] == "•••• 8766"
    assert codes.mask_code("ABC12345") == "•••• 2345"
    assert codes.mask_code("ABCDEFGHIJKLMNOP1234") == "•••• 1234"  # length is not revealed


def test_delete_anonymises_but_keeps_sales(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    c = enrol(client, phone="07700900123", email="a@b.co", card_code="CARD1234")
    attach(client, c["id"])
    basket = add(client, p)
    r = complete(client, basket, [cash(200)])
    assert r.status_code == 201, r.text
    sale_id = r.json()["id"]
    manager = client_as("manager")
    err(
        manager.post(f"/api/customers/{c['id']}/delete", json={"reason": " "}),
        422,
        "reason_invalid",
    )
    err(
        manager.post(
            f"/api/customers/{c['id']}/delete", json={"reason": "card 4111 1111 1111 1111"}
        ),
        422,
        "card_number",
    )
    r = manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "asked"})
    assert r.status_code == 200, r.text
    db.expire_all()
    row = db.get(Customer, c["id"])
    assert row.deleted_at is not None
    assert (row.name, row.phone, row.phone_digits, row.email, row.card_code) == (None,) * 5
    assert (row.marketing_consent, row.email_receipts) == (False, False)
    assert db.get(Sale, sale_id).customer_id == row.id  # the sale keeps its customer
    err(
        manager.post(f"/api/customers/{c['id']}/delete", json={"reason": "again"}),
        409,
        "customer_deleted",
    )
    r = manager.get(f"/api/customers/{c['id']}")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["deleted"] is True
    assert (got["name"], got["phone"], got["email"], got["card_code"]) == (None,) * 4
    assert lookup(client, phone="07700900123") == []
    assert lookup(client, card_code="CARD1234") == []
    r = manager.post("/api/customers/search", json={"q": "a@b.co"})
    assert r.status_code == 200 and r.json()["items"] == []
    history = manager.get(f"/api/customers/{c['id']}/history").json()
    assert [h["sale_id"] for h in history["items"]] == [sale_id]
    r = manager.put(f"/api/customers/{c['id']}", json={"name": "Back"})
    err(r, 409, "customer_deleted")
    err(
        client.post("/api/baskets/current/customer", json={"customer_id": c["id"]}),
        409,
        "customer_deleted",
    )
    # its card code is free again
    enrol(client, card_code="CARD1234")


def test_export_contains_profile_and_history(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    c = enrol(client, phone="07700900123", email="a@b.co", card_code="CARD1234")
    attach(client, c["id"])
    r = complete(client, add(client, p), [cash(200)])
    assert r.status_code == 201, r.text
    manager = client_as("manager")
    r = manager.post(f"/api/customers/{c['id']}/export")
    assert r.status_code == 200, r.text
    data = r.json()
    profile = data["profile"]
    assert profile["id"] == c["id"]
    assert (profile["name"], profile["phone"], profile["email"], profile["card_code"]) == (
        "Layla Hassan",
        "07700900123",
        "a@b.co",
        "CARD1234",
    )
    assert (profile["email_receipts"], profile["marketing_consent"]) == (False, False)
    (sale,) = data["sales"]
    assert sale["total_minor"] == 200 and sale["receipt_code"].startswith("T1-")
    assert data["sales_summary"] == {"count": 1, "total_minor": 200}
    assert data["points_ledger"] == [] and data["stored_value_accounts"] == []
    exported = db.scalar(select(AuditLog).where(AuditLog.action == "customer.export"))
    assert exported.entity_id == c["id"]


def test_back_office_get_update_search_and_history(client, db, clock, client_as):
    setup(db, clock, client)
    a = enrol(client, name="Amira Saleh", phone="07700 900123", card_code="AMIRA001")
    b = enrol(client, name="Amir Khan", email="amir@khan.io")
    enrol(client, name="Zaid", phone="07700900999")
    manager = client_as("manager")

    def search(q, cursor=None):
        r = manager.post("/api/customers/search", json={"q": q, "cursor": cursor})
        assert r.status_code == 200, r.text
        return r.json()

    assert {i["id"] for i in search("amir")["items"]} == {a["id"], b["id"]}  # name prefix
    assert [i["id"] for i in search("07700 900123")["items"]] == [a["id"]]  # phone digits
    assert [i["id"] for i in search("AMIR@KHAN.IO")["items"]] == [b["id"]]  # e-mail
    assert [i["id"] for i in search("amira001")["items"]] == [a["id"]]  # card code
    found = search("amira001")["items"][0]
    assert found["card_code"] == "•••• A001" and found["phone"] == "07700 900123"
    assert search("mira")["items"] == []  # a prefix, not a substring
    assert search("am%")["items"] == []  # LIKE wildcards are literal
    everyone = search("")
    assert len(everyone["items"]) == 3
    r = manager.get(f"/api/customers/{a['id']}")
    assert r.status_code == 200 and r.json()["card_code"] == "•••• A001"
    assert r.json()["deleted"] is False
    r = manager.put(f"/api/customers/{a['id']}", json={"email": "amira@x.io", "card_code": None})
    assert r.status_code == 200, r.text
    assert (r.json()["email"], r.json()["card_code"], r.json()["phone"]) == (
        "amira@x.io",
        None,
        "07700 900123",
    )
    r = manager.put(f"/api/customers/{b['id']}", json={"email": None})
    err(r, 422, "contact_required")
    r = manager.put(f"/api/customers/{b['id']}", json={"card_code": "AMIRA001"})
    assert r.status_code == 200, r.text  # freed by the earlier update
    r = manager.post(
        "/api/customers",
        json={"phone": "07700 900555", "email_receipts": True, "marketing_consent": False},
    )
    assert r.status_code == 201, r.text
    assert r.json()["name"] is None
    assert manager.get(f"/api/customers/{a['id']}/history").json() == {
        "items": [],
        "next_cursor": None,
    }


def test_history_pages_newest_first(client, db, clock, client_as):
    store, _, _ = setup(db, clock, client)
    p = product(db, clock, store, "SODA", "2.00")
    c = enrol(client, phone="07700900123")
    ids = []
    for _ in range(3):
        attach(client, c["id"])
        r = complete(client, add(client, p), [cash(200)])
        assert r.status_code == 201, r.text
        ids.append(db.scalars(select(Sale.id).order_by(Sale.id.desc())).first())
        clock.advance(timedelta(minutes=1))
    manager = client_as("manager")
    ctx = system_ctx(db, clock, store.id)
    page = customers.customer_history(ctx, UUID(c["id"]), None, limit=2)
    assert [s.sale_id for s in page.items] == [ids[2], ids[1]]
    rest = customers.customer_history(ctx, UUID(c["id"]), page.next_cursor, limit=2)
    assert [s.sale_id for s in rest.items] == [ids[0]] and rest.next_cursor is None
    r = manager.get(f"/api/customers/{c['id']}/history")
    assert [h["sale_id"] for h in r.json()["items"]] == [str(i) for i in reversed(ids)]


def test_cashier_can_enrol_but_not_search_back_office(client, db, clock, client_as):
    setup(db, clock, client)  # a cashier on a till session
    c = enrol(client, phone="07700900123")
    err(client.post("/api/customers/search", json={"q": ""}), 403, "forbidden")
    err(client.get(f"/api/customers/{c['id']}"), 403, "forbidden")
    cashier = client_as("cashier")  # even with a password session
    err(cashier.post("/api/customers/search", json={"q": ""}), 403, "forbidden")
    err(cashier.post("/api/customers", json={"phone": "07700900124"}), 403, "forbidden")
    supervisor = client_as("supervisor")
    assert supervisor.post("/api/customers/search", json={"q": ""}).status_code == 200
    r = supervisor.put(f"/api/customers/{c['id']}", json={"name": "X"})
    err(r, 403, "forbidden")
    err(supervisor.post(f"/api/customers/{c['id']}/export"), 403, "forbidden")
    stock_clerk = client_as("stock_clerk")
    err(stock_clerk.post("/api/customers/search", json={"q": ""}), 403, "forbidden")


def test_codes_never_in_urls(client):
    for route in client.app.routes:
        path = getattr(route, "path", "")
        if "customers" in path:
            assert "{code" not in path and "{phone" not in path, path


def test_an_international_number_is_a_phone_whatever_the_card_check_says(
    client, db, clock, client_as
):
    """R62: about one number in ten passes the card check by chance."""
    setup(db, clock, client)
    assert is_card_number("9647700000002")
    c = enrol(client, phone="+9647700000002")
    assert c["phone_last4"] == "0002"
    for typed in ("+9647700000002", "+964 (770) 000-0002", "(+964) 7700000002"):
        assert [f["id"] for f in lookup(client, phone=typed)] == [c["id"]]
    assert lookup(client, phone="009647700000002") == []  # other digits, but a phone
    # without a prefix the same digits could be a card
    for bare in ("9647700000002", "964+7700000002", "0+9647700000002"):
        err(client.post(LOOKUP, json={"phone": bare}), 422, "phone_invalid")

    manager = client_as("manager")
    url = f"/api/customers/{enrol(client, name='Omar', phone='0770 123 4567')['id']}"
    edited = manager.put(url, json={"phone": "+9647700000002"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["phone"] == "+9647700000002"
    err(manager.put(url, json={"phone": "9647700000002"}), 422, "phone_invalid")
    err(manager.put(url, json={"name": "+9647700000002"}), 422, "card_number")
