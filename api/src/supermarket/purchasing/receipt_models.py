"""Goods receipts. A receipt's lines change only under the lock of the receipt's row."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from supermarket.catalogue.models import Product
from supermarket.core.db import Base


class GoodsReceiptLine(Base):
    """Quantities are in base units: pieces, or grams for weighed goods."""

    __tablename__ = "goods_receipt_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True)  # chosen by the client
    receipt_id: Mapped[UUID] = mapped_column(ForeignKey("goods_receipts.id"))
    version: Mapped[int] = mapped_column(default=1)  # +1 on each change by a client
    position: Mapped[int]
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    order_line_id: Mapped[UUID | None] = mapped_column(ForeignKey("purchase_order_lines.id"))
    quantity: Mapped[int] = mapped_column(BigInteger)  # goes into stock
    damaged_quantity: Mapped[int] = mapped_column(BigInteger)  # never does
    pack_size: Mapped[int]  # what the cost is for
    pack_cost_minor: Mapped[int | None] = mapped_column(BigInteger)  # NULL = unknown
    # order, supplier, or typed on this receipt (which may be "unknown"); NULL: none was found
    cost_source: Mapped[str | None]
    lot_code: Mapped[str | None]
    expiry_date: Mapped[date | None]
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("stock_batches.id"))
    # The movement's key, with the receipt's posted_at (every movement of a receipt is recorded
    # at that moment); not a foreign key (migration 0031).
    movement_id: Mapped[UUID | None]
    # Written at posting, under the lock of the product's balance: the stock and its average cost
    # that the line found, and its place among the product's movements (ids are given under that
    # lock, so they are in the order the stock moved). A correction of an earlier line renews the
    # first two (cost_history.py).
    balance_before: Mapped[int | None] = mapped_column(BigInteger)
    average_before_micro: Mapped[int | None] = mapped_column(BigInteger)
    ledger_position: Mapped[UUID | None]

    product: Mapped[Product] = relationship()


class GoodsReceiptDeletedLine(Base):
    """Insert-only: the id of a removed line, which no late request may bring back."""

    __tablename__ = "goods_receipt_deleted_lines"

    line_id: Mapped[UUID] = mapped_column(primary_key=True)
    receipt_id: Mapped[UUID] = mapped_column(ForeignKey("goods_receipts.id"))
    deleted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GoodsReceipt(Base):
    """Cancelled, never deleted."""

    __tablename__ = "goods_receipts"

    id: Mapped[UUID] = mapped_column(primary_key=True)  # chosen by the client
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    number: Mapped[str | None]  # given at posting
    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("suppliers.id"))
    order_id: Mapped[UUID | None] = mapped_column(ForeignKey("purchase_orders.id"))
    version: Mapped[int] = mapped_column(default=1)  # of the supplier's document, not the lines
    supplier_document: Mapped[str | None]
    status: Mapped[str]  # draft, posted, cancelled
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    posted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What posting answered, so that a replay says the same whatever came later. Corrections of
    # this delivery are worked in when it is read (corrections.differences_now).
    differences: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))


class GoodsReceiptCorrection(Base):
    """Insert-only: what a line of a posted delivery really was. The latest one counts; the line
    itself keeps what was posted."""

    __tablename__ = "goods_receipt_corrections"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    receipt_id: Mapped[UUID] = mapped_column(ForeignKey("goods_receipts.id"))
    line_id: Mapped[UUID] = mapped_column(ForeignKey("goods_receipt_lines.id"))
    sequence: Mapped[int]  # 1, 2, ... per line
    quantity: Mapped[int] = mapped_column(BigInteger)
    pack_size: Mapped[int]
    pack_cost_minor: Mapped[int | None] = mapped_column(BigInteger)  # NULL = unknown
    lot_code: Mapped[str | None]
    expiry_date: Mapped[date | None]
    previous_batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("stock_batches.id"))
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("stock_batches.id"))
    # The movement's key, with corrected_at; NULL when the quantity stayed the same.
    movement_id: Mapped[UUID | None]
    average_before_micro: Mapped[int | None] = mapped_column(BigInteger)
    average_after_micro: Mapped[int | None] = mapped_column(BigInteger)
    # Whether the average was recalculated. False: the history did not add up to the stock, so
    # the average was left alone. NULL: neither quantity nor cost changed.
    average_replayed: Mapped[bool | None]
    reason: Mapped[str]
    corrected_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    corrected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str]
