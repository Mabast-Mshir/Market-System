"""stores, audit log

Revision ID: 0001
Revises:
Create Date: 2026-12-18
"""

from datetime import date

from alembic import op

from migrations.helpers import grant_app
from supermarket.core.partitions import ensure_monthly_partitions

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _months_ahead(d: date, n: int) -> date:
    index = d.year * 12 + d.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE stores (
            id uuid PRIMARY KEY,
            code text NOT NULL UNIQUE,
            name text NOT NULL,
            timezone text NOT NULL,
            business_day_cutoff time NOT NULL DEFAULT '04:00',
            currency_code varchar(3) NOT NULL,
            currency_exponent smallint NOT NULL
                CONSTRAINT stores_exponent CHECK (currency_exponent BETWEEN 0 AND 3),
            prices_include_tax boolean NOT NULL,
            default_locale text NOT NULL DEFAULT 'en',
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    grant_app("stores")
    op.execute(
        """
        CREATE TABLE audit_log (
            id uuid NOT NULL,
            occurred_at timestamptz NOT NULL,
            store_id uuid,
            actor_user_id uuid,
            actor_label text NOT NULL,
            source text NOT NULL,
            action text NOT NULL,
            entity_type text NOT NULL,
            entity_id text NOT NULL,
            before jsonb,
            after jsonb,
            reason text,
            PRIMARY KEY (id, occurred_at)
        ) PARTITION BY RANGE (occurred_at)
        """
    )
    op.execute("CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT")
    op.execute("CREATE INDEX audit_log_entity_idx ON audit_log (entity_type, entity_id)")
    op.execute("CREATE INDEX audit_log_actor_idx ON audit_log (actor_user_id, occurred_at)")
    op.execute("CREATE INDEX audit_log_occurred_idx ON audit_log (occurred_at)")
    grant_app("audit_log", "SELECT, INSERT")
    today = date.today()
    ensure_monthly_partitions(
        op.get_bind(), "audit_log", start=today, through=_months_ahead(today, 3)
    )


def downgrade() -> None:
    op.execute("DROP TABLE audit_log")
    op.execute("DROP TABLE stores")
