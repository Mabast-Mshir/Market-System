"""loyalty points: the checkout settings, the members' balances and the points ledger

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-22
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

MAX_AMOUNT = 9007199254740991  # frozen: 2**53 - 1


def upgrade() -> None:
    op.execute(
        f"""
        ALTER TABLE checkout_settings
            ADD COLUMN loyalty_enabled boolean NOT NULL DEFAULT false,
            ADD COLUMN earn_points integer NOT NULL DEFAULT 1
                CONSTRAINT checkout_settings_earn_points CHECK (earn_points BETWEEN 1 AND 1000),
            ADD COLUMN earn_per_minor bigint NOT NULL DEFAULT 100
                CONSTRAINT checkout_settings_earn_per
                CHECK (earn_per_minor BETWEEN 1 AND {MAX_AMOUNT}),
            ADD COLUMN redeem_points integer NOT NULL DEFAULT 100
                CONSTRAINT checkout_settings_redeem_points
                CHECK (redeem_points BETWEEN 1 AND 1000000),
            ADD COLUMN redeem_value_minor bigint NOT NULL DEFAULT 100
                CONSTRAINT checkout_settings_redeem_value
                CHECK (redeem_value_minor BETWEEN 1 AND {MAX_AMOUNT}),
            ADD COLUMN min_redeem_points integer NOT NULL DEFAULT 0
                CONSTRAINT checkout_settings_min_redeem
                CHECK (min_redeem_points BETWEEN 0 AND 1000000),
            ADD COLUMN points_expiry_months integer NOT NULL DEFAULT 0
                CONSTRAINT checkout_settings_points_expiry
                CHECK (points_expiry_months BETWEEN 0 AND 120)
        """
    )
    # 1 point per whole currency unit, 100 points worth one unit, whatever the exponent.
    op.execute(
        """
        UPDATE checkout_settings cs
        SET earn_per_minor = CAST(power(10, s.currency_exponent) AS bigint),
            redeem_value_minor = CAST(power(10, s.currency_exponent) AS bigint)
        FROM stores s
        WHERE s.id = cs.store_id
        """
    )
    op.execute(
        """
        CREATE TABLE loyalty_accounts (
            customer_id uuid PRIMARY KEY REFERENCES customers (id),
            balance integer NOT NULL,
            last_activity_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
        """
    )
    grant_app("loyalty_accounts", "SELECT, INSERT, UPDATE (balance, last_activity_at, updated_at)")
    op.execute(
        """
        CREATE TABLE loyalty_entries (
            id uuid PRIMARY KEY,
            customer_id uuid NOT NULL REFERENCES loyalty_accounts (customer_id),
            kind text NOT NULL CONSTRAINT loyalty_entries_kind CHECK (
                kind IN ('earned', 'redeemed', 'reversed', 'refunded', 'expired', 'adjusted')
            ),
            points integer NOT NULL,
            balance_after integer NOT NULL,
            sale_id uuid REFERENCES sales (id),
            return_id uuid REFERENCES returns (id),
            reason text CONSTRAINT loyalty_entries_reason CHECK (char_length(reason) <= 200),
            created_by uuid REFERENCES users (id),
            approved_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            idempotency_key uuid CONSTRAINT loyalty_entries_idempotency_key_key UNIQUE,
            CONSTRAINT loyalty_entries_sign CHECK (
                CASE kind
                    WHEN 'earned' THEN points > 0
                    WHEN 'refunded' THEN points > 0
                    WHEN 'adjusted' THEN points <> 0
                    ELSE points < 0
                END
            ),
            CONSTRAINT loyalty_entries_source CHECK (
                CASE kind
                    WHEN 'earned' THEN sale_id IS NOT NULL
                    WHEN 'redeemed' THEN sale_id IS NOT NULL
                    WHEN 'reversed' THEN return_id IS NOT NULL
                    WHEN 'refunded' THEN return_id IS NOT NULL
                    WHEN 'adjusted' THEN reason IS NOT NULL
                    ELSE true
                END
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX loyalty_entries_customer_idx ON loyalty_entries (customer_id, created_at, id)"
    )
    op.execute(
        "CREATE INDEX loyalty_entries_sale_idx ON loyalty_entries (sale_id) "
        "WHERE sale_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX loyalty_entries_return_idx ON loyalty_entries (return_id) "
        "WHERE return_id IS NOT NULL"
    )
    grant_app("loyalty_entries", "SELECT, INSERT")


def downgrade() -> None:
    op.execute("DROP TABLE loyalty_entries")
    op.execute("DROP TABLE loyalty_accounts")
    op.execute(
        """
        ALTER TABLE checkout_settings
            DROP COLUMN loyalty_enabled,
            DROP COLUMN earn_points,
            DROP COLUMN earn_per_minor,
            DROP COLUMN redeem_points,
            DROP COLUMN redeem_value_minor,
            DROP COLUMN min_redeem_points,
            DROP COLUMN points_expiry_months
        """
    )
