"""sales and returns: what was asked for, to tell a request sent again from another one that uses
its key

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-25
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null for those recorded before. The app role's INSERT covers the whole tables.
    op.execute("ALTER TABLE sales ADD COLUMN request_hash text")
    op.execute("ALTER TABLE returns ADD COLUMN request_hash text")


def downgrade() -> None:
    """Drops data: what each request asked for. Sales and returns stay."""
    op.execute("ALTER TABLE returns DROP COLUMN request_hash")
    op.execute("ALTER TABLE sales DROP COLUMN request_hash")
