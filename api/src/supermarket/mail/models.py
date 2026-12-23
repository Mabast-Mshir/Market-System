from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class EmailOutbox(Base):
    """A message waiting to be sent by the worker (or sent, or given up on). It holds
    personal data, so retention and customer deletion delete or blank it."""

    __tablename__ = "email_outbox"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    customer_id: Mapped[UUID | None] = mapped_column(ForeignKey("customers.id"))
    to_address: Mapped[str]
    subject: Mapped[str]
    body_text: Mapped[str]
    body_html: Mapped[str]
    sale_id: Mapped[UUID | None] = mapped_column(ForeignKey("sales.id"))
    status: Mapped[str]  # pending, sent or failed
    attempts: Mapped[int]
    next_attempt_at: Mapped[datetime]  # of a failed message: when it was given up on
    last_error: Mapped[str | None]
    created_at: Mapped[datetime]
    sent_at: Mapped[datetime | None]
