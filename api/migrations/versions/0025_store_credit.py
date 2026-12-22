"""store credit: the checkout settings, the credit note a return issues, and indexes for the
money-owed report

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-22
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE checkout_settings
            ADD COLUMN store_credit_refunds text NOT NULL DEFAULT 'no_receipt'
                CONSTRAINT checkout_settings_store_credit_refunds
                CHECK (store_credit_refunds IN ('off', 'no_receipt', 'always')),
            ADD COLUMN store_credit_expiry_months integer NOT NULL DEFAULT 0
                CONSTRAINT checkout_settings_store_credit_expiry
                CHECK (store_credit_expiry_months BETWEEN 0 AND 120)
        """
    )
    # returns is insert-only for sm_app (SELECT, INSERT on the table covers the new column)
    op.execute(
        "ALTER TABLE returns ADD COLUMN stored_value_account_id uuid "
        "REFERENCES stored_value_accounts (id)"
    )
    op.execute(
        "CREATE UNIQUE INDEX returns_stored_value_account_key ON returns "
        "(stored_value_account_id) WHERE stored_value_account_id IS NOT NULL"
    )
    # the money-owed report: balances by issuing store and kind, entries by time
    op.execute(
        "CREATE INDEX stored_value_accounts_owed_idx ON stored_value_accounts "
        "(issued_store_id, kind) INCLUDE (balance_minor) WHERE balance_minor > 0"
    )
    op.execute("CREATE INDEX stored_value_entries_created_idx ON stored_value_entries (created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX stored_value_entries_created_idx")
    op.execute("DROP INDEX stored_value_accounts_owed_idx")
    op.execute("DROP INDEX returns_stored_value_account_key")
    op.execute("ALTER TABLE returns DROP COLUMN stored_value_account_id")
    op.execute(
        """
        ALTER TABLE checkout_settings
            DROP COLUMN store_credit_refunds,
            DROP COLUMN store_credit_expiry_months
        """
    )
