"""expiry alerts, adjustments by hand that are safe to send again, and stickers of a batch

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE checkout_settings
            ADD COLUMN expiry_alert_days integer NOT NULL DEFAULT 3
                CONSTRAINT checkout_settings_expiry_alert_days
                CHECK (expiry_alert_days BETWEEN 0 AND 60)
        """
    )
    # movement_id is not a foreign key, as in stock_batch_entries (migration 0028).
    op.execute(
        """
        CREATE TABLE stock_adjustment_keys (
            key uuid PRIMARY KEY,
            movement_id uuid NOT NULL,
            body_hash text NOT NULL
        )
        """
    )
    grant_app("stock_adjustment_keys", "SELECT, INSERT")
    op.execute(
        """
        ALTER TABLE markdowns
            ADD COLUMN batch_id uuid REFERENCES stock_batches (id),
            ADD CONSTRAINT markdowns_batch_dated CHECK (batch_id IS NULL OR use_by IS NOT NULL)
        """
    )
    # What is already on stickers of a product's batches.
    op.execute(
        "CREATE INDEX markdowns_batch_idx ON markdowns (store_id, product_id) "
        "WHERE batch_id IS NOT NULL"
    )


def downgrade() -> None:
    """Drops data: the batch of each markdown, the keys of adjustments, and the expiry setting."""
    op.execute("ALTER TABLE markdowns DROP COLUMN batch_id")
    op.execute("DROP TABLE stock_adjustment_keys")
    op.execute("ALTER TABLE checkout_settings DROP COLUMN expiry_alert_days")
