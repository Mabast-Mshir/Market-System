"""reduced stickers that are safe to ask for again

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-25
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null for the markdowns made before. The app role's INSERT covers the whole table.
    op.execute(
        """
        ALTER TABLE markdowns
            ADD COLUMN idempotency_key uuid CONSTRAINT markdowns_idempotency_key_key UNIQUE,
            ADD COLUMN request_hash text,
            ADD CONSTRAINT markdowns_key_with_hash
                CHECK ((idempotency_key IS NULL) = (request_hash IS NULL))
        """
    )


def downgrade() -> None:
    """Drops data: the keys by which a markdown that is sent again is known."""
    op.execute("ALTER TABLE markdowns DROP COLUMN request_hash, DROP COLUMN idempotency_key")
