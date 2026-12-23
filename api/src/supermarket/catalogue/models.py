from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from supermarket.core.db import Base
from supermarket.core.ids import uuid7
from supermarket.pricing.models import TaxClass


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[dict[str, str]] = mapped_column(JSONB)
    # Whether its products track expiry; NULL = as the parent category says.
    track_expiry: Mapped[bool | None]
    created_at: Mapped[datetime]


class Barcode(Base):
    __tablename__ = "barcodes"

    code: Mapped[str] = mapped_column(primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    created_at: Mapped[datetime]


class Product(Base):
    __tablename__ = "products"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    sku: Mapped[str]
    name: Mapped[dict[str, str]] = mapped_column(JSONB)
    brand: Mapped[str | None]
    plu: Mapped[str | None]
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    unit_type: Mapped[str]
    tax_class_id: Mapped[UUID] = mapped_column(ForeignKey("tax_classes.id"))
    status: Mapped[str]
    track_expiry: Mapped[bool | None]  # NULL = as the category says (stock/batches.py)
    search_text: Mapped[str]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    tax_class: Mapped[TaxClass] = relationship(lazy="joined")
    barcodes: Mapped[list[Barcode]] = relationship(
        lazy="selectin", order_by=Barcode.code, viewonly=True
    )
