"""baskets and basket lines

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE baskets (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            till_id uuid REFERENCES tills (id),
            shift_id uuid REFERENCES shifts (id),
            status text NOT NULL CONSTRAINT baskets_status
                CHECK (status IN ('open', 'suspended', 'completed', 'voided')),
            created_by uuid NOT NULL REFERENCES users (id),
            created_at timestamptz NOT NULL,
            suspended_at timestamptz,
            suspended_by uuid REFERENCES users (id),
            expires_at timestamptz,
            closed_at timestamptz,
            sale_id uuid
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX baskets_one_open_per_till ON baskets (till_id) "
        "WHERE status = 'open'"
    )
    op.execute(
        "CREATE INDEX baskets_suspended_idx ON baskets (store_id, suspended_at) "
        "WHERE status = 'suspended'"
    )
    op.execute(
        "CREATE INDEX baskets_voided_idx ON baskets (store_id, closed_at) "
        "WHERE status = 'voided'"
    )
    grant_app("baskets", "SELECT, INSERT, UPDATE")
    op.execute(
        """
        CREATE TABLE basket_lines (
            id uuid PRIMARY KEY,
            basket_id uuid NOT NULL REFERENCES baskets (id),
            position integer NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            sku text NOT NULL,
            name jsonb NOT NULL,
            unit_type text NOT NULL CONSTRAINT basket_lines_unit_type
                CHECK (unit_type IN ('each', 'weight')),
            tax_class_id uuid NOT NULL REFERENCES tax_classes (id),
            tax_class_code text NOT NULL,
            tax_rate_bp integer NOT NULL CONSTRAINT basket_lines_rate CHECK (tax_rate_bp >= 0),
            barcode text,
            quantity integer NOT NULL CONSTRAINT basket_lines_quantity CHECK (quantity > 0),
            unit_price_minor bigint NOT NULL CONSTRAINT basket_lines_unit_price
                CHECK (unit_price_minor >= 0),
            original_price_minor bigint NOT NULL CONSTRAINT basket_lines_original_price
                CHECK (original_price_minor >= 0),
            price_source text NOT NULL CONSTRAINT basket_lines_price_source
                CHECK (price_source IN ('price', 'label', 'override')),
            amount_minor bigint NOT NULL CONSTRAINT basket_lines_amount CHECK (amount_minor >= 0),
            voided_at timestamptz,
            voided_by uuid REFERENCES users (id),
            voided_till_id uuid REFERENCES tills (id),
            voided_shift_id uuid REFERENCES shifts (id),
            voided_with_basket boolean NOT NULL DEFAULT false,
            void_approved_by uuid REFERENCES users (id),
            override_by uuid REFERENCES users (id),
            override_approved_by uuid REFERENCES users (id),
            override_reason text,
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX basket_lines_basket_idx ON basket_lines (basket_id, position)")
    op.execute(
        "CREATE INDEX basket_lines_voided_idx ON basket_lines (voided_at) "
        "WHERE voided_at IS NOT NULL"
    )
    grant_app("basket_lines", "SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.execute("DROP TABLE basket_lines")
    op.execute("DROP TABLE baskets")
