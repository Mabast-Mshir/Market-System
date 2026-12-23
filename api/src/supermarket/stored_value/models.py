"""Stored value: gift cards (and, later, store credit notes) with a balance and a ledger."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class GiftCardBatch(Base):
    """A batch of pre-printed cards registered together. The codes are on the accounts."""

    __tablename__ = "gift_card_batches"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[str]
    card_count: Mapped[int]
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]


class StoredValueAccount(Base):
    """A card's balance. `balance_minor` is always the sum of its entries (the ledger check
    says so); it never goes below zero. A registered card is `inactive` (balance 0) until a
    till sells it; `blocked` refuses loads and redemptions."""

    __tablename__ = "stored_value_accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    kind: Mapped[str]  # gift_card or store_credit
    code: Mapped[str]  # upper-cased; never shown in full after registration
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("gift_card_batches.id"))
    status: Mapped[str]  # inactive, active or blocked
    balance_minor: Mapped[int] = mapped_column(BigInteger)
    customer_id: Mapped[UUID | None] = mapped_column(ForeignKey("customers.id"))
    issued_store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    activated_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    created_at: Mapped[datetime]


class StoredValueEntry(Base):
    """One movement of money on a card, insert-only. `amount_minor` is signed: issued, loaded,
    refunded and positive adjustments add; redeemed, expired and negative adjustments take."""

    __tablename__ = "stored_value_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("stored_value_accounts.id"))
    kind: Mapped[str]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    balance_after: Mapped[int] = mapped_column(BigInteger)
    sale_id: Mapped[UUID | None] = mapped_column(ForeignKey("sales.id"))
    return_id: Mapped[UUID | None] = mapped_column(ForeignKey("returns.id"))
    reason: Mapped[str | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    idempotency_key: Mapped[UUID | None]  # adjustments only: a retry returns the stored entry


class BasketCardLoad(Base):
    """Money to put on a card when the basket's sale completes. Not a sale line: no tax, no
    stock, no promotion, no points."""

    __tablename__ = "basket_card_loads"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    basket_id: Mapped[UUID] = mapped_column(ForeignKey("baskets.id"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("stored_value_accounts.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime]
    voided_at: Mapped[datetime | None]
    voided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class SaleCardLoad(Base):
    """A card load the sale carried out. Insert-only, like the sale."""

    __tablename__ = "sale_card_loads"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    sale_id: Mapped[UUID] = mapped_column(ForeignKey("sales.id"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("stored_value_accounts.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime]


def find_account(session: Session, code: str) -> StoredValueAccount | None:
    """The account a typed or scanned code names (codes are stored upper-cased)."""
    clean = code.strip().upper()
    if not clean:
        return None
    return session.scalar(select(StoredValueAccount).where(StoredValueAccount.code == clean))


def live_loads(session: Session, basket_id: UUID) -> list[BasketCardLoad]:
    """The basket's card loads not voided, in the order they were added."""
    return list(
        session.scalars(
            select(BasketCardLoad)
            .where(BasketCardLoad.basket_id == basket_id, BasketCardLoad.voided_at.is_(None))
            .order_by(BasketCardLoad.created_at, BasketCardLoad.id)
            .execution_options(populate_existing=True)
        )
    )
