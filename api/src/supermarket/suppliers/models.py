"""Suppliers, the products they supply, and a store's stock levels. Imported by
`pricing.codes`, so this module imports models and the database base only."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Supplier(Base):
    """Deactivated, never deleted."""

    __tablename__ = "suppliers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    code: Mapped[str]
    name: Mapped[str]
    contact_name: Mapped[str | None]
    phone: Mapped[str | None]
    email: Mapped[str | None]
    address: Mapped[str | None]
    notes: Mapped[str | None]
    lead_time_days: Mapped[int]
    active: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupplierProduct(Base):
    """What one supplier sells of one product. Changed only under the product's supply lock
    (suppliers/service.py)."""

    __tablename__ = "supplier_products"

    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("suppliers.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    supplier_sku: Mapped[str | None]
    pack_size: Mapped[int]  # base units: pieces, or grams for weighed goods
    pack_cost_minor: Mapped[int | None] = mapped_column(BigInteger)  # NULL = unknown
    case_barcode: Mapped[str | None]  # normalised like a product barcode
    is_preferred: Mapped[bool]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProductStockLevel(Base):
    __tablename__ = "product_stock_levels"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    min_level: Mapped[int] = mapped_column(BigInteger)
    reorder_level: Mapped[int] = mapped_column(BigInteger)
