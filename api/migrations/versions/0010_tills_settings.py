"""tills, checkout settings, checkout permissions, audit till and approver

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21
"""

import sqlalchemy as sa
from alembic import op

from migrations.helpers import grant_app

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

# Frozen snapshot of the new role grants: do not import it from the app.
_CASHIER = ["till.sell"]
_SUPERVISOR = _CASHIER + [
    "till.void_basket",
    "till.price_override",
    "till.no_sale",
    "till.cash_movement",
    "refunds.issue",
    "refunds.no_receipt",
    "shifts.force_close",
]
_MANAGER = _SUPERVISOR + ["refunds.large", "reports.view", "sales.manual_entry"]
NEW_PERMISSIONS = {
    "cashier": _CASHIER,
    "supervisor": _SUPERVISOR,
    "manager": _MANAGER,
    "admin": _MANAGER + ["tills.manage"],
}

DEFAULT_TENDERS = (
    '[{"code":"cash","kind":"cash","label":{"en":"Cash","ar":"\u0646\u0642\u062f\u064b\u0627"}},'
    '{"code":"card","kind":"recorded","label":{"en":"Card","ar":"\u0628\u0637\u0627\u0642\u0629"},'
    '"requires_reference":true}]'
)


def upgrade() -> None:
    op.execute("ALTER TABLE audit_log ADD COLUMN till_id uuid, ADD COLUMN approved_by uuid")
    op.execute(
        """
        CREATE TABLE tills (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            code text NOT NULL CONSTRAINT tills_code_format CHECK (code ~ '^[A-Z0-9]{1,8}$' AND code <> 'M'),
            name text NOT NULL,
            is_active boolean NOT NULL DEFAULT true,
            device_token_hash bytea UNIQUE,
            device_registered_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT tills_store_code_key UNIQUE (store_id, code)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE till_counters (
            till_id uuid PRIMARY KEY REFERENCES tills (id),
            next_receipt_number integer NOT NULL DEFAULT 1
        )
        """
    )
    # exec_driver_sql: the tenders JSON default contains colons that text() reads as binds.
    op.get_bind().exec_driver_sql(
        f"""
        CREATE TABLE checkout_settings (
            store_id uuid PRIMARY KEY REFERENCES stores (id),
            tax_rounding text NOT NULL DEFAULT 'half_up'
                CONSTRAINT checkout_settings_tax_rounding
                CHECK (tax_rounding IN ('half_up', 'half_even')),
            cash_rounding_minor integer NOT NULL DEFAULT 1
                CONSTRAINT checkout_settings_cash_rounding CHECK (cash_rounding_minor >= 1),
            denominations bigint[] NOT NULL DEFAULT '{{}}'
                CONSTRAINT checkout_settings_denominations CHECK (0 < ALL (denominations)),
            tenders jsonb NOT NULL DEFAULT '{DEFAULT_TENDERS}'::jsonb,
            refund_limit_minor bigint,
            price_override_max_bp integer NOT NULL DEFAULT 5000
                CONSTRAINT checkout_settings_override_bp
                CHECK (price_override_max_bp BETWEEN 0 AND 10000),
            blind_close boolean NOT NULL DEFAULT true,
            till_idle_lock_minutes integer NOT NULL DEFAULT 5
                CONSTRAINT checkout_settings_idle CHECK (till_idle_lock_minutes BETWEEN 1 AND 240),
            receipt_header jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            scale_layouts jsonb NOT NULL DEFAULT '[]'::jsonb,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    for table in ("tills", "till_counters", "checkout_settings"):
        grant_app(table, "SELECT, INSERT, UPDATE")
    op.execute("INSERT INTO checkout_settings (store_id) SELECT id FROM stores")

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
    op.execute("DROP TABLE checkout_settings")
    op.execute("DROP TABLE till_counters")
    op.execute("DROP TABLE tills")
    op.execute("ALTER TABLE audit_log DROP COLUMN approved_by, DROP COLUMN till_id")
