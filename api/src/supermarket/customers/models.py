from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Customer(Base):
    """A member. It holds only a name, phone, e-mail, member card code and consent flags
    (§7.11). Deleting anonymises the row (every personal field NULL, `deleted_at` set); sales
    keep their `customer_id`. Customers are not per-store: `created_store_id` only records
    where the customer enrolled."""

    __tablename__ = "customers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[str | None]
    phone: Mapped[str | None]  # as entered
    phone_digits: Mapped[str | None]  # digits only, what lookups match
    email: Mapped[str | None]  # lower-cased
    card_code: Mapped[str | None]  # upper-cased
    marketing_consent: Mapped[bool]
    email_receipts: Mapped[bool]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    deleted_at: Mapped[datetime | None]
    created_store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
