"""sale_discounts: the promotions a sale's lines received (insert-only for the app role)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-22
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE sale_discounts (
            id uuid PRIMARY KEY,
            sale_id uuid NOT NULL REFERENCES sales (id),
            sale_line_id uuid REFERENCES sale_lines (id),
            promotion_id uuid NOT NULL REFERENCES promotions (id),
            name jsonb NOT NULL,
            kind text NOT NULL,
            discount_minor bigint NOT NULL
                CONSTRAINT sale_discounts_discount CHECK (discount_minor > 0)
        )
        """
    )
    op.execute("CREATE INDEX sale_discounts_sale_idx ON sale_discounts (sale_id)")
    op.execute("CREATE INDEX sale_discounts_promotion_idx ON sale_discounts (promotion_id)")
    grant_app("sale_discounts", "SELECT, INSERT")


def downgrade() -> None:
    op.execute("DROP TABLE sale_discounts")
