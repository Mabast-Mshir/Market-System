from datetime import date, datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class StockMovement(Base):
    """Append-only ledger row; partitioned by month on occurred_at (migration 0007)."""

    __tablename__ = "stock_movements"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    movement_type: Mapped[str]
    quantity_delta: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str | None]
    reference_type: Mapped[str | None]
    reference_id: Mapped[UUID | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    # Micro-minor per base unit; NULL = unknown (stock/costing.py).
    unit_cost_micro: Mapped[int | None] = mapped_column(BigInteger)


class StockBalance(Base):
    __tablename__ = "stock_balances"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Weighted average cost, micro-minor per base unit; NULL = unknown.
    avg_cost_micro: Mapped[int | None] = mapped_column(BigInteger)


class StockBatch(Base):
    """What is left of one delivery with an expiry date. Read for drawing, and changed, only
    under the lock of the product's balance row (stock/batches.py)."""

    __tablename__ = "stock_batches"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    lot_code: Mapped[str | None]
    expiry_date: Mapped[date]
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # As it was opened: a later correction of the quantity changes only what remains.
    quantity_received: Mapped[int] = mapped_column(BigInteger)
    quantity_remaining: Mapped[int] = mapped_column(BigInteger)


class StockBatchEntry(Base):
    """Append-only: one change of a batch, by a movement or by the correction of a delivery's
    expiry date, which moves no stock. A batch's entries always sum to its
    `quantity_remaining`."""

    __tablename__ = "stock_batch_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("stock_batches.id"))
    # The movement's key; not a foreign key (migration 0028).
    movement_id: Mapped[UUID | None]
    correction_id: Mapped[UUID | None]  # goods_receipt_corrections (migration 0032)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    quantity_delta: Mapped[int] = mapped_column(BigInteger)


class StockAdjustmentKey(Base):
    """Insert-only: which movement an adjustment by hand made, for a request sent again."""

    __tablename__ = "stock_adjustment_keys"

    key: Mapped[UUID] = mapped_column(primary_key=True)
    movement_id: Mapped[UUID]  # not a foreign key (migration 0028)
    body_hash: Mapped[str]


class DailySalesDay(Base):
    """A business day whose sales are summed up in ProductDailySales (stock/daily_sales.py)."""

    __tablename__ = "daily_sales_days"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    business_day: Mapped[date] = mapped_column(primary_key=True)
    summarised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProductDailySales(Base):
    """What a product sold on a business day, in base units; no row if it did not move."""

    __tablename__ = "product_daily_sales"

    store_id: Mapped[UUID] = mapped_column(primary_key=True)
    business_day: Mapped[date] = mapped_column(primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    quantity_sold: Mapped[int] = mapped_column(BigInteger)
    quantity_returned: Mapped[int] = mapped_column(BigInteger)  # also what was thrown away
