"""prices

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-18
"""

from alembic import context, op

from migrations.helpers import grant_app

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE prices (
            id uuid PRIMARY KEY,
            product_id uuid NOT NULL REFERENCES products (id),
            store_id uuid NOT NULL REFERENCES stores (id),
            amount_minor bigint NOT NULL
                CONSTRAINT prices_amount_nonneg CHECK (amount_minor >= 0),
            effective_from timestamptz NOT NULL,
            effective_to timestamptz,
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            cancelled_at timestamptz,
            cancelled_by uuid REFERENCES users (id),
            CONSTRAINT prices_period CHECK (effective_to IS NULL OR effective_to > effective_from)
        )
        """
    )
    op.execute("CREATE INDEX prices_lookup_idx ON prices (product_id, store_id, effective_from)")
    grant_app("prices", "SELECT, INSERT")
    role = context.config.get_main_option("app_role") or "sm_app"
    op.execute(f'GRANT UPDATE (cancelled_at, cancelled_by) ON "prices" TO "{role}"')


def downgrade() -> None:
    op.execute("DROP TABLE prices")
