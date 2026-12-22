from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Shift(Base):
    __tablename__ = "shifts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    till_id: Mapped[UUID] = mapped_column(ForeignKey("tills.id"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    business_day: Mapped[date] = mapped_column(Date)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    opening_float_minor: Mapped[int] = mapped_column(BigInteger)
    opening_counts: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    closing_counts: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    counted_minor: Mapped[int | None] = mapped_column(BigInteger)
    expected_minor: Mapped[int | None] = mapped_column(BigInteger)
    variance_minor: Mapped[int | None] = mapped_column(BigInteger)


class DrawerEntry(Base):
    """Every movement of physical cash in a drawer: one signed row, here and nowhere else."""

    __tablename__ = "drawer_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    shift_id: Mapped[UUID] = mapped_column(ForeignKey("shifts.id"))
    kind: Mapped[str]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    reference_type: Mapped[str | None]
    reference_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CashMovement(Base):
    __tablename__ = "cash_movements"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    shift_id: Mapped[UUID] = mapped_column(ForeignKey("shifts.id"))
    idempotency_key: Mapped[UUID] = mapped_column(unique=True)
    kind: Mapped[str]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str]
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
