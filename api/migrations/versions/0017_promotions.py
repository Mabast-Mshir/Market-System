"""promotions, their targets and stores; the promotions.manage permission

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import op

from migrations.helpers import grant_app

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

# Frozen snapshot of the new role grants: do not import it from the app.
NEW_PERMISSIONS = {"manager": ["promotions.manage"], "admin": ["promotions.manage"]}


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE promotions (
            id uuid PRIMARY KEY,
            name jsonb NOT NULL,
            kind text NOT NULL
                CONSTRAINT promotions_kind CHECK (kind IN (
                    'percent_off', 'amount_off', 'fixed_price',
                    'x_for_price', 'buy_x_get_y', 'basket_threshold'
                )),
            priority integer NOT NULL DEFAULT 0
                CONSTRAINT promotions_priority CHECK (priority BETWEEN 0 AND 1000),
            stackable boolean NOT NULL DEFAULT false,
            members_only boolean NOT NULL DEFAULT false,
            starts_at timestamptz NOT NULL,
            ends_at timestamptz NOT NULL,
            x integer,
            y integer,
            percent_bp integer,
            amount_minor bigint,
            price_minor bigint,
            min_spend_minor bigint,
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            cancelled_at timestamptz,
            cancelled_by uuid REFERENCES users (id),
            ended_early_at timestamptz,
            CONSTRAINT promotions_period CHECK (ends_at > starts_at)
        )
        """
    )
    op.execute("CREATE INDEX promotions_period_idx ON promotions (starts_at, ends_at)")
    op.execute(
        """
        CREATE TABLE promotion_targets (
            id uuid PRIMARY KEY,
            promotion_id uuid NOT NULL REFERENCES promotions (id),
            product_id uuid REFERENCES products (id),
            category_id uuid REFERENCES categories (id),
            CONSTRAINT promotion_targets_one CHECK (num_nonnulls(product_id, category_id) = 1),
            CONSTRAINT promotion_targets_unique
                UNIQUE NULLS NOT DISTINCT (promotion_id, product_id, category_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE promotion_stores (
            promotion_id uuid NOT NULL REFERENCES promotions (id),
            store_id uuid NOT NULL REFERENCES stores (id),
            PRIMARY KEY (promotion_id, store_id)
        )
        """
    )
    op.execute("CREATE INDEX promotion_stores_store_idx ON promotion_stores (store_id)")
    grant_app("promotions", "SELECT, INSERT, UPDATE")
    grant_app("promotion_targets", "SELECT, INSERT, DELETE")
    grant_app("promotion_stores", "SELECT, INSERT")

    perms = sa.table("role_permissions", sa.column("role_code"), sa.column("permission"))
    conn = op.get_bind()
    existing = set(conn.execute(sa.text("SELECT code FROM roles")).scalars())
    rows = [
        {"role_code": role, "permission": p}
        for role, ps in NEW_PERMISSIONS.items()
        if role in existing
        for p in ps
    ]
    if rows:
        from sqlalchemy.dialects.postgresql import insert

        conn.execute(insert(perms).values(rows).on_conflict_do_nothing())


def downgrade() -> None:
    names = sorted({p for ps in NEW_PERMISSIONS.values() for p in ps})
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM role_permissions WHERE permission = ANY(:names)"), {"names": names}
    )
    op.execute("DROP TABLE promotion_stores")
    op.execute("DROP TABLE promotion_targets")
    op.execute("DROP TABLE promotions")
