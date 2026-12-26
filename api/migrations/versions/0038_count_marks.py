"""stock counts: from when on what was counted of a product still stands

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-25
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Whatever was counted before such a mark, and arrives after it, is not used.
    op.execute(
        """
        CREATE TABLE stock_count_marks (
            id uuid PRIMARY KEY,
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            product_id uuid NOT NULL REFERENCES products (id),
            area text CONSTRAINT stock_count_marks_area CHECK (area IN ('shelf', 'stockroom')),
            reason text NOT NULL CONSTRAINT stock_count_marks_reason
                CHECK (reason IN ('recount', 'taken_out', 'replaced')),
            ledger_position uuid NOT NULL,
            happened_at timestamptz NOT NULL,
            entry_id uuid,
            made_by uuid REFERENCES users (id),
            CONSTRAINT stock_count_marks_entry
                CHECK ((reason = 'replaced') = (entry_id IS NOT NULL AND area IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX stock_count_marks_product_idx ON stock_count_marks "
        "(count_id, product_id, ledger_position)"
    )
    grant_app("stock_count_marks", "SELECT, INSERT")
    # The entries that the phone knew to come before this one, and had no answer for yet.
    op.execute("ALTER TABLE stock_count_entries ADD COLUMN counted_after uuid[]")
    op.execute(
        """
        ALTER TABLE stock_count_dropped_entries
            ADD COLUMN reason text NOT NULL DEFAULT 'recount'
                CONSTRAINT stock_count_dropped_entries_reason
                CHECK (reason IN ('recount', 'taken_out', 'replaced'))
        """
    )


def downgrade() -> None:
    """Drops data: why count entries were dropped, and what was marked for a recount."""
    op.execute("ALTER TABLE stock_count_dropped_entries DROP COLUMN reason")
    op.execute("ALTER TABLE stock_count_entries DROP COLUMN counted_after")
    op.execute("DROP TABLE stock_count_marks")
