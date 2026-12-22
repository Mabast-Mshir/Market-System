"""markdown stickers: markdowns, their labels, the sticker serial and the checkout settings

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import context, op

from migrations.helpers import grant_app

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

# Frozen snapshot of the new role grants: do not import it from the app.
NEW_PERMISSIONS = {
    "stock_clerk": ["markdowns.create"],
    "supervisor": ["markdowns.create"],
    "manager": ["markdowns.create"],
    "admin": ["markdowns.create"],
}


# Sticker prefixes tried in this order for a store whose scale layouts take '29'.
PREFIX_CHOICES = [str(n) for n in range(29, 19, -1)]


def _free_prefixes() -> None:
    """Give each store the first sticker prefix (29, 28, ... 20) no scale layout of its uses,
    so no store starts out with stickers that read as scale labels."""
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT store_id, scale_layouts FROM checkout_settings")).all()
    for store_id, layouts in rows:
        used = {str(layout.get("pattern", ""))[:2] for layout in layouts or []}
        free = next((p for p in PREFIX_CHOICES if p not in used), None)
        if free is None:
            raise RuntimeError(
                f"Store {store_id}: scale layouts use every prefix 20-29, so no markdown sticker "
                "prefix is free. Remove a scale layout, then upgrade again."
            )
        if free != "29":
            conn.execute(
                sa.text("UPDATE checkout_settings SET markdown_prefix = :p WHERE store_id = :s"),
                {"p": free, "s": store_id},
            )


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE checkout_settings
            ADD COLUMN markdown_prefix char(2) NOT NULL DEFAULT '29'
                CONSTRAINT checkout_settings_markdown_prefix CHECK (markdown_prefix ~ '^2[0-9]$'),
            ADD COLUMN markdown_max_bp integer NOT NULL DEFAULT 9000
                CONSTRAINT checkout_settings_markdown_max_bp
                CHECK (markdown_max_bp BETWEEN 0 AND 10000),
            ADD COLUMN markdown_label_size text NOT NULL DEFAULT '58x40'
                CONSTRAINT checkout_settings_markdown_label_size
                CHECK (markdown_label_size IN ('58x40', '50x30', '40x30'))
        """
    )
    _free_prefixes()
    op.execute("CREATE SEQUENCE markdown_label_serial MINVALUE 1 MAXVALUE 9999999999 NO CYCLE")
    role = context.config.get_main_option("app_role") or "sm_app"
    op.execute(f'GRANT USAGE ON SEQUENCE markdown_label_serial TO "{role}"')
    op.execute(
        """
        CREATE TABLE markdowns (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            unit_type text NOT NULL CONSTRAINT markdowns_unit_type
                CHECK (unit_type IN ('each', 'weight')),
            quantity_grams integer CONSTRAINT markdowns_quantity
                CHECK (quantity_grams BETWEEN 1 AND 100000),
            shelf_price_minor bigint NOT NULL CONSTRAINT markdowns_shelf_price
                CHECK (shelf_price_minor >= 0),
            original_minor bigint NOT NULL,
            price_minor bigint NOT NULL CONSTRAINT markdowns_price CHECK (price_minor >= 0),
            use_by date,
            reason text NOT NULL,
            label_count integer NOT NULL CONSTRAINT markdowns_label_count
                CHECK (label_count BETWEEN 1 AND 200),
            created_by uuid NOT NULL REFERENCES users (id),
            created_at timestamptz NOT NULL,
            cancelled_at timestamptz,
            cancelled_by uuid REFERENCES users (id),
            CONSTRAINT markdowns_lower CHECK (price_minor < original_minor),
            CONSTRAINT markdowns_weight
                CHECK ((unit_type = 'weight') = (quantity_grams IS NOT NULL))
        )
        """
    )
    op.execute("CREATE INDEX markdowns_store_idx ON markdowns (store_id, created_at, id)")
    grant_app("markdowns", "SELECT, INSERT, UPDATE (cancelled_at, cancelled_by)")
    op.execute(
        """
        CREATE TABLE markdown_labels (
            id uuid PRIMARY KEY,
            markdown_id uuid NOT NULL REFERENCES markdowns (id),
            code char(13) NOT NULL CONSTRAINT markdown_labels_code_key UNIQUE
                CONSTRAINT markdown_labels_code CHECK (code ~ '^[0-9]{13}$'),
            sold_sale_id uuid REFERENCES sales (id),
            sold_at timestamptz,
            voided_at timestamptz,
            CONSTRAINT markdown_labels_sold CHECK ((sold_sale_id IS NULL) = (sold_at IS NULL)),
            CONSTRAINT markdown_labels_once CHECK (sold_sale_id IS NULL OR voided_at IS NULL)
        )
        """
    )
    op.execute("CREATE INDEX markdown_labels_markdown_idx ON markdown_labels (markdown_id)")
    grant_app("markdown_labels", "SELECT, INSERT, UPDATE (sold_sale_id, sold_at, voided_at)")

    op.execute(
        "ALTER TABLE basket_lines ADD COLUMN markdown_label_id uuid REFERENCES markdown_labels (id)"
    )
    op.execute(
        "CREATE INDEX basket_lines_markdown_idx ON basket_lines (markdown_label_id) "
        "WHERE markdown_label_id IS NOT NULL"
    )
    for table, sources in (
        ("basket_lines", "'price', 'label', 'override', 'markdown'"),
        ("sale_lines", "'price', 'label', 'override', 'manual', 'markdown'"),
    ):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_price_source")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_price_source "
            f"CHECK (price_source IN ({sources}))"
        )
    op.execute(
        """
        ALTER TABLE basket_lines ADD CONSTRAINT basket_lines_markdown
            CHECK ((price_source = 'markdown') = (markdown_label_id IS NOT NULL))
        """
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
        from sqlalchemy.dialects.postgresql import insert

        conn.execute(insert(perms).values(rows).on_conflict_do_nothing())


def downgrade() -> None:
    names = sorted({p for ps in NEW_PERMISSIONS.values() for p in ps})
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM role_permissions WHERE permission = ANY(:names)"), {"names": names}
    )
    op.execute("ALTER TABLE basket_lines DROP CONSTRAINT basket_lines_markdown")
    for table, sources in (
        ("basket_lines", "'price', 'label', 'override'"),
        ("sale_lines", "'price', 'label', 'override', 'manual'"),
    ):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_price_source")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_price_source "
            f"CHECK (price_source IN ({sources}))"
        )
    op.execute("ALTER TABLE basket_lines DROP COLUMN markdown_label_id")
    op.execute("DROP TABLE markdown_labels")
    op.execute("DROP TABLE markdowns")
    op.execute("DROP SEQUENCE markdown_label_serial")
    op.execute(
        "ALTER TABLE checkout_settings DROP COLUMN markdown_prefix, "
        "DROP COLUMN markdown_max_bp, DROP COLUMN markdown_label_size"
    )
