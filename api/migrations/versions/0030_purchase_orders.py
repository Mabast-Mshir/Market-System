"""purchase orders, and the numbers of the supply documents

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

_COUNTERS = ("next_po_number", "next_gr_number", "next_sr_number", "next_sc_number")


def upgrade() -> None:
    for column in _COUNTERS:
        op.execute(
            f"ALTER TABLE store_counters ADD COLUMN {column} integer NOT NULL DEFAULT 1 "
            f"CONSTRAINT store_counters_{column} CHECK ({column} >= 1)"
        )
    op.execute(
        """
        CREATE TABLE purchase_orders (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            number text NOT NULL,
            supplier_id uuid NOT NULL REFERENCES suppliers (id),
            status text NOT NULL CONSTRAINT purchase_orders_status CHECK
                (status IN ('draft', 'sent', 'partly_received', 'received', 'cancelled')),
            expected_date date,
            notes text CONSTRAINT purchase_orders_notes CHECK (char_length(notes) <= 1000),
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            sent_at timestamptz,
            closed_at timestamptz,
            closed_short boolean NOT NULL DEFAULT false,
            cancelled_at timestamptz,
            idempotency_key uuid NOT NULL
                CONSTRAINT purchase_orders_idempotency_key_key UNIQUE,
            request_hash text NOT NULL,
            left_out jsonb NOT NULL DEFAULT '[]',
            CONSTRAINT purchase_orders_number_key UNIQUE (store_id, number)
        )
        """
    )
    op.execute(
        "CREATE INDEX purchase_orders_newest_idx "
        "ON purchase_orders (store_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE INDEX purchase_orders_supplier_idx "
        "ON purchase_orders (supplier_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE INDEX purchase_orders_open_idx ON purchase_orders (store_id) "
        "WHERE status IN ('sent', 'partly_received')"
    )
    grant_app("purchase_orders", "SELECT, INSERT, UPDATE")  # cancelled, never deleted
    op.execute(
        """
        CREATE TABLE purchase_order_lines (
            id uuid PRIMARY KEY,
            order_id uuid NOT NULL REFERENCES purchase_orders (id),
            position integer NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            supplier_sku text
                CONSTRAINT purchase_order_lines_sku CHECK (char_length(supplier_sku) <= 60),
            pack_size integer NOT NULL CONSTRAINT purchase_order_lines_pack_size
                CHECK (pack_size BETWEEN 1 AND 1000000),
            packs integer NOT NULL
                CONSTRAINT purchase_order_lines_packs CHECK (packs BETWEEN 1 AND 100000),
            pack_cost_minor bigint CONSTRAINT purchase_order_lines_pack_cost
                CHECK (pack_cost_minor BETWEEN 0 AND 1000000000000),
            quantity_received bigint NOT NULL DEFAULT 0
                CONSTRAINT purchase_order_lines_received CHECK (quantity_received >= 0),
            CONSTRAINT purchase_order_lines_product_key UNIQUE (order_id, product_id)
        )
        """
    )
    op.execute("CREATE INDEX purchase_order_lines_product_idx ON purchase_order_lines (product_id)")
    grant_app("purchase_order_lines")  # a draft's lines are replaced


def downgrade() -> None:
    """Drops data: all purchase orders, and the counters of the documents' numbers."""
    op.execute("DROP TABLE purchase_order_lines")
    op.execute("DROP TABLE purchase_orders")
    for column in _COUNTERS:
        op.execute(f"ALTER TABLE store_counters DROP COLUMN {column}")
