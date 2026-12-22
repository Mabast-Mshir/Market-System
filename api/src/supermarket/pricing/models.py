from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class TaxClass(Base):
    __tablename__ = "tax_classes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]


class TaxRate(Base):
    __tablename__ = "tax_rates"
    __table_args__ = (CheckConstraint("rate_bp between 0 and 10000", name="tax_rates_rate_bp"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tax_class_id: Mapped[UUID] = mapped_column(
        ForeignKey("tax_classes.id"),
    )
    rate_bp: Mapped[int]
    effective_from: Mapped[datetime]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]


class Price(Base):
    __tablename__ = "prices"
    __table_args__ = (
        CheckConstraint("amount_minor >= 0", name="prices_amount_nonneg"),
        CheckConstraint(
            "effective_to is null or effective_to > effective_from", name="prices_period"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    effective_from: Mapped[datetime]
    effective_to: Mapped[datetime | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    cancelled_at: Mapped[datetime | None]
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    batch_id: Mapped[UUID | None]  # the price-list import that scheduled it
