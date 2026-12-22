"""sales, sale lines and sale payments (insert-only for the app role)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-21
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE sales (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            till_id uuid REFERENCES tills (id),
            shift_id uuid REFERENCES shifts (id),
            basket_id uuid CONSTRAINT sales_basket_key UNIQUE REFERENCES baskets (id),
            idempotency_key uuid NOT NULL CONSTRAINT sales_idempotency_key_key UNIQUE,
            receipt_code text NOT NULL,
            receipt_number integer,
            business_day date NOT NULL,
            occurred_at timestamptz NOT NULL,
            recorded_at timestamptz NOT NULL,
            cashier_id uuid NOT NULL REFERENCES users (id),
            amount_minor bigint NOT NULL CONSTRAINT sales_amount CHECK (amount_minor >= 0),
            tax_minor bigint NOT NULL CONSTRAINT sales_tax CHECK (tax_minor >= 0),
            total_minor bigint NOT NULL CONSTRAINT sales_total CHECK (total_minor >= 0),
            discount_minor bigint NOT NULL CONSTRAINT sales_discount CHECK (discount_minor >= 0),
            cash_rounding_minor bigint NOT NULL DEFAULT 0,
            cash_tendered_minor bigint NOT NULL DEFAULT 0
                CONSTRAINT sales_cash_tendered CHECK (cash_tendered_minor >= 0),
            change_minor bigint NOT NULL DEFAULT 0
                CONSTRAINT sales_change CHECK (change_minor >= 0),
            is_manual boolean NOT NULL DEFAULT false,
            manual_note text,
            CONSTRAINT sales_store_receipt_key UNIQUE (store_id, receipt_code),
            CONSTRAINT sales_till_number_key UNIQUE (till_id, receipt_number)
        )
        """
    )
    # baskets (0013) came first: the completed basket's link to its sale is added now
    op.execute(
        "ALTER TABLE baskets ADD CONSTRAINT baskets_sale_id_fkey "
        "FOREIGN KEY (sale_id) REFERENCES sales (id)"
    )
    op.execute("CREATE INDEX sales_store_day_idx ON sales (store_id, business_day)")
    op.execute("CREATE INDEX sales_till_day_idx ON sales (till_id, business_day)")
    grant_app("sales", "SELECT, INSERT")
    op.execute(
        """
        CREATE TABLE sale_lines (
            id uuid PRIMARY KEY,
            sale_id uuid NOT NULL REFERENCES sales (id),
            position integer NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            sku text NOT NULL,
            name jsonb NOT NULL,
            unit_type text NOT NULL CONSTRAINT sale_lines_unit_type
                CHECK (unit_type IN ('each', 'weight')),
            quantity integer NOT NULL CONSTRAINT sale_lines_quantity CHECK (quantity > 0),
            unit_price_minor bigint NOT NULL CONSTRAINT sale_lines_unit_price
                CHECK (unit_price_minor >= 0),
            original_price_minor bigint NOT NULL CONSTRAINT sale_lines_original_price
                CHECK (original_price_minor >= 0),
            price_source text NOT NULL CONSTRAINT sale_lines_price_source
                CHECK (price_source IN ('price', 'label', 'override')),
            amount_minor bigint NOT NULL CONSTRAINT sale_lines_amount CHECK (amount_minor >= 0),
            discount_minor bigint NOT NULL CONSTRAINT sale_lines_discount
                CHECK (discount_minor >= 0),
            tax_class_code text NOT NULL,
            tax_rate_bp integer NOT NULL CONSTRAINT sale_lines_rate CHECK (tax_rate_bp >= 0),
            tax_minor bigint NOT NULL CONSTRAINT sale_lines_tax CHECK (tax_minor >= 0)
        )
        """
    )
    op.execute("CREATE INDEX sale_lines_sale_idx ON sale_lines (sale_id, position)")
    grant_app("sale_lines", "SELECT, INSERT")
    op.execute(
        """
        CREATE TABLE sale_payments (
            id uuid PRIMARY KEY,
            sale_id uuid NOT NULL REFERENCES sales (id),
            method text NOT NULL,
            is_cash boolean NOT NULL,
            amount_minor bigint NOT NULL CONSTRAINT sale_payments_amount CHECK (amount_minor > 0),
            reference text
        )
        """
    )
    op.execute("CREATE INDEX sale_payments_sale_idx ON sale_payments (sale_id)")
    grant_app("sale_payments", "SELECT, INSERT")


def downgrade() -> None:
    op.execute("DROP TABLE sale_payments")
    op.execute("DROP TABLE sale_lines")
    op.execute("ALTER TABLE baskets DROP CONSTRAINT baskets_sale_id_fkey")
    op.execute("DROP TABLE sales")
