from datetime import datetime, time
from uuid import UUID

from sqlalchemy import CheckConstraint, SmallInteger, String, Time, func, text
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (CheckConstraint("currency_exponent between 0 and 3", name="stores_exponent"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    code: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str]
    timezone: Mapped[str]
    business_day_cutoff: Mapped[time] = mapped_column(Time, server_default=text("'04:00'"))
    currency_code: Mapped[str] = mapped_column(String(3))
    currency_exponent: Mapped[int] = mapped_column(SmallInteger)
    prices_include_tax: Mapped[bool]
    default_locale: Mapped[str] = mapped_column(server_default="en")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
