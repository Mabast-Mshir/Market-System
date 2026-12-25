"""stock count entries that reach the server long after they were counted

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-25
"""

from alembic import context, op

from migrations.helpers import grant_app

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # How long an entry waited on its phone: for the reviewer to see, nothing is worked out from
    # it. counted_at is when it was counted.
    op.execute(
        """
        ALTER TABLE stock_count_entries
            ADD COLUMN waited_seconds integer NOT NULL DEFAULT 0
                CONSTRAINT stock_count_entries_waited CHECK (waited_seconds >= 0)
        """
    )
    # A stockroom entry that arrives after a later shelf entry changes that one's figure.
    grant_app("stock_count_entries", "UPDATE (corrected_at_entry)")


def downgrade() -> None:
    """Drops data: how long each count entry waited to be sent."""
    role = context.config.get_main_option("app_role") or "sm_app"
    op.execute(f'REVOKE UPDATE (corrected_at_entry) ON stock_count_entries FROM "{role}"')
    op.execute("ALTER TABLE stock_count_entries DROP COLUMN waited_seconds")
