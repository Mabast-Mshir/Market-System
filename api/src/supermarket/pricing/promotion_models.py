from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Promotion(Base):
    __tablename__ = "promotions"
    __table_args__ = (CheckConstraint("ends_at > starts_at", name="promotions_period"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[dict[str, str]] = mapped_column(JSONB)
    kind: Mapped[str]
    priority: Mapped[int]
    stackable: Mapped[bool]
    members_only: Mapped[bool]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    x: Mapped[int | None]
    y: Mapped[int | None]
    percent_bp: Mapped[int | None]
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_minor: Mapped[int | None] = mapped_column(BigInteger)
    min_spend_minor: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    cancelled_at: Mapped[datetime | None]
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    ended_early_at: Mapped[datetime | None]


class PromotionTarget(Base):
    __tablename__ = "promotion_targets"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    promotion_id: Mapped[UUID] = mapped_column(ForeignKey("promotions.id"))
    product_id: Mapped[UUID | None] = mapped_column(ForeignKey("products.id"))
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))


class PromotionStore(Base):
    __tablename__ = "promotion_stores"

    promotion_id: Mapped[UUID] = mapped_column(ForeignKey("promotions.id"), primary_key=True)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
