"""stock ledger and balances

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18
"""

from datetime import date

from alembic import op

from migrations.helpers import grant_app
from supermarket.core.partitions import ensure_monthly_partitions

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TYPES = (
    "received', 'sold', 'customer_return', 'supplier_return', 'damaged', 'expired', "
    "'unknown_loss', 'count_correction', 'transfer_in', 'transfer_out', 'opening_balance"
)


def _months_ahead(d: date, n: int) -> date:
    index = d.year * 12 + d.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE stock_movements (
            id uuid NOT NULL,
            occurred_at timestamptz NOT NULL,
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            movement_type text NOT NULL
                CONSTRAINT stock_movements_type CHECK (movement_type IN ('{TYPES}')),
            quantity_delta bigint NOT NULL
                CONSTRAINT stock_movements_delta_bounds
                CHECK (quantity_delta <> 0 AND abs(quantity_delta) <= 1000000000000),
            reason text
                CONSTRAINT stock_movements_reason_len CHECK (char_length(reason) <= 500),
            reference_type text,
            reference_id uuid,
            created_by uuid REFERENCES users (id),
            PRIMARY KEY (id, occurred_at)
        ) PARTITION BY RANGE (occurred_at)
        """
    )
    op.execute("CREATE TABLE stock_movements_default PARTITION OF stock_movements DEFAULT")
    op.execute(
        "CREATE INDEX stock_movements_lookup_idx "
        "ON stock_movements (store_id, product_id, occurred_at)"
    )
    grant_app("stock_movements", "SELECT, INSERT")
    today = date.today()
    ensure_monthly_partitions(
        op.get_bind(), "stock_movements", start=today, through=_months_ahead(today, 3)
    )
    op.execute(
        """
        CREATE TABLE stock_balances (
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            quantity bigint NOT NULL,
            updated_at timestamptz NOT NULL,
            PRIMARY KEY (store_id, product_id)
        )
        """
    )
    grant_app("stock_balances")


def downgrade() -> None:
    op.execute("DROP TABLE stock_balances")
    op.execute("DROP TABLE stock_movements")
