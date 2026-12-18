from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey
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
