"""stock counts: what was found on the shelf and in the stockroom while the shop trades

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-24
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The ids of counts and entries are chosen by the phone.
    op.execute(
        """
        CREATE TABLE stock_counts (
            id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            number text NOT NULL,
            scope text NOT NULL CONSTRAINT stock_counts_scope
                CHECK (scope IN ('all', 'category', 'negative', 'scanned')),
            category_id uuid REFERENCES categories (id),
            status text NOT NULL CONSTRAINT stock_counts_status
                CHECK (status IN ('open', 'review', 'posting', 'posted', 'cancelled')),
            version integer NOT NULL DEFAULT 1,
            created_by uuid REFERENCES users (id),
            created_at timestamptz NOT NULL,
            start_position uuid NOT NULL,
            posted_by uuid REFERENCES users (id),
            posted_at timestamptz,
            ledger_position uuid,
            CONSTRAINT stock_counts_number_key UNIQUE (store_id, number),
            CONSTRAINT stock_counts_category
                CHECK ((scope = 'category') = (category_id IS NOT NULL)),
            CONSTRAINT stock_counts_posted CHECK (
                (status = 'posted') = (posted_at IS NOT NULL)
                AND (status = 'posted') = (ledger_position IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX stock_counts_list_idx ON stock_counts (store_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE INDEX stock_counts_posting_idx ON stock_counts (created_at) "
        "WHERE status = 'posting'"
    )
    grant_app("stock_counts", "SELECT, INSERT, UPDATE")  # cancelled, never deleted
    # The products of a count of a category or of negative stock, as they were when it was created.
    op.execute(
        """
        CREATE TABLE stock_count_products (
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            product_id uuid NOT NULL REFERENCES products (id),
            PRIMARY KEY (count_id, product_id)
        )
        """
    )
    grant_app("stock_count_products", "SELECT, INSERT")
    # Which unposted count has entries of a product: at most one.
    op.execute(
        """
        CREATE TABLE stock_count_claims (
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            PRIMARY KEY (store_id, product_id)
        )
        """
    )
    op.execute("CREATE INDEX stock_count_claims_count_idx ON stock_count_claims (count_id)")
    op.execute("CREATE INDEX stock_count_claims_product_idx ON stock_count_claims (product_id)")
    grant_app("stock_count_claims", "SELECT, INSERT, DELETE")
    op.execute(
        """
        CREATE TABLE stock_count_entries (
            id uuid PRIMARY KEY,
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            product_id uuid NOT NULL REFERENCES products (id),
            area text NOT NULL CONSTRAINT stock_count_entries_area
                CHECK (area IN ('shelf', 'stockroom')),
            quantity bigint NOT NULL CONSTRAINT stock_count_entries_quantity
                CHECK (quantity >= 0),
            not_found boolean NOT NULL DEFAULT false,
            balance_at_entry bigint NOT NULL,
            received_at_entry bigint NOT NULL,
            corrected_at_entry bigint NOT NULL,
            ledger_position uuid NOT NULL,
            counted_by uuid REFERENCES users (id),
            counted_at timestamptz NOT NULL,
            replaced_by uuid REFERENCES users (id),
            replaced_at timestamptz,
            CONSTRAINT stock_count_entries_not_found CHECK (NOT not_found OR quantity = 0)
        )
        """
    )
    # The only index by count, on purpose: while a count's rows are not analysed yet, another one
    # would look just as good for finding a product, and read the whole count each time.
    op.execute(
        "CREATE INDEX stock_count_entries_live_idx ON stock_count_entries "
        "(count_id, product_id, ledger_position) WHERE replaced_at IS NULL"
    )
    # By product: the counts it was in, for a correction of an earlier document.
    op.execute(
        "CREATE INDEX stock_count_entries_product_idx ON stock_count_entries (product_id) "
        "WHERE replaced_at IS NULL"
    )
    grant_app("stock_count_entries", "SELECT, INSERT, UPDATE (replaced_by, replaced_at)")
    # Ids that a recount replaced before their entry arrived, so that it never counts.
    op.execute(
        """
        CREATE TABLE stock_count_dropped_entries (
            entry_id uuid PRIMARY KEY,
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            product_id uuid NOT NULL REFERENCES products (id),
            dropped_by uuid REFERENCES users (id),
            dropped_at timestamptz NOT NULL
        )
        """
    )
    grant_app("stock_count_dropped_entries", "SELECT, INSERT")
    # Movements that mend the records and move no goods: few, and looked up by a count's review.
    # The condition is that of stock/counts.py.
    op.execute(
        "CREATE INDEX stock_movements_mends_idx ON stock_movements (store_id, occurred_at) "
        "WHERE movement_type = 'receipt_correction' "
        "OR movement_type IN ('count_correction', 'opening_balance') "
        "AND reference_type IS DISTINCT FROM 'stock_count'"
    )
    # The differing products of a count, from the moment posting starts. movement_id has no
    # foreign key: movements move between partitions (migration 0028).
    op.execute(
        """
        CREATE TABLE stock_count_results (
            count_id uuid NOT NULL REFERENCES stock_counts (id),
            product_id uuid NOT NULL REFERENCES products (id),
            counted bigint NOT NULL,
            expected bigint NOT NULL,
            records_changed bigint NOT NULL,
            correction bigint,
            done_at timestamptz,
            movement_id uuid,
            ledger_position uuid,
            unit_cost_micro bigint,
            set_average boolean NOT NULL DEFAULT false,
            error text,
            PRIMARY KEY (count_id, product_id),
            CONSTRAINT stock_count_results_done CHECK (
                num_nonnulls(correction, error) = CASE WHEN done_at IS NULL THEN 0 ELSE 1 END
            ),
            CONSTRAINT stock_count_results_correction
                CHECK (correction = counted - expected - records_changed),
            CONSTRAINT stock_count_results_moved
                CHECK ((movement_id IS NOT NULL) = (coalesce(correction, 0) <> 0)),
            CONSTRAINT stock_count_results_placed
                CHECK ((ledger_position IS NOT NULL) = (correction IS NOT NULL)),
            CONSTRAINT stock_count_results_average CHECK (
                NOT set_average OR (movement_id IS NOT NULL AND unit_cost_micro IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX stock_count_results_waiting_idx ON stock_count_results "
        "(count_id, product_id) WHERE done_at IS NULL"
    )
    op.execute(
        "CREATE INDEX stock_count_results_average_idx ON stock_count_results "
        "(product_id, movement_id) WHERE set_average"
    )
    grant_app(
        "stock_count_results",
        "SELECT, INSERT, UPDATE (records_changed, correction, done_at, movement_id, "
        "ledger_position, unit_cost_micro, set_average, error)",
    )

    # What a posted count's correction gave way when a document was corrected later. count_id is
    # no foreign key: its lock would wait for a count that is being posted (count_models.py).
    op.execute(
        """
        CREATE TABLE stock_count_offsets (
            movement_id uuid PRIMARY KEY,
            store_id uuid NOT NULL REFERENCES stores (id),
            product_id uuid NOT NULL REFERENCES products (id),
            count_id uuid NOT NULL,
            quantity bigint NOT NULL,
            document_id uuid NOT NULL,
            first_count_id uuid NOT NULL,
            history_place uuid
        )
        """
    )
    op.execute(
        "CREATE INDEX stock_count_offsets_product_idx ON stock_count_offsets (product_id, store_id)"
    )
    op.execute("CREATE INDEX stock_count_offsets_document_idx ON stock_count_offsets (document_id)")
    grant_app("stock_count_offsets", "SELECT, INSERT")


def downgrade() -> None:
    """Drops data: all stock counts. What they corrected in the stock stays."""
    op.execute("DROP INDEX stock_movements_mends_idx")
    for table in (
        "stock_count_offsets",
        "stock_count_results",
        "stock_count_dropped_entries",
        "stock_count_entries",
        "stock_count_claims",
        "stock_count_products",
        "stock_counts",
    ):
        op.execute(f"DROP TABLE {table}")
