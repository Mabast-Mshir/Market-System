"""sale lines may come from a manual sale: allow price_source 'manual'

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-21
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sale_lines DROP CONSTRAINT sale_lines_price_source")
    op.execute(
        """
        ALTER TABLE sale_lines ADD CONSTRAINT sale_lines_price_source
            CHECK (price_source IN ('price', 'label', 'override', 'manual'))
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE sale_lines DROP CONSTRAINT sale_lines_price_source")
    op.execute(
        """
        ALTER TABLE sale_lines ADD CONSTRAINT sale_lines_price_source
            CHECK (price_source IN ('price', 'label', 'override'))
        """
    )
