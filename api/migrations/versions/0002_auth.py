"""roles, role permissions, users

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

import sqlalchemy as sa
from alembic import op

from migrations.helpers import grant_app
from supermarket.auth.permissions import DEFAULT_ROLE_PERMISSIONS, ROLE_NAMES

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE roles (code text PRIMARY KEY, name text NOT NULL)")
    op.execute(
        """
        CREATE TABLE role_permissions (
            role_code text NOT NULL REFERENCES roles (code),
            permission text NOT NULL,
            PRIMARY KEY (role_code, permission)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE users (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            username text NOT NULL
                CONSTRAINT users_username_lower CHECK (username = lower(username)),
            display_name text NOT NULL,
            password_hash text NOT NULL,
            role_code text NOT NULL REFERENCES roles (code),
            is_active boolean NOT NULL DEFAULT true,
            failed_login_count integer NOT NULL DEFAULT 0,
            locked_until timestamptz,
            password_changed_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX users_username_key ON users (username)")
    op.execute("CREATE INDEX users_role_idx ON users (role_code)")
    for table in ("roles", "role_permissions", "users"):
        grant_app(table)

    roles = sa.table("roles", sa.column("code"), sa.column("name"))
    perms = sa.table("role_permissions", sa.column("role_code"), sa.column("permission"))
    op.bulk_insert(roles, [{"code": c, "name": ROLE_NAMES[c]} for c in DEFAULT_ROLE_PERMISSIONS])
    op.bulk_insert(
        perms,
        [
            {"role_code": code, "permission": p.value}
            for code, ps in DEFAULT_ROLE_PERMISSIONS.items()
            for p in sorted(ps)
        ],
    )


def downgrade() -> None:
    op.execute("DROP TABLE users")
    op.execute("DROP TABLE role_permissions")
    op.execute("DROP TABLE roles")
