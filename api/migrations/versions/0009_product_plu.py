"""product PLU

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE products
            ADD COLUMN plu text,
            ADD CONSTRAINT products_plu_key UNIQUE (plu),
            ADD CONSTRAINT products_plu_format CHECK (plu ~ '^[1-9][0-9]{0,5}$' OR plu = '0')
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE products DROP COLUMN plu")
