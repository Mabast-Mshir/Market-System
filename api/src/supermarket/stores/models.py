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


class StoreCounter(Base):
    """The next numbers of a store: manual sales (M-000001), purchase orders (PO-), goods
    receipts (GR-), supplier returns (SR-) and stock counts (SC-). Taken under the row's lock."""

    __tablename__ = "store_counters"

    store_id: Mapped[UUID] = mapped_column(primary_key=True)
    next_manual_number: Mapped[int] = mapped_column(server_default="1")
    next_po_number: Mapped[int] = mapped_column(server_default="1")
    next_gr_number: Mapped[int] = mapped_column(server_default="1")
    next_sr_number: Mapped[int] = mapped_column(server_default="1")
    next_sc_number: Mapped[int] = mapped_column(server_default="1")
