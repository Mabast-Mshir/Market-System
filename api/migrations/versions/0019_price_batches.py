"""prices.batch_id: the price-list import that scheduled a price

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-22
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No new grant: the app role's table-level SELECT, INSERT on prices covers the column.
    op.execute("ALTER TABLE prices ADD COLUMN batch_id uuid")
    op.execute("CREATE INDEX prices_batch_idx ON prices (batch_id)")


def downgrade() -> None:
    op.execute("ALTER TABLE prices DROP COLUMN batch_id")
