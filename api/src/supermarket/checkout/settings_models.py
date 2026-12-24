from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CHAR, BigInteger, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base

DEFAULT_TENDERS: list[dict[str, Any]] = [
    {"code": "cash", "kind": "cash", "label": {"en": "Cash", "ar": "نقدًا"}},
    {
        "code": "card",
        "kind": "recorded",
        "label": {"en": "Card", "ar": "بطاقة"},
        "requires_reference": True,
    },
]


class CheckoutSettings(Base):
    __tablename__ = "checkout_settings"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    tax_rounding: Mapped[str] = mapped_column(server_default="half_up")
    cash_rounding_minor: Mapped[int] = mapped_column(server_default="1")
    denominations: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    tenders: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=lambda: [dict(t) for t in DEFAULT_TENDERS]
    )
    refund_limit_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_override_max_bp: Mapped[int] = mapped_column(server_default="5000")
    blind_close: Mapped[bool] = mapped_column(server_default="true")
    till_idle_lock_minutes: Mapped[int] = mapped_column(server_default="5")
    receipt_header: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    scale_layouts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    markdown_prefix: Mapped[str] = mapped_column(CHAR(2), server_default="29")
    markdown_max_bp: Mapped[int] = mapped_column(server_default="9000")
    markdown_label_size: Mapped[str] = mapped_column(server_default="58x40")
    shelf_label_sheet: Mapped[str] = mapped_column(server_default="a4_3x8")
    loyalty_enabled: Mapped[bool] = mapped_column(server_default="false")
    earn_points: Mapped[int] = mapped_column(server_default="1")
    earn_per_minor: Mapped[int] = mapped_column(BigInteger, server_default="100")
    redeem_points: Mapped[int] = mapped_column(server_default="100")
    redeem_value_minor: Mapped[int] = mapped_column(BigInteger, server_default="100")
    min_redeem_points: Mapped[int] = mapped_column(server_default="0")
    points_expiry_months: Mapped[int] = mapped_column(server_default="0")
    gift_card_min_load_minor: Mapped[int] = mapped_column(BigInteger, server_default="100")
    gift_card_max_balance_minor: Mapped[int] = mapped_column(BigInteger, server_default="100000")
    gift_card_reload: Mapped[bool] = mapped_column(server_default="true")
    gift_card_expiry_months: Mapped[int] = mapped_column(server_default="0")
    store_credit_refunds: Mapped[str] = mapped_column(server_default="no_receipt")
    store_credit_expiry_months: Mapped[int] = mapped_column(server_default="0")
    receipt_email_enabled: Mapped[bool] = mapped_column(server_default="false")
    reorder_sales_days: Mapped[int] = mapped_column(server_default="28")
    reorder_cover_days: Mapped[int] = mapped_column(server_default="7")
    expiry_alert_days: Mapped[int] = mapped_column(server_default="3")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
