"""till PINs and till sessions

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN pin_hash text")
    op.execute("ALTER TABLE sessions ADD COLUMN till_id uuid REFERENCES tills (id)")
    op.execute("CREATE INDEX sessions_till_id_idx ON sessions (till_id) WHERE till_id IS NOT NULL")


def downgrade() -> None:
    # Without the column a till session would turn into a back-office session with the role's
    # full permissions: end every live till session first.
    op.execute(
        "UPDATE sessions SET revoked_at = now() WHERE till_id IS NOT NULL AND revoked_at IS NULL"
    )
    op.execute("DROP INDEX sessions_till_id_idx")
    op.execute("ALTER TABLE sessions DROP COLUMN till_id")
    op.execute("ALTER TABLE users DROP COLUMN pin_hash")
