"""suppliers, what they sell, and each store's stock levels

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-23
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE suppliers (
            id uuid PRIMARY KEY,
            code text NOT NULL
                CONSTRAINT suppliers_code_key UNIQUE
                CONSTRAINT suppliers_code CHECK (code ~ '^[0-9A-Z-]{1,20}$'),
            name text NOT NULL
                CONSTRAINT suppliers_name CHECK (char_length(name) BETWEEN 1 AND 120),
            contact_name text
                CONSTRAINT suppliers_contact_name CHECK (char_length(contact_name) <= 120),
            phone text CONSTRAINT suppliers_phone CHECK (char_length(phone) <= 20),
            email text CONSTRAINT suppliers_email CHECK (char_length(email) <= 254),
            address text CONSTRAINT suppliers_address CHECK (char_length(address) <= 500),
            notes text CONSTRAINT suppliers_notes CHECK (char_length(notes) <= 1000),
            lead_time_days integer NOT NULL DEFAULT 1
                CONSTRAINT suppliers_lead_time_days CHECK (lead_time_days BETWEEN 0 AND 365),
            active boolean NOT NULL,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
        """
    )
    grant_app("suppliers", "SELECT, INSERT, UPDATE")  # deactivated, never deleted
    op.execute(
        """
        CREATE TABLE supplier_products (
            supplier_id uuid NOT NULL REFERENCES suppliers (id),
            product_id uuid NOT NULL REFERENCES products (id),
            supplier_sku text
                CONSTRAINT supplier_products_sku CHECK (char_length(supplier_sku) <= 60),
            pack_size integer NOT NULL
                CONSTRAINT supplier_products_pack_size CHECK (pack_size BETWEEN 1 AND 1000000),
            pack_cost_minor bigint
                CONSTRAINT supplier_products_pack_cost
                CHECK (pack_cost_minor BETWEEN 0 AND 1000000000000),
            case_barcode text,
            is_preferred boolean NOT NULL,
            updated_at timestamptz NOT NULL,
            PRIMARY KEY (supplier_id, product_id)
        )
        """
    )
    op.execute("CREATE INDEX supplier_products_product_idx ON supplier_products (product_id)")
    op.execute(
        "CREATE UNIQUE INDEX supplier_products_preferred_key ON supplier_products (product_id) "
        "WHERE is_preferred"
    )
    # not unique: several suppliers of one product may record the maker's case barcode (R16)
    op.execute(
        "CREATE INDEX supplier_products_case_barcode_idx ON supplier_products (case_barcode) "
        "WHERE case_barcode IS NOT NULL"
    )
    grant_app("supplier_products")
    op.execute(
        """
        CREATE TABLE product_stock_levels (
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            min_level bigint NOT NULL
                CONSTRAINT product_stock_levels_min CHECK (min_level >= 0),
            reorder_level bigint NOT NULL,
            CONSTRAINT product_stock_levels_reorder CHECK (reorder_level >= min_level),
            PRIMARY KEY (store_id, product_id)
        )
        """
    )
    grant_app("product_stock_levels")


def downgrade() -> None:
    """Drops data: all suppliers, what they sell and cost, and the stock levels."""
    op.execute("DROP TABLE product_stock_levels")
    op.execute("DROP TABLE supplier_products")
    op.execute("DROP TABLE suppliers")
