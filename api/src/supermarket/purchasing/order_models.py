"""Purchase orders. An order's lines change only under the lock of the order's row."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from supermarket.catalogue.models import Product
from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("purchase_orders.id"))
    position: Mapped[int]
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    supplier_sku: Mapped[str | None]
    pack_size: Mapped[int]  # base units: pieces, or grams for weighed goods
    packs: Mapped[int]
    pack_cost_minor: Mapped[int | None] = mapped_column(BigInteger)  # NULL = unknown
    quantity_received: Mapped[int] = mapped_column(BigInteger, default=0)  # base units

    product: Mapped[Product] = relationship(lazy="selectin")

    @property
    def quantity_ordered(self) -> int:
        """In base units."""
        return self.packs * self.pack_size


class PurchaseOrder(Base):
    """Cancelled, never deleted."""

    __tablename__ = "purchase_orders"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    number: Mapped[str]
    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("suppliers.id"))
    status: Mapped[str]  # draft, sent, partly_received, received, cancelled
    expected_date: Mapped[date | None]
    notes: Mapped[str | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_short: Mapped[bool] = mapped_column(default=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str]
    # the lines a copy did not take over (product_id, sku, name), as they were then
    left_out: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)

    lines: Mapped[list[PurchaseOrderLine]] = relationship(
        lazy="selectin",
        order_by=PurchaseOrderLine.position,
        cascade="all, delete-orphan",
    )
