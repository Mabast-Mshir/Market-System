import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.auth import service as auth
from supermarket.auth.models import User
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Product
from supermarket.core.clock import Clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.ids import uuid7
from supermarket.pricing import service as pricing
from supermarket.pricing import tax_service
from supermarket.pricing.models import Price, TaxClass
from supermarket.stores import service as stores
from supermarket.stores.models import Store


def system_ctx(db: Session, clock: Clock, store_id: UUID | None = None) -> Ctx:
    return Ctx(session=db, clock=clock, actor=Actor(None, "test", "cli"), store_id=store_id)


def make_store(db: Session, clock: Clock, **overrides) -> Store:
    params = {
        "code": "MAIN",
        "name": "Main Store",
        "timezone": "Asia/Baghdad",
        "currency_code": "USD",
        "currency_exponent": 2,
        "prices_include_tax": True,
    } | overrides
    return stores.create_store(system_ctx(db, clock), **params)


def make_user(
    db: Session,
    clock: Clock,
    store: Store,
    *,
    role_code: str = "manager",
    username: str | None = None,
    password: str = "correct horse battery",
) -> User:
    return auth.create_user(
        system_ctx(db, clock, store.id),
        username=username or f"user-{uuid7().hex[-8:]}",
        display_name="Test User",
        password=password,
        role_code=role_code,
    )


def make_tax_class(db: Session, clock: Clock, code: str = "STD", rate: str = "15") -> TaxClass:
    return tax_service.create_tax_class(
        system_ctx(db, clock), code=code, name=f"{code} tax", rate_percent=rate
    )


def make_product(
    db: Session,
    clock: Clock,
    store: Store,
    *,
    sku: str = "P1",
    name: dict[str, str] | None = None,
    unit_type: str = "each",
    barcodes=(),
) -> Product:
    if db.scalar(select(TaxClass.id).where(TaxClass.code == "STD")) is None:
        make_tax_class(db, clock, code="STD")
    ctx = system_ctx(db, clock, store.id)
    product = catalogue.create_product(
        ctx,
        catalogue.ProductInput(
            sku=sku,
            name=name or {store.default_locale: f"Product {sku}"},
            unit_type=unit_type,
            tax_class_code="STD",
        ),
    )
    for raw in barcodes:
        catalogue.add_barcode(ctx, product.id, raw)
    return product


def set_price(
    db: Session, clock: Clock, store: Store, product: Product, amount: str = "1.00"
) -> Price:
    return pricing.schedule_price(
        system_ctx(db, clock, store.id),
        product.id,
        amount=amount,
        effective_from=None,
        effective_to=None,
    )


def purge_store(
    owner_engine, store_id: UUID | None, *, skus=(), tax_codes=(), store_code: str | None = None
) -> None:
    """Delete, as owner, everything a committed test store owns, including its audit rows.

    Safe to call from a `finally` when setup failed early (store_id None: nothing to purge
    except what the codes name).
    """
    from sqlalchemy import text

    with owner_engine.begin() as conn:
        if store_id is not None:
            p = {"s": store_id, "sid": str(store_id)}
            conn.execute(text("delete from email_outbox where store_id = :s"), p)
            conn.execute(text("delete from audit_log where store_id = :s"), p)
            conn.execute(
                text("delete from audit_log where entity_type = 'store' and entity_id = :sid"), p
            )
            conn.execute(
                text(
                    "delete from loyalty_entries where customer_id in "
                    "(select id from customers where created_store_id = :s) "
                    "or sale_id in (select id from sales where store_id = :s) "
                    "or return_id in (select id from returns where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from loyalty_accounts where customer_id in "
                    "(select id from customers where created_store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from stored_value_entries where account_id in "
                    "(select id from stored_value_accounts where issued_store_id = :s) "
                    "or sale_id in (select id from sales where store_id = :s) "
                    "or return_id in (select id from returns where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from return_lines where return_id in "
                    "(select id from returns where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from returns where store_id = :s"), p)
            conn.execute(text("delete from store_counters where store_id = :s"), p)
            for table in (
                "stock_count_offsets",
                "stock_count_results",
                "stock_count_marks",
                "stock_count_dropped_entries",
                "stock_count_entries",
                "stock_count_claims",
                "stock_count_products",
            ):
                conn.execute(
                    text(
                        f"delete from {table} where count_id in "
                        "(select id from stock_counts where store_id = :s)"
                    ),
                    p,
                )
            conn.execute(text("delete from stock_counts where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from supplier_return_lines where return_id in "
                    "(select id from supplier_returns where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from supplier_returns where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from stock_batch_entries where correction_id in "
                    "(select c.id from goods_receipt_corrections c "
                    "join goods_receipts r on r.id = c.receipt_id where r.store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from goods_receipt_corrections where receipt_id in "
                    "(select id from goods_receipts where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from goods_receipt_lines where receipt_id in "
                    "(select id from goods_receipts where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from goods_receipt_deleted_lines where receipt_id in "
                    "(select id from goods_receipts where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from goods_receipts where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from purchase_order_lines where order_id in "
                    "(select id from purchase_orders where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from purchase_orders where store_id = :s"), p)
            # stickers reference sales and basket lines reference stickers: unlink, then delete
            conn.execute(
                text(
                    "update basket_lines set markdown_label_id = null, price_source = 'price' "
                    "where basket_id in (select id from baskets where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from markdown_labels where markdown_id in "
                    "(select id from markdowns where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from markdowns where store_id = :s"), p)
            for table in ("sale_discounts", "sale_payments", "sale_lines", "sale_card_loads"):
                conn.execute(
                    text(
                        f"delete from {table} where sale_id in "
                        "(select id from sales where store_id = :s)"
                    ),
                    p,
                )
            # baskets.sale_id references sales and sales.basket_id references baskets: unlink
            conn.execute(text("update baskets set sale_id = null where store_id = :s"), p)
            conn.execute(text("delete from sales where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from basket_lines where basket_id in "
                    "(select id from baskets where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from basket_card_loads where basket_id in "
                    "(select id from baskets where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from baskets where store_id = :s"), p)
            batches = list(
                conn.execute(
                    text(
                        "delete from stored_value_accounts where issued_store_id = :s "
                        "returning batch_id"
                    ),
                    p,
                ).scalars()
            )
            conn.execute(
                text("delete from gift_card_batches where id = any(:b)"),
                {"b": [b for b in batches if b is not None]},
            )
            conn.execute(text("delete from customers where created_store_id = :s"), p)
            conn.execute(
                text(
                    "delete from stock_batch_entries where batch_id in "
                    "(select id from stock_batches where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from stock_batches where store_id = :s"), p)
            for table in (
                "purchase_suggestions",
                "suggestion_refreshes",
                "product_daily_sales",
                "daily_sales_days",
                "product_stock_levels",
            ):
                conn.execute(text(f"delete from {table} where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from stock_adjustment_keys where movement_id in "
                    "(select id from stock_movements where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from stock_movements where store_id = :s"), p)
            conn.execute(text("delete from stock_balances where store_id = :s"), p)
            conn.execute(text("delete from prices where store_id = :s"), p)
        for sku in skus:
            k = {"k": sku}
            for table in (
                "stock_movements",
                "stock_balances",
                "prices",
                "barcodes",
                "supplier_products",
            ):
                conn.execute(
                    text(
                        f"delete from {table} where product_id in "
                        "(select id from products where sku = :k)"
                    ),
                    k,
                )
            conn.execute(text("delete from products where sku = :k"), k)
        # Tax codes go before users: tax_rates.created_by references users.
        for code in tax_codes:
            k = {"c": code}
            conn.execute(
                text(
                    "delete from audit_log where entity_type = 'tax_class' and entity_id in "
                    "(select id::text from tax_classes where code = :c)"
                ),
                k,
            )
            conn.execute(
                text(
                    "delete from tax_rates where tax_class_id in "
                    "(select id from tax_classes where code = :c)"
                ),
                k,
            )
            conn.execute(text("delete from tax_classes where code = :c"), k)
        if store_id is not None:
            p = {"s": store_id}
            for table in ("cash_movements", "drawer_entries"):
                conn.execute(
                    text(
                        f"delete from {table} where shift_id in "
                        "(select id from shifts where store_id = :s)"
                    ),
                    p,
                )
            conn.execute(text("delete from shifts where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from sessions where till_id in "
                    "(select id from tills where store_id = :s)"
                ),
                p,
            )
            conn.execute(
                text(
                    "delete from till_counters where till_id in "
                    "(select id from tills where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from tills where store_id = :s"), p)
            conn.execute(text("delete from checkout_settings where store_id = :s"), p)
            conn.execute(
                text(
                    "delete from sessions where user_id in "
                    "(select id from users where store_id = :s)"
                ),
                p,
            )
            conn.execute(text("delete from users where store_id = :s"), p)
            conn.execute(text("delete from stores where id = :s"), p)
        if store_code is not None:
            conn.execute(
                text(
                    "delete from checkout_settings where store_id in "
                    "(select id from stores where code = :c)"
                ),
                {"c": store_code},
            )
            conn.execute(text("delete from stores where code = :c"), {"c": store_code})


def assert_purged(owner_engine, store_id: UUID | None, *, skus=(), tax_codes=()) -> None:
    """Fail if any committed row of the purged test store, its products or tax classes remains."""
    from sqlalchemy import text

    queries = []
    if store_id is not None:
        p = {"s": store_id, "sid": str(store_id)}
        queries += [
            ("select count(*) from stores where id = :s", p),
            ("select count(*) from audit_log where store_id = :s", p),
            ("select count(*) from audit_log where entity_type = 'store' and entity_id = :sid", p),
            ("select count(*) from users where store_id = :s", p),
            ("select count(*) from prices where store_id = :s", p),
            ("select count(*) from stock_movements where store_id = :s", p),
            ("select count(*) from stock_balances where store_id = :s", p),
            ("select count(*) from stock_batches where store_id = :s", p),
            ("select count(*) from product_stock_levels where store_id = :s", p),
            ("select count(*) from purchase_suggestions where store_id = :s", p),
            ("select count(*) from daily_sales_days where store_id = :s", p),
            ("select count(*) from checkout_settings where store_id = :s", p),
            ("select count(*) from tills where store_id = :s", p),
            ("select count(*) from baskets where store_id = :s", p),
            ("select count(*) from sales where store_id = :s", p),
            ("select count(*) from returns where store_id = :s", p),
            ("select count(*) from store_counters where store_id = :s", p),
            ("select count(*) from purchase_orders where store_id = :s", p),
            ("select count(*) from goods_receipts where store_id = :s", p),
            ("select count(*) from stock_counts where store_id = :s", p),
            ("select count(*) from supplier_returns where store_id = :s", p),
            ("select count(*) from markdowns where store_id = :s", p),
            ("select count(*) from stored_value_accounts where issued_store_id = :s", p),
        ]
    queries += [("select count(*) from products where sku = :k", {"k": k}) for k in skus]
    queries += [("select count(*) from tax_classes where code = :k", {"k": k}) for k in tax_codes]
    with owner_engine.connect() as conn:
        for sql, params in queries:
            assert conn.execute(text(sql), params).scalar() == 0, sql


def make_till(db: Session, clock: Clock, store, code: str = "T1"):
    """An active till with a registered device. Returns (till, raw device token)."""
    from supermarket.checkout import tills_service

    ctx = system_ctx(db, clock, store.id)
    till = tills_service.create_till(ctx, code=code, name=f"Till {code}")
    return till, tills_service.register_device(ctx, till.id)


def make_pin_user(db: Session, clock: Clock, store, *, pin: str = "4821", **kwargs) -> User:
    user = make_user(db, clock, store, **kwargs)
    auth.set_pin(system_ctx(db, clock, store.id), user.id, pin)
    return user


PIN = "4821"


def device(client, token: str) -> None:
    """Present a registered till's device cookie."""
    client.cookies.set("sm_till", token, path="/api")


def pin_login(client, username: str, pin: str = PIN):
    return client.post("/api/till/login", json={"username": username, "pin": pin})


def sign_in(client, username: str, pin: str = PIN) -> None:
    r = pin_login(client, username, pin)
    assert r.status_code == 200, r.text


def open_shift_api(client, amount: int = 100_000) -> dict:
    r = client.post("/api/shifts/open", json={"opening_float_minor": amount})
    assert r.status_code == 200, r.text
    return r.json()


def assert_replay(again: dict, first: dict, at: str = "2026-12-18T10:00:00Z") -> None:
    """The answer to a repeated request: the first one, and when that was recorded (by default
    the moment of the clock fixture)."""
    assert first["replayed_at"] is None
    assert again == first | {"replayed_at": at}


def without_ids(answer: object) -> str:
    """As text, without the ids: their digits could look like an amount, a PIN or a code."""
    return re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", str(answer))
