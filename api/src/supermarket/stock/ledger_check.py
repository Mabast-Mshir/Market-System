from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Connection, text

# One read-only statement. A missing side (no balance row, or no movements) counts as 0.
_SQL = text(
    """
    SELECT coalesce(b.store_id, m.store_id) AS store_id,
           coalesce(b.product_id, m.product_id) AS product_id,
           coalesce(b.quantity, 0) AS balance,
           coalesce(m.total, 0) AS ledger_sum
    FROM stock_balances b
    FULL OUTER JOIN (
        SELECT store_id, product_id, sum(quantity_delta) AS total
        FROM stock_movements
        WHERE CAST(:store_id AS uuid) IS NULL OR store_id = CAST(:store_id AS uuid)
        GROUP BY store_id, product_id
    ) m ON m.store_id = b.store_id AND m.product_id = b.product_id
    WHERE (CAST(:store_id AS uuid) IS NULL
           OR coalesce(b.store_id, m.store_id) = CAST(:store_id AS uuid))
      AND coalesce(b.quantity, 0) <> coalesce(m.total, 0)
    ORDER BY 1, 2
    """
)


@dataclass(frozen=True)
class LedgerMismatch:
    store_id: UUID
    product_id: UUID
    balance: int
    ledger_sum: int


def verify_ledger(conn: Connection, store_id: UUID | None = None) -> list[LedgerMismatch]:
    rows = conn.execute(_SQL, {"store_id": store_id})
    return [
        LedgerMismatch(r.store_id, r.product_id, int(r.balance), int(r.ledger_sum)) for r in rows
    ]
