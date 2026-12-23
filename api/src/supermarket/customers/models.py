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


class LoyaltyAccount(Base):
    """A member's points balance, created at the first points entry. `balance` is always the
    sum of the member's ledger entries (`verify_ledger` checks it); it may go negative when
    a return reverses points already spent."""

    __tablename__ = "loyalty_accounts"

    customer_id: Mapped[UUID] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    balance: Mapped[int]
    last_activity_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class LoyaltyEntry(Base):
    """One movement of points, insert-only like stock movements. `points` is signed: earned,
    refunded and positive adjustments add; redeemed, reversed and expired take away."""

    __tablename__ = "loyalty_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("loyalty_accounts.customer_id"))
    kind: Mapped[str]
    points: Mapped[int]
    balance_after: Mapped[int]
    sale_id: Mapped[UUID | None] = mapped_column(ForeignKey("sales.id"))
    return_id: Mapped[UUID | None] = mapped_column(ForeignKey("returns.id"))
    reason: Mapped[str | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    idempotency_key: Mapped[UUID | None]  # adjustments only: a retry returns the stored entry
