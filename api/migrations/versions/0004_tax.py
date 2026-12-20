"""tax classes and rates

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-18
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tax_classes (
            id uuid PRIMARY KEY,
            code text NOT NULL UNIQUE,
            name text NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE tax_rates (
            id uuid PRIMARY KEY,
            tax_class_id uuid NOT NULL REFERENCES tax_classes (id),
            rate_bp integer NOT NULL
                CONSTRAINT tax_rates_rate_bp CHECK (rate_bp BETWEEN 0 AND 10000),
            effective_from timestamptz NOT NULL,
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX tax_rates_class_idx ON tax_rates (tax_class_id, effective_from)")
    grant_app("tax_classes", "SELECT, INSERT")
    grant_app("tax_rates", "SELECT, INSERT")  # rates are scheduled, never edited


def downgrade() -> None:
    op.execute("DROP TABLE tax_rates")
    op.execute("DROP TABLE tax_classes")
