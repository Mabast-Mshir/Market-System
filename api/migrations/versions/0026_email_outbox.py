"""the e-mail outbox, and the setting that e-mails receipts

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-22
"""

from alembic import op
from migrations.helpers import grant_app

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE checkout_settings "
        "ADD COLUMN receipt_email_enabled boolean NOT NULL DEFAULT false"
    )
    op.execute(
        """
        CREATE TABLE email_outbox (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            customer_id uuid REFERENCES customers (id),
            to_address text NOT NULL,
            subject text NOT NULL,
            body_text text NOT NULL,
            body_html text NOT NULL,
            sale_id uuid REFERENCES sales (id),
            status text NOT NULL
                CONSTRAINT email_outbox_status CHECK (status IN ('pending', 'sent', 'failed')),
            attempts integer NOT NULL,
            next_attempt_at timestamptz NOT NULL,
            last_error text,
            created_at timestamptz NOT NULL,
            sent_at timestamptz
        )
        """
    )
    op.execute(
        "CREATE INDEX email_outbox_due_idx ON email_outbox (next_attempt_at, id) "
        "WHERE status = 'pending'"
    )
    op.execute("CREATE INDEX email_outbox_customer_idx ON email_outbox (customer_id)")
    grant_app(
        "email_outbox",
        "SELECT, INSERT, DELETE, UPDATE (status, attempts, next_attempt_at, last_error, "
        "sent_at, to_address, body_text, body_html, subject)",
    )


def downgrade() -> None:
    op.execute("DROP TABLE email_outbox")
    op.execute("ALTER TABLE checkout_settings DROP COLUMN receipt_email_enabled")
