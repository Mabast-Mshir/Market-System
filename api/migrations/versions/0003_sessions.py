"""sessions

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE sessions (
            id uuid PRIMARY KEY,
            token_hash bytea NOT NULL,
            user_id uuid NOT NULL REFERENCES users (id),
            created_at timestamptz NOT NULL,
            last_seen_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX sessions_token_hash_key ON sessions (token_hash)")
    op.execute("CREATE INDEX sessions_user_idx ON sessions (user_id)")
    grant_app("sessions")


def downgrade() -> None:
    op.execute("DROP TABLE sessions")
