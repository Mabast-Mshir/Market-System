"""stored value: gift card batches, accounts and their ledger, card loads in baskets and sales,
and the gift card checkout settings

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import op

from migrations.helpers import grant_app

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

MAX_AMOUNT = 9007199254740991  # frozen: 2**53 - 1

NEW_PERMISSIONS = {
    "manager": ["gift_cards.manage"],
    "admin": ["gift_cards.manage"],
}


def upgrade() -> None:
    op.execute(
        f"""
        ALTER TABLE checkout_settings
            ADD COLUMN gift_card_min_load_minor bigint NOT NULL DEFAULT 100
                CONSTRAINT checkout_settings_gift_card_min_load
                CHECK (gift_card_min_load_minor BETWEEN 1 AND {MAX_AMOUNT}),
            ADD COLUMN gift_card_max_balance_minor bigint NOT NULL DEFAULT 100000
                CONSTRAINT checkout_settings_gift_card_max_balance
                CHECK (gift_card_max_balance_minor BETWEEN 1 AND {MAX_AMOUNT}),
            ADD COLUMN gift_card_reload boolean NOT NULL DEFAULT true,
            ADD COLUMN gift_card_expiry_months integer NOT NULL DEFAULT 0
                CONSTRAINT checkout_settings_gift_card_expiry
                CHECK (gift_card_expiry_months BETWEEN 0 AND 120),
            ADD CONSTRAINT checkout_settings_gift_card_limits
                CHECK (gift_card_min_load_minor <= gift_card_max_balance_minor)
        """
    )
    # A load of at least 1 unit, a balance of at most 1000 units, whatever the exponent.
    op.execute(
        """
        UPDATE checkout_settings cs
        SET gift_card_min_load_minor = CAST(power(10, s.currency_exponent) AS bigint),
            gift_card_max_balance_minor = CAST(1000 * power(10, s.currency_exponent) AS bigint)
        FROM stores s
        WHERE s.id = cs.store_id
        """
    )
    op.execute(
        """
        CREATE TABLE gift_card_batches (
            id uuid PRIMARY KEY,
            name text NOT NULL CONSTRAINT gift_card_batches_name
                CHECK (char_length(name) BETWEEN 1 AND 100),
            card_count integer NOT NULL CONSTRAINT gift_card_batches_count
                CHECK (card_count BETWEEN 1 AND 5000),
            created_by uuid NOT NULL REFERENCES users (id),
            created_at timestamptz NOT NULL
        )
        """
    )
    grant_app("gift_card_batches", "SELECT, INSERT")
    op.execute(
        f"""
        CREATE TABLE stored_value_accounts (
            id uuid PRIMARY KEY,
            kind text NOT NULL CONSTRAINT stored_value_accounts_kind
                CHECK (kind IN ('gift_card', 'store_credit')),
            code text NOT NULL CONSTRAINT stored_value_accounts_code_key UNIQUE
                CONSTRAINT stored_value_accounts_code CHECK (code ~ '^[0-9A-Z-]{{8,24}}$'),
            batch_id uuid REFERENCES gift_card_batches (id),
            status text NOT NULL CONSTRAINT stored_value_accounts_status
                CHECK (status IN ('inactive', 'active', 'blocked')),
            balance_minor bigint NOT NULL CONSTRAINT stored_value_accounts_balance
                CHECK (balance_minor BETWEEN 0 AND {MAX_AMOUNT}),
            customer_id uuid REFERENCES customers (id),
            issued_store_id uuid NOT NULL REFERENCES stores (id),
            activated_at timestamptz,
            expires_at timestamptz,
            last_used_at timestamptz,
            created_at timestamptz NOT NULL,
            CONSTRAINT stored_value_accounts_active
                CHECK (status <> 'active' OR activated_at IS NOT NULL),
            CONSTRAINT stored_value_accounts_inactive
                CHECK (status <> 'inactive' OR (activated_at IS NULL AND balance_minor = 0))
        )
        """
    )
    op.execute(
        "CREATE INDEX stored_value_accounts_customer_idx ON stored_value_accounts (customer_id) "
        "WHERE customer_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX stored_value_accounts_expiry_idx ON stored_value_accounts (expires_at) "
        "WHERE expires_at IS NOT NULL AND balance_minor > 0"
    )
    grant_app(
        "stored_value_accounts",
        "SELECT, INSERT, "
        "UPDATE (status, balance_minor, activated_at, expires_at, last_used_at, customer_id)",
    )
    op.execute(
        f"""
        CREATE TABLE stored_value_entries (
            id uuid PRIMARY KEY,
            account_id uuid NOT NULL REFERENCES stored_value_accounts (id),
            kind text NOT NULL CONSTRAINT stored_value_entries_kind CHECK (
                kind IN ('issued', 'loaded', 'redeemed', 'refunded', 'expired', 'adjusted')
            ),
            amount_minor bigint NOT NULL CONSTRAINT stored_value_entries_amount
                CHECK (abs(amount_minor) <= {MAX_AMOUNT}),
            balance_after bigint NOT NULL CONSTRAINT stored_value_entries_balance
                CHECK (balance_after BETWEEN 0 AND {MAX_AMOUNT}),
            sale_id uuid REFERENCES sales (id),
            return_id uuid REFERENCES returns (id),
            reason text CONSTRAINT stored_value_entries_reason CHECK (char_length(reason) <= 200),
            created_by uuid REFERENCES users (id),
            approved_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            idempotency_key uuid CONSTRAINT stored_value_entries_idempotency_key_key UNIQUE,
            CONSTRAINT stored_value_entries_sign CHECK (
                CASE kind
                    WHEN 'issued' THEN amount_minor > 0
                    WHEN 'loaded' THEN amount_minor > 0
                    WHEN 'refunded' THEN amount_minor > 0
                    WHEN 'adjusted' THEN amount_minor <> 0
                    ELSE amount_minor < 0
                END
            ),
            CONSTRAINT stored_value_entries_source CHECK (
                CASE kind
                    WHEN 'issued' THEN sale_id IS NOT NULL OR return_id IS NOT NULL
                    WHEN 'loaded' THEN sale_id IS NOT NULL
                    WHEN 'redeemed' THEN sale_id IS NOT NULL
                    WHEN 'refunded' THEN return_id IS NOT NULL
                    WHEN 'adjusted' THEN reason IS NOT NULL
                    ELSE true
                END
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX stored_value_entries_account_idx "
        "ON stored_value_entries (account_id, created_at, id)"
    )
    op.execute(
        "CREATE INDEX stored_value_entries_sale_idx ON stored_value_entries (sale_id) "
        "WHERE sale_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX stored_value_entries_return_idx ON stored_value_entries (return_id) "
        "WHERE return_id IS NOT NULL"
    )
    grant_app("stored_value_entries", "SELECT, INSERT")
    op.execute(
        f"""
        CREATE TABLE basket_card_loads (
            id uuid PRIMARY KEY,
            basket_id uuid NOT NULL REFERENCES baskets (id),
            account_id uuid NOT NULL REFERENCES stored_value_accounts (id),
            amount_minor bigint NOT NULL CONSTRAINT basket_card_loads_amount
                CHECK (amount_minor BETWEEN 1 AND {MAX_AMOUNT}),
            created_at timestamptz NOT NULL,
            voided_at timestamptz,
            voided_by uuid REFERENCES users (id),
            CONSTRAINT basket_card_loads_void CHECK ((voided_at IS NULL) = (voided_by IS NULL))
        )
        """
    )
    # One live load per card per basket.
    op.execute(
        "CREATE UNIQUE INDEX basket_card_loads_live_key ON basket_card_loads "
        "(basket_id, account_id) WHERE voided_at IS NULL"
    )
    grant_app("basket_card_loads", "SELECT, INSERT, UPDATE (voided_at, voided_by)")
    op.execute(
        f"""
        CREATE TABLE sale_card_loads (
            id uuid PRIMARY KEY,
            sale_id uuid NOT NULL REFERENCES sales (id),
            account_id uuid NOT NULL REFERENCES stored_value_accounts (id),
            amount_minor bigint NOT NULL CONSTRAINT sale_card_loads_amount
                CHECK (amount_minor BETWEEN 1 AND {MAX_AMOUNT}),
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX sale_card_loads_sale_idx ON sale_card_loads (sale_id)")
    grant_app("sale_card_loads", "SELECT, INSERT")
    op.execute(
        f"""
        ALTER TABLE sales ADD COLUMN card_loads_minor bigint NOT NULL DEFAULT 0
            CONSTRAINT sales_card_loads CHECK (card_loads_minor BETWEEN 0 AND {MAX_AMOUNT})
        """
    )
    op.execute(
        "ALTER TABLE sale_payments ADD COLUMN stored_value_account_id uuid "
        "REFERENCES stored_value_accounts (id)"
    )

    perms = sa.table("role_permissions", sa.column("role_code"), sa.column("permission"))
    conn = op.get_bind()
    existing = set(conn.execute(sa.text("SELECT code FROM roles")).scalars())
    rows = [
        {"role_code": role, "permission": p}
        for role, ps in NEW_PERMISSIONS.items()
        if role in existing
        for p in ps
    ]
    if rows:
        from sqlalchemy.dialects.postgresql import insert

        conn.execute(insert(perms).values(rows).on_conflict_do_nothing())


def downgrade() -> None:
    names = sorted({p for ps in NEW_PERMISSIONS.values() for p in ps})
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM role_permissions WHERE permission = ANY(:names)"), {"names": names}
    )
    op.execute("ALTER TABLE sale_payments DROP COLUMN stored_value_account_id")
    op.execute("ALTER TABLE sales DROP COLUMN card_loads_minor")
    op.execute("DROP TABLE sale_card_loads")
    op.execute("DROP TABLE basket_card_loads")
    op.execute("DROP TABLE stored_value_entries")
    op.execute("DROP TABLE stored_value_accounts")
    op.execute("DROP TABLE gift_card_batches")
    op.execute(
        """
        ALTER TABLE checkout_settings
            DROP CONSTRAINT checkout_settings_gift_card_limits,
            DROP COLUMN gift_card_min_load_minor,
            DROP COLUMN gift_card_max_balance_minor,
            DROP COLUMN gift_card_reload,
            DROP COLUMN gift_card_expiry_months
        """
    )
