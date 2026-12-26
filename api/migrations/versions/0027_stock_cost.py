"""the unit cost of each stock movement, the average cost of each balance, and the
permissions of the supply phase

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-23
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import insert

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

# Frozen snapshot of the new role grants: do not import it from the app.
NEW_PERMISSIONS = {
    "supervisor": ["refunds.credit_as_cash"],
    "stock_clerk": ["goods_in.receive", "stock_counts.count"],
    "manager": [
        "suppliers.manage",
        "purchase_orders.manage",
        "goods_in.receive",
        "goods_in.no_order",
        "goods_in.correct",
        "supplier_returns.manage",
        "costs.view",
        "stock_counts.count",
        "stock_counts.post",
        "refunds.credit_as_cash",
    ],
    "admin": [
        "suppliers.manage",
        "purchase_orders.manage",
        "goods_in.receive",
        "goods_in.no_order",
        "goods_in.correct",
        "supplier_returns.manage",
        "costs.view",
        "stock_counts.count",
        "stock_counts.post",
        "refunds.credit_as_cash",
    ],
}


def upgrade() -> None:
    # On the partitioned parent, so every partition gets the column and the check, and the
    # partitions made later copy them. Costs before this migration stay unknown (NULL).
    # Adding a CHECK scans the whole table, here every partition, under an exclusive lock that
    # blocks sales: upgrade with the tills closed.
    op.execute(
        "ALTER TABLE stock_movements ADD COLUMN unit_cost_micro bigint "
        "CONSTRAINT stock_movements_unit_cost CHECK (unit_cost_micro >= 0)"
    )
    op.execute(
        "ALTER TABLE stock_balances ADD COLUMN avg_cost_micro bigint "
        "CONSTRAINT stock_balances_avg_cost CHECK (avg_cost_micro >= 0)"
    )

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
        conn.execute(insert(perms).values(rows).on_conflict_do_nothing())


def downgrade() -> None:
    """Drops data: every average cost, and the cost of each movement."""
    names = sorted({p for ps in NEW_PERMISSIONS.values() for p in ps})
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM role_permissions WHERE permission = ANY(:names)"), {"names": names}
    )
    op.execute("ALTER TABLE stock_balances DROP COLUMN avg_cost_micro")
    op.execute("ALTER TABLE stock_movements DROP COLUMN unit_cost_micro")
