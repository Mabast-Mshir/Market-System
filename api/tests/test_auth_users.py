import pytest
from factories import make_store, make_user, system_ctx
from sqlalchemy import select

from supermarket.audit.models import AuditLog
from supermarket.auth.passwords import (
    hash_password,
    needs_rehash,
    validate_password_policy,
    verify_password,
)
from supermarket.auth.permissions import Permission
from supermarket.auth.service import bootstrap, permissions_for_role
from supermarket.core.errors import Conflict, ValidationFailed


def test_default_roles_seeded(db):
    assert "prices.edit" in permissions_for_role(db, "manager")
    assert "prices.edit" not in permissions_for_role(db, "cashier")
    assert permissions_for_role(db, "admin") == {p.value for p in Permission}


def test_password_hash_is_argon2id():
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse battery") and not verify_password(h, "wrong")
    assert not verify_password("not-a-hash", "x")
    assert not needs_rehash(h)


@pytest.mark.parametrize("pw", ["short", "x" * 257, "Alice12345"])
def test_password_policy_rejects(pw):
    with pytest.raises(ValidationFailed) as e:
        validate_password_policy(pw, username="alice12345")
    assert e.value.code == "weak_password"


def test_username_lowercased_and_unique(db, clock):
    store = make_store(db, clock)
    u = make_user(db, clock, store, username="Alice")
    assert u.username == "alice"
    with pytest.raises(Conflict) as e:
        make_user(db, clock, store, username="ALICE")
    assert e.value.code == "username_taken"


def test_unknown_role_rejected(db, clock):
    store = make_store(db, clock)
    with pytest.raises(ValidationFailed) as e:
        make_user(db, clock, store, role_code="nope")
    assert e.value.code == "unknown_role"


def test_user_created_audit_has_no_hash(db, clock):
    store = make_store(db, clock)
    u = make_user(db, clock, store)
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.created")).scalar_one()
    assert entry.entity_id == str(u.id) and "password_hash" not in entry.after


STORE_ARGS = dict(
    code="MAIN",
    name="Main store",
    timezone="Asia/Baghdad",
    currency_code="USD",
    currency_exponent=2,
    prices_include_tax=True,
)


def test_bootstrap_refuses_second_run(db, clock):
    bootstrap(
        system_ctx(db, clock),
        store=STORE_ARGS,
        admin_username="admin",
        admin_display_name="Admin",
        admin_password="correct horse battery",
    )
    with pytest.raises(Conflict) as e:
        bootstrap(
            system_ctx(db, clock),
            store=STORE_ARGS,
            admin_username="admin2",
            admin_display_name="A2",
            admin_password="correct horse battery",
        )
    assert e.value.code == "already_initialised"


def test_bootstrap_creates_store_and_admin(db, clock):
    store, admin = bootstrap(
        system_ctx(db, clock),
        store=STORE_ARGS,
        admin_username="Admin",
        admin_display_name="Admin",
        admin_password="correct horse battery",
    )
    assert admin.role_code == "admin" and admin.store_id == store.id
    assert admin.username == "admin"


SUPERVISOR_TILL = {
    "till.sell",
    "till.void_basket",
    "till.price_override",
    "till.no_sale",
    "till.cash_movement",
    "refunds.issue",
    "refunds.no_receipt",
    "refunds.credit_as_cash",
    "shifts.force_close",
    "customers.enrol",
}
MANAGER_ONLY_TILL = {"refunds.large", "reports.view", "sales.manual_entry"}

EXPECTED_ROLE_PERMISSIONS = {
    "cashier": {"catalogue.view", "till.sell", "customers.enrol"},
    "supervisor": {
        "catalogue.view",
        "stock.view",
        "markdowns.create",
        "customers.view",
        *SUPERVISOR_TILL,
    },
    "stock_clerk": {
        "catalogue.view",
        "stock.view",
        "stock.record_waste",
        "markdowns.create",
        "goods_in.receive",
        "stock_counts.count",
    },
    "manager": {
        "catalogue.view",
        "catalogue.edit",
        "catalogue.import",
        "prices.edit",
        "promotions.manage",
        "markdowns.create",
        "customers.view",
        "customers.manage",
        "gift_cards.manage",
        "suppliers.manage",
        "purchase_orders.manage",
        "goods_in.receive",
        "goods_in.no_order",
        "goods_in.correct",
        "supplier_returns.manage",
        "costs.view",
        "stock_counts.count",
        "stock_counts.post",
        "stock.view",
        "stock.record_waste",
        "stock.adjust",
        "audit.view",
        *SUPERVISOR_TILL,
        *MANAGER_ONLY_TILL,
    },
    "admin": {
        "catalogue.view",
        "catalogue.edit",
        "catalogue.import",
        "prices.edit",
        "promotions.manage",
        "markdowns.create",
        "customers.view",
        "customers.manage",
        "gift_cards.manage",
        "suppliers.manage",
        "purchase_orders.manage",
        "goods_in.receive",
        "goods_in.no_order",
        "goods_in.correct",
        "supplier_returns.manage",
        "costs.view",
        "stock_counts.count",
        "stock_counts.post",
        "tax.manage",
        "stock.view",
        "stock.record_waste",
        "stock.adjust",
        "users.manage",
        "roles.manage",
        "audit.view",
        "settings.manage",
        *SUPERVISOR_TILL,
        *MANAGER_ONLY_TILL,
        "tills.manage",
    },
}


@pytest.mark.parametrize("role", list(EXPECTED_ROLE_PERMISSIONS))
def test_role_permission_table_pinned(db, role):
    from supermarket.auth.permissions import DEFAULT_ROLE_PERMISSIONS

    actual = permissions_for_role(db, role)
    assert actual == EXPECTED_ROLE_PERMISSIONS[role]
    assert actual == {p.value for p in DEFAULT_ROLE_PERMISSIONS[role]}


def test_bootstrap_weak_password_writes_nothing(db, clock):
    from sqlalchemy import text

    with pytest.raises(ValidationFailed) as e:
        bootstrap(
            system_ctx(db, clock),
            store=STORE_ARGS,
            admin_username="admin",
            admin_display_name="Admin",
            admin_password="short",
        )
    assert e.value.code == "weak_password"
    assert db.execute(text("select count(*) from stores")).scalar_one() == 0
