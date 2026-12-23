"""customers, and the member attached to a basket and a sale

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import insert

from migrations.helpers import grant_app

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

# Frozen snapshot of the new role grants: do not import it from the app.
NEW_PERMISSIONS = {
    "cashier": ["customers.enrol"],
    "supervisor": ["customers.enrol", "customers.view"],
    "manager": ["customers.enrol", "customers.view", "customers.manage"],
    "admin": ["customers.enrol", "customers.view", "customers.manage"],
}


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE customers (
            id uuid PRIMARY KEY,
            name text CONSTRAINT customers_name CHECK (char_length(name) BETWEEN 1 AND 80),
            phone text CONSTRAINT customers_phone
                CHECK (char_length(phone) <= 20 AND phone ~ '^[0-9 +()-]+$'),
            phone_digits text CONSTRAINT customers_phone_digits
                CHECK (phone_digits ~ '^[0-9]{7,15}$'),
            email text CONSTRAINT customers_email
                CHECK (char_length(email) <= 254 AND email = lower(email)),
            card_code text CONSTRAINT customers_card_code_key UNIQUE
                CONSTRAINT customers_card_code CHECK (card_code ~ '^[0-9A-Z]{6,20}$'),
            marketing_consent boolean NOT NULL,
            email_receipts boolean NOT NULL,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            deleted_at timestamptz,
            created_store_id uuid NOT NULL REFERENCES stores (id),
            CONSTRAINT customers_phone_pair CHECK ((phone IS NULL) = (phone_digits IS NULL)),
            CONSTRAINT customers_contact CHECK (
                deleted_at IS NOT NULL
                OR phone IS NOT NULL OR email IS NOT NULL OR card_code IS NOT NULL
            ),
            CONSTRAINT customers_anonymised CHECK (
                deleted_at IS NULL OR (
                    name IS NULL AND phone IS NULL AND email IS NULL AND card_code IS NULL
                    AND NOT marketing_consent AND NOT email_receipts
                )
            )
        )
        """
    )
    op.execute("CREATE INDEX customers_phone_digits_idx ON customers (phone_digits)")
    op.execute("CREATE INDEX customers_email_idx ON customers (email)")
    op.execute("CREATE INDEX customers_name_idx ON customers (lower(name) text_pattern_ops)")
    op.execute("CREATE INDEX customers_created_idx ON customers (created_at, id)")
    grant_app(
        "customers",
        "SELECT, INSERT, UPDATE (name, phone, phone_digits, email, card_code, "
        "marketing_consent, email_receipts, updated_at, deleted_at)",
    )
    op.execute("ALTER TABLE baskets ADD COLUMN customer_id uuid REFERENCES customers (id)")
    op.execute("ALTER TABLE sales ADD COLUMN customer_id uuid REFERENCES customers (id)")
    op.execute(
        "CREATE INDEX sales_customer_idx ON sales (customer_id, occurred_at, id) "
        "WHERE customer_id IS NOT NULL"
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
    names = sorted({p for ps in NEW_PERMISSIONS.values() for p in ps})
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM role_permissions WHERE permission = ANY(:names)"), {"names": names}
    )
    op.execute("ALTER TABLE sales DROP COLUMN customer_id")
    op.execute("ALTER TABLE baskets DROP COLUMN customer_id")
    op.execute("DROP TABLE customers")
