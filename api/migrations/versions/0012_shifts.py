"""shifts, drawer entries and cash movements

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE shifts (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            till_id uuid NOT NULL REFERENCES tills (id),
            user_id uuid NOT NULL REFERENCES users (id),
            business_day date NOT NULL,
            opened_at timestamptz NOT NULL,
            opening_float_minor bigint NOT NULL CONSTRAINT shifts_float_nonneg
                CHECK (opening_float_minor >= 0),
            opening_counts jsonb,
            closed_at timestamptz,
            closed_by uuid REFERENCES users (id),
            closing_counts jsonb,
            counted_minor bigint,
            expected_minor bigint,
            variance_minor bigint
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX shifts_one_open_per_till ON shifts (till_id) WHERE closed_at IS NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX shifts_one_open_per_user ON shifts (user_id) WHERE closed_at IS NULL"
    )
    op.execute("CREATE INDEX shifts_store_day_idx ON shifts (store_id, business_day)")
    grant_app("shifts", "SELECT, INSERT, UPDATE")
    op.execute(
        """
        CREATE TABLE drawer_entries (
            id uuid PRIMARY KEY,
            shift_id uuid NOT NULL REFERENCES shifts (id),
            kind text NOT NULL CONSTRAINT drawer_entries_kind
                CHECK (kind IN ('float', 'sale', 'refund', 'paid_in', 'paid_out', 'pickup')),
            amount_minor bigint NOT NULL,
            -- money into the drawer is positive, money out negative; a float may be zero
            CONSTRAINT drawer_entries_sign CHECK (
                (kind IN ('float', 'sale') AND amount_minor >= 0)
                OR (kind = 'paid_in' AND amount_minor > 0)
                OR (kind = 'refund' AND amount_minor <= 0)
                OR (kind IN ('paid_out', 'pickup') AND amount_minor < 0)
            ),
            reference_type text,
            reference_id uuid,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX drawer_entries_shift_idx ON drawer_entries (shift_id)")
    grant_app("drawer_entries", "SELECT, INSERT")
    op.execute(
        """
        CREATE TABLE cash_movements (
            id uuid PRIMARY KEY,
            shift_id uuid NOT NULL REFERENCES shifts (id),
            idempotency_key uuid NOT NULL CONSTRAINT cash_movements_idempotency_key_key UNIQUE,
            kind text NOT NULL CONSTRAINT cash_movements_kind
                CHECK (kind IN ('paid_in', 'paid_out', 'pickup')),
            amount_minor bigint NOT NULL CONSTRAINT cash_movements_amount CHECK (amount_minor > 0),
            reason text NOT NULL CONSTRAINT cash_movements_reason
                CHECK (char_length(reason) BETWEEN 1 AND 200),
            created_by uuid NOT NULL REFERENCES users (id),
            approved_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX cash_movements_shift_idx ON cash_movements (shift_id)")
    grant_app("cash_movements", "SELECT, INSERT")


def downgrade() -> None:
    op.execute("DROP TABLE cash_movements")
    op.execute("DROP TABLE drawer_entries")
    op.execute("DROP TABLE shifts")
