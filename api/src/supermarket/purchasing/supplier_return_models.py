"""Goods returned to a supplier: posted when it is made, and voided at most once."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from supermarket.catalogue.models import Product
from supermarket.core.db import Base
from supermarket.core.ids import uuid7
from supermarket.stock.models import StockBatch


class SupplierReturnLine(Base):
    """Insert-only."""

    __tablename__ = "supplier_return_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    return_id: Mapped[UUID] = mapped_column(ForeignKey("supplier_returns.id"))
    position: Mapped[int]
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(BigInteger)  # base units
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("stock_batches.id"))  # as named
    reason: Mapped[str]
    unit_cost_micro: Mapped[int | None] = mapped_column(BigInteger)  # the average; NULL = unknown
    movement_id: Mapped[UUID]  # the movement's key, with the return's posted_at

    product: Mapped[Product] = relationship(lazy="selectin")
    batch: Mapped[StockBatch | None] = relationship(lazy="selectin")


class SupplierReturn(Base):
    __tablename__ = "supplier_returns"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    number: Mapped[str]
    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("suppliers.id"))
    status: Mapped[str]  # posted, voided
    credit_note_number: Mapped[str | None]  # the supplier's
    expected_credit_minor: Mapped[int | None] = mapped_column(BigInteger)
    notes: Mapped[str | None]
    posted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None]
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str]
