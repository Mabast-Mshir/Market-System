"""categories, products, barcodes

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        """
        CREATE TABLE categories (
            id uuid PRIMARY KEY,
            parent_id uuid REFERENCES categories (id),
            name jsonb NOT NULL,
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX categories_parent_idx ON categories (parent_id)")
    op.execute(
        """
        CREATE TABLE products (
            id uuid PRIMARY KEY,
            sku text NOT NULL
                CONSTRAINT products_sku_format CHECK (sku ~ '^[A-Za-z0-9._-]{1,40}$'),
            name jsonb NOT NULL,
            brand text,
            category_id uuid REFERENCES categories (id),
            unit_type text NOT NULL
                CONSTRAINT products_unit_type CHECK (unit_type IN ('each', 'weight')),
            tax_class_id uuid NOT NULL REFERENCES tax_classes (id),
            status text NOT NULL DEFAULT 'active'
                CONSTRAINT products_status CHECK (status IN ('active', 'discontinued')),
            search_text text NOT NULL,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX products_sku_lower_key ON products (lower(sku))")
    op.execute("CREATE INDEX products_sku_order_idx ON products (lower(sku), id)")
    op.execute("CREATE INDEX products_category_idx ON products (category_id)")
    op.execute("CREATE INDEX products_search_trgm ON products USING gin (search_text gin_trgm_ops)")
    op.execute(
        """
        CREATE TABLE barcodes (
            code text PRIMARY KEY,
            product_id uuid NOT NULL REFERENCES products (id),
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX barcodes_product_idx ON barcodes (product_id)")
    grant_app("categories", "SELECT, INSERT")
    grant_app("products", "SELECT, INSERT, UPDATE")
    grant_app("barcodes", "SELECT, INSERT, DELETE")


def downgrade() -> None:
    op.execute("DROP TABLE barcodes")
    op.execute("DROP TABLE products")
    op.execute("DROP TABLE categories")
