"""a summary of each day's sales per product, and what to reorder

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE checkout_settings
            ADD COLUMN reorder_sales_days integer NOT NULL DEFAULT 28
                CONSTRAINT checkout_settings_reorder_sales_days
                CHECK (reorder_sales_days BETWEEN 7 AND 90),
            ADD COLUMN reorder_cover_days integer NOT NULL DEFAULT 7
                CONSTRAINT checkout_settings_reorder_cover_days
                CHECK (reorder_cover_days BETWEEN 1 AND 60)
        """
    )
    # The ledger grows in time order, so a small BRIN index finds one day of it. On the
    # partitioned parent: every partition gets it, and those attached later too.
    op.execute(
        "CREATE INDEX stock_movements_occurred_idx ON stock_movements "
        "USING brin (occurred_at) WITH (autosummarize = on)"
    )
    # The days whose sales are in product_daily_sales, also those on which nothing was sold.
    op.execute(
        """
        CREATE TABLE daily_sales_days (
            store_id uuid NOT NULL REFERENCES stores (id),
            business_day date NOT NULL,
            summarised_at timestamptz NOT NULL,
            PRIMARY KEY (store_id, business_day)
        )
        """
    )
    grant_app("daily_sales_days", "SELECT, INSERT, UPDATE (summarised_at)")
    op.execute(
        """
        CREATE TABLE product_daily_sales (
            store_id uuid NOT NULL,
            business_day date NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            quantity_sold bigint NOT NULL
                CONSTRAINT product_daily_sales_sold CHECK (quantity_sold >= 0),
            quantity_returned bigint NOT NULL
                CONSTRAINT product_daily_sales_returned CHECK (quantity_returned >= 0),
            PRIMARY KEY (store_id, business_day, product_id),
            CONSTRAINT product_daily_sales_day_fkey
                FOREIGN KEY (store_id, business_day) REFERENCES daily_sales_days
        )
        """
    )
    grant_app("product_daily_sales", "SELECT, INSERT, DELETE")  # a day is replaced as a whole
    # Rebuilt as a whole. A product without a usable supplier has its figures and no packs.
    op.execute(
        """
        CREATE TABLE purchase_suggestions (
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            supplier_id uuid REFERENCES suppliers (id),
            pack_size integer,
            packs integer
                CONSTRAINT purchase_suggestions_packs CHECK (packs BETWEEN 1 AND 100000),
            capped boolean NOT NULL,
            lead_time_days integer,
            balance bigint NOT NULL,
            on_order bigint NOT NULL,
            min_level bigint NOT NULL,
            reorder_level bigint NOT NULL,
            sold bigint NOT NULL CONSTRAINT purchase_suggestions_sold CHECK (sold >= 0),
            sales_days integer NOT NULL,
            cover_days integer NOT NULL,
            suggested_at timestamptz NOT NULL,
            PRIMARY KEY (store_id, product_id),
            CONSTRAINT purchase_suggestions_supplied CHECK (
                num_nonnulls(supplier_id, pack_size, packs, lead_time_days) IN (0, 4)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX purchase_suggestions_supplier_idx "
        "ON purchase_suggestions (store_id, supplier_id)"
    )
    grant_app("purchase_suggestions", "SELECT, INSERT, DELETE")
    # When a store's suggestions were last rebuilt, also if that found nothing to order.
    op.execute(
        """
        CREATE TABLE suggestion_refreshes (
            store_id uuid PRIMARY KEY REFERENCES stores (id),
            refreshed_at timestamptz NOT NULL
        )
        """
    )
    grant_app("suggestion_refreshes", "SELECT, INSERT, UPDATE (refreshed_at)")


def downgrade() -> None:
    """Drops data: suggestions and their settings, and daily sales (an upgrade sums them up again)."""
    op.execute("DROP TABLE suggestion_refreshes")
    op.execute("DROP TABLE purchase_suggestions")
    op.execute("DROP TABLE product_daily_sales")
    op.execute("DROP TABLE daily_sales_days")
    op.execute("DROP INDEX stock_movements_occurred_idx")
    op.execute(
        "ALTER TABLE checkout_settings DROP COLUMN reorder_sales_days, "
        "DROP COLUMN reorder_cover_days"
    )
