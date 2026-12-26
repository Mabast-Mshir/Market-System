"""goods receipts: what a delivery brought

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The ids are chosen by the phone. The number is given at posting, so it has no gaps.
    op.execute(
        """
        CREATE TABLE goods_receipts (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            number text,
            supplier_id uuid NOT NULL REFERENCES suppliers (id),
            order_id uuid REFERENCES purchase_orders (id),
            version integer NOT NULL DEFAULT 1,
            supplier_document text CONSTRAINT goods_receipts_supplier_document
                CHECK (char_length(supplier_document) <= 60),
            status text NOT NULL CONSTRAINT goods_receipts_status
                CHECK (status IN ('draft', 'posted', 'cancelled')),
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            updated_by uuid REFERENCES users (id),
            updated_at timestamptz NOT NULL,
            posted_by uuid REFERENCES users (id),
            posted_at timestamptz,
            cancelled_at timestamptz,
            differences jsonb,
            CONSTRAINT goods_receipts_number_key UNIQUE (store_id, number),
            CONSTRAINT goods_receipts_posted CHECK (
                (status = 'posted') = (number IS NOT NULL)
                AND (status = 'posted') = (posted_at IS NOT NULL)
                AND (status = 'posted') = (differences IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX goods_receipts_list_idx ON goods_receipts "
        "(store_id, (status = 'draft') DESC, created_at DESC, id DESC)"
    )
    op.execute("CREATE INDEX goods_receipts_order_idx ON goods_receipts (order_id)")
    op.execute("CREATE INDEX goods_receipts_supplier_idx ON goods_receipts (supplier_id)")
    grant_app("goods_receipts", "SELECT, INSERT, UPDATE")  # cancelled, never deleted
    # movement_id has no foreign key: movements move between partitions (migration 0028).
    op.execute(
        """
        CREATE TABLE goods_receipt_lines (
            id uuid PRIMARY KEY,
            receipt_id uuid NOT NULL REFERENCES goods_receipts (id),
            version integer NOT NULL DEFAULT 1,
            position integer NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            order_line_id uuid REFERENCES purchase_order_lines (id),
            quantity bigint NOT NULL,
            damaged_quantity bigint NOT NULL,
            pack_size integer NOT NULL CONSTRAINT goods_receipt_lines_pack_size
                CHECK (pack_size BETWEEN 1 AND 1000000),
            pack_cost_minor bigint CONSTRAINT goods_receipt_lines_pack_cost
                CHECK (pack_cost_minor BETWEEN 0 AND 1000000000000),
            cost_source text CONSTRAINT goods_receipt_lines_cost_source
                CHECK (cost_source IN ('order', 'supplier', 'typed')),
            lot_code text
                CONSTRAINT goods_receipt_lines_lot_code CHECK (char_length(lot_code) <= 60),
            expiry_date date,
            batch_id uuid REFERENCES stock_batches (id),
            movement_id uuid,
            CONSTRAINT goods_receipt_lines_quantity CHECK (
                quantity >= 0 AND damaged_quantity >= 0 AND quantity + damaged_quantity > 0
            ),
            CONSTRAINT goods_receipt_lines_lot_dated
                CHECK (lot_code IS NULL OR expiry_date IS NOT NULL),
            CONSTRAINT goods_receipt_lines_known_cost
                CHECK (cost_source = 'typed' OR (cost_source IS NULL) = (pack_cost_minor IS NULL)),
            CONSTRAINT goods_receipt_lines_position_key UNIQUE (receipt_id, position)
        )
        """
    )
    op.execute("CREATE INDEX goods_receipt_lines_product_idx ON goods_receipt_lines (product_id)")
    op.execute("CREATE INDEX goods_receipt_lines_order_idx ON goods_receipt_lines (order_line_id)")
    grant_app("goods_receipt_lines")  # a draft's lines can be removed
    # The ids of removed lines, so that a late request cannot bring one back.
    op.execute(
        """
        CREATE TABLE goods_receipt_deleted_lines (
            line_id uuid PRIMARY KEY,
            receipt_id uuid NOT NULL REFERENCES goods_receipts (id),
            deleted_by uuid REFERENCES users (id),
            deleted_at timestamptz NOT NULL
        )
        """
    )
    op.execute(
        "CREATE INDEX goods_receipt_deleted_lines_receipt_idx "
        "ON goods_receipt_deleted_lines (receipt_id)"
    )
    grant_app("goods_receipt_deleted_lines", "SELECT, INSERT")


def downgrade() -> None:
    """Drops data: all deliveries. The stock they brought stays."""
    op.execute("DROP TABLE goods_receipt_deleted_lines")
    op.execute("DROP TABLE goods_receipt_lines")
    op.execute("DROP TABLE goods_receipts")
