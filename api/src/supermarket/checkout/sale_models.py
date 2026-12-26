from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Sale(Base):
    """A completed sale. Insert-only: the app role cannot update or delete it."""

    __tablename__ = "sales"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    till_id: Mapped[UUID | None] = mapped_column(ForeignKey("tills.id"))
    shift_id: Mapped[UUID | None] = mapped_column(ForeignKey("shifts.id"))
    basket_id: Mapped[UUID | None] = mapped_column(ForeignKey("baskets.id"))
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str | None]  # None: from before this was kept
    receipt_code: Mapped[str]
    receipt_number: Mapped[int | None]
    business_day: Mapped[date]
    occurred_at: Mapped[datetime]
    recorded_at: Mapped[datetime]
    cashier_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    total_minor: Mapped[int] = mapped_column(BigInteger)  # goods and gift card loads
    # the gift card loads in total_minor (not goods: no tax, no lines, no points)
    card_loads_minor: Mapped[int] = mapped_column(BigInteger, server_default="0")
    discount_minor: Mapped[int] = mapped_column(BigInteger)
    cash_rounding_minor: Mapped[int] = mapped_column(BigInteger)
    cash_tendered_minor: Mapped[int] = mapped_column(BigInteger)
    change_minor: Mapped[int] = mapped_column(BigInteger)
    is_manual: Mapped[bool] = mapped_column(server_default="false")
    manual_note: Mapped[str | None]
    customer_id: Mapped[UUID | None] = mapped_column(ForeignKey("customers.id"))


class SaleLine(Base):
    __tablename__ = "sale_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    sale_id: Mapped[UUID] = mapped_column(ForeignKey("sales.id"))
    position: Mapped[int]
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    sku: Mapped[str]
    name: Mapped[dict[str, Any]] = mapped_column(JSONB)
    unit_type: Mapped[str]
    quantity: Mapped[int]
    unit_price_minor: Mapped[int] = mapped_column(BigInteger)
    original_price_minor: Mapped[int] = mapped_column(BigInteger)
    price_source: Mapped[str]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    discount_minor: Mapped[int] = mapped_column(BigInteger)
    tax_class_code: Mapped[str]
    tax_rate_bp: Mapped[int]
    tax_minor: Mapped[int] = mapped_column(BigInteger)


class SalePayment(Base):
    __tablename__ = "sale_payments"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    sale_id: Mapped[UUID] = mapped_column(ForeignKey("sales.id"))
    method: Mapped[str]
    is_cash: Mapped[bool]
    amount_minor: Mapped[int] = mapped_column(BigInteger)  # cash: the amount applied
    reference: Mapped[str | None]  # a gift card: its masked code
    stored_value_account_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("stored_value_accounts.id")
    )


class SaleDiscount(Base):
    """One promotion's discount on one sale line, with the promotion's name and kind as they
    were at the time of sale. Insert-only, like the sale."""

    __tablename__ = "sale_discounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    sale_id: Mapped[UUID] = mapped_column(ForeignKey("sales.id"))
    sale_line_id: Mapped[UUID | None] = mapped_column(ForeignKey("sale_lines.id"))
    promotion_id: Mapped[UUID] = mapped_column(ForeignKey("promotions.id"))
    name: Mapped[dict[str, Any]] = mapped_column(JSONB)
    kind: Mapped[str]
    discount_minor: Mapped[int] = mapped_column(BigInteger)
