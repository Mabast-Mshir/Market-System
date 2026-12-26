from datetime import date, datetime
from uuid import UUID

from sqlalchemy import CHAR, BigInteger, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Markdown(Base):
    """A reduced-to-clear price for some items of one product, printed as `label_count`
    stickers. `shelf_price_minor` is the product's price (per piece or per kg) when the
    markdown was made; `original_minor` is that price for the marked quantity."""

    __tablename__ = "markdowns"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    unit_type: Mapped[str]
    quantity_grams: Mapped[int | None]
    shelf_price_minor: Mapped[int] = mapped_column(BigInteger)
    original_minor: Mapped[int] = mapped_column(BigInteger)
    price_minor: Mapped[int] = mapped_column(BigInteger)
    use_by: Mapped[date | None]  # made from a batch: its expiry date at that moment
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("stock_batches.id"))
    reason: Mapped[str]
    label_count: Mapped[int]
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime]
    cancelled_at: Mapped[datetime | None]
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    # Null for those made before migration 0036.
    idempotency_key: Mapped[UUID | None] = mapped_column(unique=True)
    request_hash: Mapped[str | None]


class MarkdownLabel(Base):
    """One sticker. It sells once: `sold_sale_id` is set by the completing sale."""

    __tablename__ = "markdown_labels"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    markdown_id: Mapped[UUID] = mapped_column(ForeignKey("markdowns.id"))
    code: Mapped[str] = mapped_column(CHAR(13), unique=True)
    sold_sale_id: Mapped[UUID | None] = mapped_column(ForeignKey("sales.id"))
    sold_at: Mapped[datetime | None]
    voided_at: Mapped[datetime | None]
