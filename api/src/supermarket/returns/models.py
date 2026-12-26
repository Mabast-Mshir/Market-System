from datetime import date, datetime
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Return(Base):
    """A refund. Insert-only: the app role cannot update or delete it."""

    __tablename__ = "returns"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    till_id: Mapped[UUID] = mapped_column(ForeignKey("tills.id"))
    shift_id: Mapped[UUID] = mapped_column(ForeignKey("shifts.id"))
    sale_id: Mapped[UUID | None] = mapped_column(ForeignKey("sales.id"))
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str | None]  # None: from before this was kept
    receipt_code: Mapped[str]
    receipt_number: Mapped[int]
    business_day: Mapped[date]
    occurred_at: Mapped[datetime]
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    refund_minor: Mapped[int] = mapped_column(BigInteger)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str]
    is_cash: Mapped[bool]
    reference: Mapped[str | None]
    cash_rounding_minor: Mapped[int] = mapped_column(BigInteger, server_default="0")
    reason: Mapped[str | None]
    # a refund to store credit: the credit note it issued
    stored_value_account_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("stored_value_accounts.id")
    )


class ReturnLine(Base):
    __tablename__ = "return_lines"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    return_id: Mapped[UUID] = mapped_column(ForeignKey("returns.id"))
    sale_line_id: Mapped[UUID | None] = mapped_column(ForeignKey("sale_lines.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int]
    unit_price_minor: Mapped[int] = mapped_column(BigInteger)
    refund_minor: Mapped[int] = mapped_column(BigInteger)
    tax_rate_bp: Mapped[int]
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    disposition: Mapped[str]
