"""which products track expiry, and the batches of stock with an expiry date

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-23
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL = inherit: a product from its category, a category from its parent.
    op.execute("ALTER TABLE categories ADD COLUMN track_expiry boolean")
    grant_app("categories", "UPDATE (track_expiry)")
    op.execute("ALTER TABLE products ADD COLUMN track_expiry boolean")
    op.execute(
        """
        CREATE TABLE stock_batches (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            lot_code text CONSTRAINT stock_batches_lot_code CHECK (char_length(lot_code) <= 60),
            expiry_date date NOT NULL,
            received_at timestamptz NOT NULL,
            quantity_received bigint NOT NULL
                CONSTRAINT stock_batches_quantity_received CHECK (quantity_received > 0),
            quantity_remaining bigint NOT NULL
                CONSTRAINT stock_batches_quantity_remaining CHECK (quantity_remaining >= 0)
        )
        """
    )
    op.execute(
        "CREATE INDEX stock_batches_open_idx ON stock_batches (store_id, product_id, expiry_date) "
        "WHERE quantity_remaining > 0"
    )
    op.execute(
        "CREATE INDEX stock_batches_expiry_idx ON stock_batches (store_id, expiry_date) "
        "WHERE quantity_remaining > 0"
    )
    grant_app("stock_batches", "SELECT, INSERT, UPDATE (quantity_remaining)")
    # (movement_id, occurred_at) is the movement's key, without a foreign key: making a monthly
    # partition moves movements out of the default one by delete and insert, which a foreign
    # key would refuse.
    op.execute(
        """
        CREATE TABLE stock_batch_entries (
            id uuid PRIMARY KEY,
            batch_id uuid NOT NULL REFERENCES stock_batches (id),
            movement_id uuid NOT NULL,
            occurred_at timestamptz NOT NULL,
            quantity_delta bigint NOT NULL
                CONSTRAINT stock_batch_entries_quantity_delta CHECK (quantity_delta <> 0)
        )
        """
    )
    op.execute("CREATE INDEX stock_batch_entries_batch_idx ON stock_batch_entries (batch_id)")
    grant_app("stock_batch_entries", "SELECT, INSERT")


def downgrade() -> None:
    """Drops data: every batch with its date and lot, and which products track expiry."""
    op.execute("DROP TABLE stock_batch_entries")
    op.execute("DROP TABLE stock_batches")
    op.execute("ALTER TABLE products DROP COLUMN track_expiry")
    op.execute("ALTER TABLE categories DROP COLUMN track_expiry")
