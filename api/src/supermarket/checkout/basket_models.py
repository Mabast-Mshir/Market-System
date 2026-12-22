from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, exists, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7
from supermarket.stored_value.models import BasketCardLoad


class Basket(Base):
    __tablename__ = "baskets"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    till_id: Mapped[UUID | None] = mapped_column(ForeignKey("tills.id"))
    shift_id: Mapped[UUID | None] = mapped_column(ForeignKey("shifts.id"))
    status: Mapped[str]  # open, suspended, completed, voided or abandoned (dropped empty)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    suspended_at: Mapped[datetime | None]
    suspended_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]
    sale_id: Mapped[UUID | None]
    customer_id: Mapped[UUID | None] = mapped_column(ForeignKey("customers.id"))


class BasketLine(Base):
    __tablename__ = "basket_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    basket_id: Mapped[UUID] = mapped_column(ForeignKey("baskets.id"))
    position: Mapped[int]
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    sku: Mapped[str]
    name: Mapped[dict[str, Any]] = mapped_column(JSONB)
    unit_type: Mapped[str]
    tax_class_id: Mapped[UUID] = mapped_column(ForeignKey("tax_classes.id"))
    tax_class_code: Mapped[str]
    tax_rate_bp: Mapped[int]
    barcode: Mapped[str | None]
    quantity: Mapped[int]
    unit_price_minor: Mapped[int] = mapped_column(BigInteger)
    original_price_minor: Mapped[int] = mapped_column(BigInteger)
    price_source: Mapped[str]  # price, label, override or markdown
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    voided_at: Mapped[datetime | None]
    voided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_till_id: Mapped[UUID | None] = mapped_column(ForeignKey("tills.id"))
    voided_shift_id: Mapped[UUID | None] = mapped_column(ForeignKey("shifts.id"))
    voided_with_basket: Mapped[bool] = mapped_column(server_default="false")
    void_approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    override_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    override_approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    override_reason: Mapped[str | None]
    markdown_label_id: Mapped[UUID | None] = mapped_column(ForeignKey("markdown_labels.id"))
    created_at: Mapped[datetime]


def till_has_open_basket(session: Session, till_id: UUID) -> bool:
    """True when the till has an open basket with at least one live (non-voided) line or
    gift card load."""
    open_basket = (Basket.till_id == till_id, Basket.status == "open")
    lines = exists().where(
        *open_basket, BasketLine.basket_id == Basket.id, BasketLine.voided_at.is_(None)
    )
    loads = exists().where(
        *open_basket, BasketCardLoad.basket_id == Basket.id, BasketCardLoad.voided_at.is_(None)
    )
    return bool(session.scalar(select(or_(lines, loads))))
