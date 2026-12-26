"""corrections of posted deliveries, and goods returned to a supplier

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

OLD_TYPES = (
    "'received', 'sold', 'customer_return', 'supplier_return', 'damaged', 'expired', "
    "'unknown_loss', 'count_correction', 'transfer_in', 'transfer_out', 'opening_balance'"
)


def upgrade() -> None:
    op.execute("ALTER TABLE stock_movements DROP CONSTRAINT stock_movements_type")
    op.execute(
        "ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_type "
        f"CHECK (movement_type IN ({OLD_TYPES}, 'receipt_correction'))"
    )
    # What a posted line found, for recalculating the average cost when a line is corrected, and
    # its place among the product's movements (its own movement's id, if it has one).
    op.execute(
        """
        ALTER TABLE goods_receipt_lines
            ADD COLUMN balance_before bigint,
            ADD COLUMN average_before_micro bigint,
            ADD COLUMN ledger_position uuid
        """
    )
    # Insert-only: a posted line is never edited, its latest correction says what is true.
    # (movement_id, corrected_at) is the movement's key, without a foreign key (migration 0028).
    op.execute(
        """
        CREATE TABLE goods_receipt_corrections (
            id uuid PRIMARY KEY,
            receipt_id uuid NOT NULL REFERENCES goods_receipts (id),
            line_id uuid NOT NULL REFERENCES goods_receipt_lines (id),
            sequence integer NOT NULL,
            quantity bigint NOT NULL
                CONSTRAINT goods_receipt_corrections_quantity CHECK (quantity >= 0),
            pack_size integer NOT NULL CONSTRAINT goods_receipt_corrections_pack_size
                CHECK (pack_size BETWEEN 1 AND 1000000),
            pack_cost_minor bigint CONSTRAINT goods_receipt_corrections_pack_cost
                CHECK (pack_cost_minor BETWEEN 0 AND 1000000000000),
            lot_code text
                CONSTRAINT goods_receipt_corrections_lot_code CHECK (char_length(lot_code) <= 60),
            expiry_date date,
            previous_batch_id uuid REFERENCES stock_batches (id),
            batch_id uuid REFERENCES stock_batches (id),
            movement_id uuid,
            average_before_micro bigint,
            average_after_micro bigint,
            average_replayed boolean,
            reason text NOT NULL
                CONSTRAINT goods_receipt_corrections_reason CHECK (char_length(reason) <= 500),
            corrected_by uuid REFERENCES users (id),
            corrected_at timestamptz NOT NULL,
            idempotency_key uuid NOT NULL
                CONSTRAINT goods_receipt_corrections_idempotency_key_key UNIQUE,
            request_hash text NOT NULL,
            CONSTRAINT goods_receipt_corrections_lot_dated
                CHECK (lot_code IS NULL OR expiry_date IS NOT NULL),
            CONSTRAINT goods_receipt_corrections_sequence_key UNIQUE (line_id, sequence)
        )
        """
    )
    op.execute(
        "CREATE INDEX goods_receipt_corrections_receipt_idx "
        "ON goods_receipt_corrections (receipt_id)"
    )
    op.execute(
        "CREATE INDEX goods_receipt_corrections_replaced_idx "
        "ON goods_receipt_corrections (previous_batch_id) "
        "WHERE previous_batch_id IS DISTINCT FROM batch_id"
    )
    grant_app("goods_receipt_corrections", "SELECT, INSERT")
    # A correction of the date alone moves a batch without a movement. Its row is written after
    # the entries, because it records what the correction did: the check waits for the commit.
    op.execute("ALTER TABLE stock_batch_entries ALTER COLUMN movement_id DROP NOT NULL")
    op.execute(
        """
        ALTER TABLE stock_batch_entries
            ADD COLUMN correction_id uuid REFERENCES goods_receipt_corrections (id)
                DEFERRABLE INITIALLY DEFERRED,
            ADD CONSTRAINT stock_batch_entries_cause
                CHECK (num_nonnulls(movement_id, correction_id) = 1)
        """
    )
    # Which batches a movement drew from: a voided supplier return puts it back.
    op.execute("CREATE INDEX stock_batch_entries_movement_idx ON stock_batch_entries (movement_id)")
    op.execute(
        """
        CREATE TABLE supplier_returns (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            number text NOT NULL,
            supplier_id uuid NOT NULL REFERENCES suppliers (id),
            status text NOT NULL
                CONSTRAINT supplier_returns_status CHECK (status IN ('posted', 'voided')),
            credit_note_number text CONSTRAINT supplier_returns_credit_note
                CHECK (char_length(credit_note_number) <= 60),
            expected_credit_minor bigint CONSTRAINT supplier_returns_expected_credit
                CHECK (expected_credit_minor BETWEEN 0 AND 9007199254740991),
            notes text CONSTRAINT supplier_returns_notes CHECK (char_length(notes) <= 1000),
            posted_by uuid REFERENCES users (id),
            posted_at timestamptz NOT NULL,
            voided_by uuid REFERENCES users (id),
            voided_at timestamptz,
            void_reason text
                CONSTRAINT supplier_returns_void_reason CHECK (char_length(void_reason) <= 500),
            idempotency_key uuid NOT NULL
                CONSTRAINT supplier_returns_idempotency_key_key UNIQUE,
            request_hash text NOT NULL,
            CONSTRAINT supplier_returns_number_key UNIQUE (store_id, number),
            CONSTRAINT supplier_returns_voided CHECK (
                (status = 'voided') = (voided_at IS NOT NULL)
                AND (status = 'voided') = (void_reason IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX supplier_returns_list_idx "
        "ON supplier_returns (store_id, posted_at DESC, id DESC)"
    )
    op.execute("CREATE INDEX supplier_returns_supplier_idx ON supplier_returns (supplier_id)")
    grant_app(
        "supplier_returns", "SELECT, INSERT, UPDATE (status, voided_by, voided_at, void_reason)"
    )
    # (movement_id, the return's posted_at) is the movement's key.
    op.execute(
        """
        CREATE TABLE supplier_return_lines (
            id uuid PRIMARY KEY,
            return_id uuid NOT NULL REFERENCES supplier_returns (id),
            position integer NOT NULL,
            product_id uuid NOT NULL REFERENCES products (id),
            quantity bigint NOT NULL
                CONSTRAINT supplier_return_lines_quantity CHECK (quantity > 0),
            batch_id uuid REFERENCES stock_batches (id),
            reason text NOT NULL
                CONSTRAINT supplier_return_lines_reason CHECK (char_length(reason) <= 500),
            unit_cost_micro bigint
                CONSTRAINT supplier_return_lines_unit_cost CHECK (unit_cost_micro >= 0),
            movement_id uuid NOT NULL,
            CONSTRAINT supplier_return_lines_position_key UNIQUE (return_id, position)
        )
        """
    )
    op.execute(
        "CREATE INDEX supplier_return_lines_product_idx ON supplier_return_lines (product_id)"
    )
    grant_app("supplier_return_lines", "SELECT, INSERT")


def downgrade() -> None:
    """Drops data: all supplier returns and corrections of deliveries. What they moved stays."""
    op.execute("DROP TABLE supplier_return_lines")
    op.execute("DROP TABLE supplier_returns")
    op.execute("DROP INDEX stock_batch_entries_movement_idx")
    # The entries stay: without them a batch no longer adds up.
    op.execute("ALTER TABLE stock_batch_entries DROP CONSTRAINT stock_batch_entries_cause")
    op.execute(
        "UPDATE stock_batch_entries SET movement_id = correction_id WHERE movement_id IS NULL"
    )
    op.execute("ALTER TABLE stock_batch_entries DROP COLUMN correction_id")
    op.execute("ALTER TABLE stock_batch_entries ALTER COLUMN movement_id SET NOT NULL")
    op.execute("DROP TABLE goods_receipt_corrections")
    op.execute(
        "ALTER TABLE goods_receipt_lines DROP COLUMN balance_before, "
        "DROP COLUMN average_before_micro, DROP COLUMN ledger_position"
    )
    # So do the movements: NOT VALID accepts the corrections already in the ledger.
    op.execute("ALTER TABLE stock_movements DROP CONSTRAINT stock_movements_type")
    op.execute(
        "ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_type "
        f"CHECK (movement_type IN ({OLD_TYPES})) NOT VALID"
    )
