"""returns, return lines (insert-only for the app role) and the per-store manual-sale counter

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-21
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE returns (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            till_id uuid NOT NULL REFERENCES tills (id),
            shift_id uuid NOT NULL REFERENCES shifts (id),
            sale_id uuid REFERENCES sales (id),
            idempotency_key uuid NOT NULL CONSTRAINT returns_idempotency_key_key UNIQUE,
            receipt_code text NOT NULL,
            receipt_number integer NOT NULL,
            business_day date NOT NULL,
            occurred_at timestamptz NOT NULL,
            created_by uuid NOT NULL REFERENCES users (id),
            approved_by uuid REFERENCES users (id),
            refund_minor bigint NOT NULL CONSTRAINT returns_refund CHECK (refund_minor >= 0),
            tax_minor bigint NOT NULL CONSTRAINT returns_tax CHECK (tax_minor >= 0),
            method text NOT NULL,
            is_cash boolean NOT NULL,
            reference text,
            cash_rounding_minor bigint NOT NULL DEFAULT 0,
            reason text,
            CONSTRAINT returns_store_receipt_key UNIQUE (store_id, receipt_code),
            CONSTRAINT returns_till_number_key UNIQUE (till_id, receipt_number)
        )
        """
    )
    op.execute("CREATE INDEX returns_store_day_idx ON returns (store_id, business_day)")
    op.execute("CREATE INDEX returns_sale_idx ON returns (sale_id)")
    grant_app("returns", "SELECT, INSERT")
    op.execute(
        """
        CREATE TABLE return_lines (
            id uuid PRIMARY KEY,
            return_id uuid NOT NULL REFERENCES returns (id),
            sale_line_id uuid REFERENCES sale_lines (id),
            product_id uuid NOT NULL REFERENCES products (id),
            quantity integer NOT NULL CONSTRAINT return_lines_quantity CHECK (quantity > 0),
            unit_price_minor bigint NOT NULL CONSTRAINT return_lines_unit_price
                CHECK (unit_price_minor >= 0),
            refund_minor bigint NOT NULL CONSTRAINT return_lines_refund CHECK (refund_minor >= 0),
            tax_rate_bp integer NOT NULL CONSTRAINT return_lines_rate CHECK (tax_rate_bp >= 0),
            tax_minor bigint NOT NULL CONSTRAINT return_lines_tax CHECK (tax_minor >= 0),
            disposition text NOT NULL CONSTRAINT return_lines_disposition
                CHECK (disposition IN ('sellable', 'waste'))
        )
        """
    )
    op.execute("CREATE INDEX return_lines_return_idx ON return_lines (return_id)")
    op.execute("CREATE INDEX return_lines_sale_line_idx ON return_lines (sale_line_id)")
    grant_app("return_lines", "SELECT, INSERT")
    op.execute(
        """
        CREATE TABLE store_counters (
            store_id uuid PRIMARY KEY REFERENCES stores (id),
            next_manual_number integer NOT NULL DEFAULT 1
                CONSTRAINT store_counters_next CHECK (next_manual_number >= 1)
        )
        """
    )
    grant_app("store_counters", "SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.execute("DROP TABLE store_counters")
    op.execute("DROP TABLE return_lines")
    op.execute("DROP TABLE returns")
