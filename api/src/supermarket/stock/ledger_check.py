from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection, text

# One read-only statement, so everything is compared as of one moment. A missing side (no
# balance row, no movements, no entries) counts as 0.
_SQL = text(
    """
    WITH balances AS (
        SELECT store_id, product_id, quantity
        FROM stock_balances
        WHERE CAST(:store_id AS uuid) IS NULL OR store_id = CAST(:store_id AS uuid)
    ), movements AS (
        SELECT store_id, product_id, sum(quantity_delta) AS total
        FROM stock_movements
        WHERE CAST(:store_id AS uuid) IS NULL OR store_id = CAST(:store_id AS uuid)
        GROUP BY store_id, product_id
    ), batches AS (
        SELECT id, store_id, product_id, quantity_remaining
        FROM stock_batches
        WHERE CAST(:store_id AS uuid) IS NULL OR store_id = CAST(:store_id AS uuid)
    ), entries AS (
        SELECT batch_id, sum(quantity_delta) AS total
        FROM stock_batch_entries
        GROUP BY batch_id
    ), held AS (
        SELECT store_id, product_id, sum(quantity_remaining) AS total
        FROM batches
        GROUP BY store_id, product_id
    )
    SELECT 'balance' AS kind, store_id, product_id, CAST(NULL AS uuid) AS batch_id,
           coalesce(b.quantity, 0) AS balance, coalesce(m.total, 0) AS ledger_sum
    FROM balances b
    FULL OUTER JOIN movements m USING (store_id, product_id)
    WHERE coalesce(b.quantity, 0) <> coalesce(m.total, 0)
    UNION ALL
    SELECT 'batch', b.store_id, b.product_id, b.id, b.quantity_remaining, coalesce(e.total, 0)
    FROM batches b
    LEFT JOIN entries e ON e.batch_id = b.id
    WHERE b.quantity_remaining <> coalesce(e.total, 0)
    UNION ALL
    SELECT 'batches_over_stock', h.store_id, h.product_id, NULL, coalesce(b.quantity, 0), h.total
    FROM held h
    LEFT JOIN balances b USING (store_id, product_id)
    WHERE h.total > greatest(coalesce(b.quantity, 0), 0)
    ORDER BY kind, store_id, product_id, batch_id
    """
)

MismatchKind = Literal["balance", "batch", "batches_over_stock"]


@dataclass(frozen=True)
class LedgerMismatch:
    """`kind` says what was compared:
    * balance: a stock balance (`balance`) and the sum of its movements (`ledger_sum`);
    * batch: what is left of a batch (`balance`) and the sum of its entries (`ledger_sum`);
    * batches_over_stock: the stock (`balance`) and the larger quantity that the product's open
      batches hold together (`ledger_sum`).
    """

    store_id: UUID
    product_id: UUID
    balance: int
    ledger_sum: int
    kind: MismatchKind = "balance"
    batch_id: UUID | None = None


def verify_ledger(conn: Connection, store_id: UUID | None = None) -> list[LedgerMismatch]:
    rows = conn.execute(_SQL, {"store_id": store_id})
    return [
        LedgerMismatch(
            r.store_id, r.product_id, int(r.balance), int(r.ledger_sum), r.kind, r.batch_id
        )
        for r in rows
    ]
