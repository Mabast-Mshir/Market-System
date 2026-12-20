from datetime import timedelta
from uuid import UUID

import pytest
from factories import assert_purged, make_product, make_store, make_tax_class, set_price, system_ctx
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit.models import AuditLog
from supermarket.core.errors import NotFound, ValidationFailed
from supermarket.pricing import service
from supermarket.pricing.models import Price
from supermarket.stores.models import Store


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


@pytest.fixture
def setup(db, clock, client_as):
    admin = client_as("admin")
    store = db.scalars(select(Store)).first()
    product = make_product(db, clock, store)
    return admin, store, product


def iso(dt):
    return dt.isoformat()


def test_schedule_now_becomes_current(setup, clock):
    admin, _, product = setup
    r = admin.post(f"/api/products/{product.id}/prices", json={"amount": "2.50"})
    assert r.status_code == 201, r.text
    assert r.json()["amount_minor"] == 250
    data = admin.get(f"/api/products/{product.id}/prices").json()
    assert data["current"]["amount_minor"] == 250
    assert data["current"]["created_by_username"]
    assert len(data["history"]) == 1
    assert admin.get(f"/api/products/{product.id}").json()["current_price_minor"] == 250


def test_future_price_current_only_when_due(setup, clock):
    admin, _, product = setup
    admin.post(f"/api/products/{product.id}/prices", json={"amount": "2.00"})
    start = clock.now() + timedelta(minutes=30)
    r = admin.post(
        f"/api/products/{product.id}/prices", json={"amount": "3.00", "effective_from": iso(start)}
    )
    assert r.status_code == 201
    assert admin.get(f"/api/products/{product.id}/prices").json()["current"]["amount_minor"] == 200
    clock.advance(timedelta(minutes=30))
    assert admin.get(f"/api/products/{product.id}/prices").json()["current"]["amount_minor"] == 300


def test_temporary_price_ends(setup, clock):
    admin, _, product = setup
    admin.post(f"/api/products/{product.id}/prices", json={"amount": "5.00"})
    admin.post(
        f"/api/products/{product.id}/prices",
        json={"amount": "4.00", "effective_to": iso(clock.now() + timedelta(minutes=40))},
    )
    get = lambda: admin.get(f"/api/products/{product.id}/prices").json()["current"]  # noqa: E731
    assert get()["amount_minor"] == 400
    clock.advance(timedelta(minutes=40))
    assert get()["amount_minor"] == 500


def test_cannot_schedule_in_past(setup, clock):
    admin, _, product = setup
    err(
        admin.post(
            f"/api/products/{product.id}/prices",
            json={"amount": "1", "effective_from": iso(clock.now() - timedelta(minutes=5))},
        ),
        422,
        "effective_in_past",
    )


def test_invalid_period(setup, clock):
    admin, _, product = setup
    t = clock.now() + timedelta(minutes=20)
    for to in (t, t - timedelta(minutes=1)):
        err(
            admin.post(
                f"/api/products/{product.id}/prices",
                json={"amount": "1", "effective_from": iso(t), "effective_to": iso(to)},
            ),
            422,
            "invalid_period",
        )
    # end before now with no explicit start
    err(
        admin.post(
            f"/api/products/{product.id}/prices",
            json={"amount": "1", "effective_to": iso(clock.now() - timedelta(minutes=20))},
        ),
        422,
        "invalid_period",
    )


def test_cancel_future_price(setup, clock, db):
    admin, _, product = setup
    start = clock.now() + timedelta(minutes=20)
    p = admin.post(
        f"/api/products/{product.id}/prices", json={"amount": "9", "effective_from": iso(start)}
    ).json()
    r = admin.post(f"/api/prices/{p['id']}/cancel")
    assert r.status_code == 200 and r.json()["cancelled_at"] is not None
    err(admin.post(f"/api/prices/{p['id']}/cancel"), 422, "already_cancelled")
    clock.advance(timedelta(minutes=30))
    assert admin.get(f"/api/products/{product.id}/prices").json()["current"] is None
    actions = db.scalars(
        select(AuditLog.action).where(AuditLog.entity_type == "price").order_by(AuditLog.id)
    ).all()
    assert actions == ["price.scheduled", "price.cancelled"]


def test_cannot_cancel_effective_price(setup):
    admin, _, product = setup
    p = admin.post(f"/api/products/{product.id}/prices", json={"amount": "1"}).json()
    err(admin.post(f"/api/prices/{p['id']}/cancel"), 422, "price_already_effective")


def test_cancel_unknown_or_garbled_id(setup):
    admin, _, _ = setup
    err(admin.post("/api/prices/00000000-0000-0000-0000-000000000000/cancel"), 404, "not_found")
    assert admin.post("/api/prices/not-a-uuid/cancel").status_code == 422


def test_price_in_other_store_is_404(setup, db, clock):
    admin, _, product = setup
    p = admin.post(
        f"/api/products/{product.id}/prices",
        json={"amount": "1", "effective_from": iso(clock.now() + timedelta(minutes=20))},
    ).json()
    other = make_store(db, clock, code="OTHER")
    ctx = system_ctx(db, clock, other.id)
    with pytest.raises(NotFound):
        service.cancel_price(ctx, UUID(p["id"]))
    assert service.price_history(db, other.id, product.id) == []
    assert service.current_prices(db, other.id, [product.id], clock.now()) == {}


@pytest.mark.parametrize("amount", ["1.234", "abc", "", "-1", "1\x00", "9" * 30, "1e3"])
def test_bad_amounts_rejected(setup, amount):
    admin, _, product = setup
    err(
        admin.post(f"/api/products/{product.id}/prices", json={"amount": amount}),
        422,
        "invalid_amount",
    )


def test_amount_over_bigint_is_422_not_500(setup):
    admin, _, product = setup
    err(
        admin.post(f"/api/products/{product.id}/prices", json={"amount": "9" * 18}),
        422,
        "invalid_amount",
    )


def test_amount_over_the_js_safe_integer_is_422_not_500(setup):
    admin, _, product = setup
    # 2**53 minor units: the first value a browser can no longer hold exactly
    err(
        admin.post(f"/api/products/{product.id}/prices", json={"amount": "90071992547409.92"}),
        422,
        "invalid_amount",
    )


def test_largest_accepted_amount_is_exact_in_json(setup):
    admin, _, product = setup
    r = admin.post(f"/api/products/{product.id}/prices", json={"amount": "90071992547409.91"})
    assert r.status_code == 201 and r.json()["amount_minor"] == 2**53 - 1


def test_amount_with_too_many_decimals_rejected(setup):
    admin, _, product = setup
    err(
        admin.post(f"/api/products/{product.id}/prices", json={"amount": "1.234"}),
        422,
        "invalid_amount",
    )


def test_exponent_zero_store(db, clock):
    store = make_store(db, clock, code="JPY", currency_code="JPY", currency_exponent=0)
    product = make_product(db, clock, store)
    price = set_price(db, clock, store, product, amount="150")
    assert price.amount_minor == 150
    with pytest.raises(ValidationFailed) as exc:
        set_price(db, clock, store, product, amount="1.5")
    assert exc.value.code == "invalid_amount"


def test_unknown_product_and_garbled_uuid(setup):
    admin, _, _ = setup
    err(
        admin.post(
            "/api/products/00000000-0000-0000-0000-000000000000/prices", json={"amount": "1"}
        ),
        404,
        "not_found",
    )
    err(admin.get("/api/products/00000000-0000-0000-0000-000000000000/prices"), 404, "not_found")
    assert admin.get("/api/products/xyz/prices").status_code == 422


def test_naive_datetime_is_422(setup):
    admin, _, product = setup
    r = admin.post(
        f"/api/products/{product.id}/prices",
        json={"amount": "1", "effective_from": "2030-01-01T00:00:00"},
    )
    assert r.status_code == 422
    assert set(r.json()["error"]["details"][0]) <= {"loc", "msg", "type"}


def test_cashier_cannot_set_price(client_as, db, clock):
    store = make_store(db, clock)
    product = make_product(db, clock, store)
    cashier = client_as("cashier")
    err(cashier.post(f"/api/products/{product.id}/prices", json={"amount": "1"}), 403, "forbidden")
    err(cashier.post("/api/prices/00000000-0000-0000-0000-000000000000/cancel"), 403, "forbidden")
    assert cashier.get(f"/api/products/{product.id}/prices").status_code == 200


def test_unauthenticated_is_401(client):
    assert (
        client.get("/api/products/00000000-0000-0000-0000-000000000000/prices").status_code == 401
    )


def test_price_changes_audited(setup, db, clock):
    admin, _, product = setup
    p = admin.post(
        f"/api/products/{product.id}/prices",
        json={"amount": "7.00", "effective_from": iso(clock.now() + timedelta(minutes=20))},
    ).json()
    admin.post(f"/api/prices/{p['id']}/cancel")
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "price").order_by(AuditLog.id)
    ).all()
    assert [r.action for r in rows] == ["price.scheduled", "price.cancelled"]
    assert rows[0].entity_id == p["id"]
    assert rows[0].after["amount_minor"] == 700
    assert rows[0].after["product_id"] == str(product.id)
    assert rows[1].before["cancelled_at"] is None and rows[1].after["cancelled_at"]
    assert rows[0].actor_label


def test_history_newest_first_with_usernames_in_one_query(setup, db, clock):
    admin, store, product = setup
    for amount in ("1.00", "2.00", "3.00"):
        clock.advance(timedelta(seconds=5))
        admin.post(f"/api/products/{product.id}/prices", json={"amount": amount})
    statements = []

    def count(conn, cursor, statement, *a):
        statements.append(statement)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        h = service.price_history(db, store.id, product.id)
        names = [x.created_by_username for x in h]
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert [x.price.amount_minor for x in h] == [300, 200, 100]
    assert all(names)
    assert len(statements) == 1


def test_same_tick_prices_latest_inserted_wins(db, clock):
    store = make_store(db, clock, code="TICK")
    product = make_product(db, clock, store)
    set_price(db, clock, store, product, amount="1.00")
    set_price(db, clock, store, product, amount="2.00")  # clock never advanced
    got = service.current_prices(db, store.id, [product.id], clock.now())
    assert got[product.id].amount_minor == 200


def test_current_prices_batch_semantics(db, clock):
    store = make_store(db, clock, code="BATCH")
    a = make_product(db, clock, store, sku="A")
    b = make_product(db, clock, store, sku="B")
    c = make_product(db, clock, store, sku="C")
    set_price(db, clock, store, a, amount="1.00")
    clock.advance(timedelta(seconds=1))
    set_price(db, clock, store, a, amount="1.50")
    ctx = system_ctx(db, clock, store.id)
    service.schedule_price(
        ctx,
        b.id,
        amount="9.00",
        effective_from=clock.now() + timedelta(minutes=40),
        effective_to=None,
    )
    got = service.current_prices(db, store.id, [a.id, b.id, c.id], clock.now())
    assert set(got) == {a.id}
    assert got[a.id].amount_minor == 150
    assert service.current_prices(db, store.id, [], clock.now()) == {}


def test_product_list_prices_use_one_query(setup, db, clock):
    admin, store, _ = setup
    prods = [make_product(db, clock, store, sku=f"Q{i}") for i in range(4)]
    for i, p in enumerate(prods[:3]):
        set_price(db, clock, store, p, amount=f"{i + 1}.00")
    statements = []

    def count(conn, cursor, statement, *a):
        statements.append(statement)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        r = admin.get("/api/products", params={"search": "Q"})
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert r.status_code == 200
    items = {i["sku"]: i["current_price_minor"] for i in r.json()["items"]}
    assert items == {"Q0": 100, "Q1": 200, "Q2": 300, "Q3": None}
    price_queries = [s for s in statements if "FROM prices" in s]
    assert len(price_queries) == 1


def test_product_list_includes_current_price(setup, db, clock):
    admin, store, product = setup
    assert admin.get(f"/api/products/{product.id}").json()["current_price_minor"] is None
    set_price(db, clock, store, product, amount="4.20")
    items = admin.get("/api/products").json()["items"]
    assert items[0]["current_price_minor"] == 420


@pytest.mark.parametrize(
    "sql",
    [
        "update prices set amount_minor = 1",
        "update prices set effective_from = now()",
        "delete from prices",
    ],
)
def test_app_role_cannot_change_price_amount(db, clock, setup, sql):
    _, store, product = setup
    set_price(db, clock, store, product)
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def test_app_role_can_cancel_columns(db, clock, setup):
    _, store, product = setup
    set_price(db, clock, store, product)
    db.execute(text("update prices set cancelled_at = now()"))


def test_price_check_constraints(owner_conn, db, clock, setup):
    _, store, product = setup
    # owner_conn cannot see uncommitted rows of db; check constraints through DDL metadata
    rows = owner_conn.execute(
        text("select conname from pg_constraint where conrelid = 'prices'::regclass")
    ).scalars()
    names = set(rows)
    assert {"prices_amount_nonneg", "prices_period"} <= names


def test_concurrent_cancels_audit_once(app_engine, owner_engine, clock):
    import threading
    import time

    from sqlalchemy.orm import Session

    from supermarket.catalogue import service as catalogue

    ids: dict = {}
    with Session(app_engine) as s:
        store = make_store(s, clock, code="CONCPR")
        make_tax_class(s, clock, code="CONCPRT")
        ctx0 = system_ctx(s, clock, store.id)
        product = catalogue.create_product(
            ctx0,
            catalogue.ProductInput(
                sku="CONCPR-1", name={"en": "X"}, unit_type="each", tax_class_code="CONCPRT"
            ),
        )
        price = service.schedule_price(
            ctx0,
            product.id,
            amount="3.00",
            effective_from=clock.now() + timedelta(minutes=20),
            effective_to=None,
        )
        ids.update(store=store.id, price=price.id)
        s.commit()

    results: list = []

    def second():
        with Session(app_engine) as s2:
            try:
                service.cancel_price(system_ctx(s2, clock, ids["store"]), ids["price"])
                s2.commit()
                results.append("ok")
            except ValidationFailed as exc:
                s2.rollback()
                results.append(exc.code)

    try:
        with Session(app_engine) as s1:
            service.cancel_price(system_ctx(s1, clock, ids["store"]), ids["price"])
            worker = threading.Thread(target=second)
            worker.start()
            time.sleep(1)
            assert worker.is_alive(), "second cancel should wait on the row lock"
            s1.commit()
            worker.join(timeout=10)
        assert results == ["already_cancelled"]
        with Session(app_engine) as check:
            n = check.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "price.cancelled", AuditLog.store_id == ids["store"])
            )
            assert n == 1
            assert check.get(Price, ids["price"]).cancelled_at is not None
    finally:
        from factories import purge_store

        purge_store(owner_engine, ids.get("store"), skus=["CONCPR-1"], tax_codes=["CONCPRT"])
    assert_purged(owner_engine, ids.get("store"), skus=["CONCPR-1"], tax_codes=["CONCPRT"])


@pytest.mark.parametrize("amount", ["1,000", "250,000", "12.500", "1.000"])
def test_thousands_formatted_amounts_are_rejected_not_shrunk(setup, db, amount):
    # R37a: "1,000" must never be read as 10.00 (or 1 at exponent 0)
    admin, _, product = setup
    err(
        admin.post(f"/api/products/{product.id}/prices", json={"amount": amount}),
        422,
        "invalid_amount",
    )
    assert db.scalar(select(func.count()).select_from(Price)) == 0


def test_exponent_zero_store_rejects_thousands_formatting(db, clock):
    store = make_store(db, clock, code="IQD0", currency_code="IQD", currency_exponent=0)
    product = make_product(db, clock, store)
    for amount in ("1,000", "250,000", "1.000", "1500.00"):
        with pytest.raises(ValidationFailed) as exc:
            set_price(db, clock, store, product, amount=amount)
        assert exc.value.code == "invalid_amount"
    assert set_price(db, clock, store, product, amount="250000").amount_minor == 250000
