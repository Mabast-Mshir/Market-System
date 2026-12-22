"""shelf labels: what was last printed per store and product, and the label sheet setting

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-22
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE checkout_settings
            ADD COLUMN shelf_label_sheet text NOT NULL DEFAULT 'a4_3x8'
                CONSTRAINT checkout_settings_shelf_label_sheet
                CHECK (shelf_label_sheet IN ('a4_3x8', 'a4_3x7', 'a4_2x7', 'a4_4x10'))
        """
    )
    op.execute(
        """
        CREATE TABLE shelf_label_prints (
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            content_hash char(64) NOT NULL CONSTRAINT shelf_label_prints_hash
                CHECK (content_hash ~ '^[0-9a-f]{64}$'),
            printed_at timestamptz NOT NULL,
            printed_by uuid NOT NULL REFERENCES users (id),
            PRIMARY KEY (store_id, product_id)
        )
        """
    )
    grant_app("shelf_label_prints", "SELECT, INSERT, UPDATE (content_hash, printed_at, printed_by)")


def downgrade() -> None:
    op.execute("DROP TABLE shelf_label_prints")
    op.execute("ALTER TABLE checkout_settings DROP COLUMN shelf_label_sheet")
