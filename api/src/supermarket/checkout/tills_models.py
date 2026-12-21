from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, LargeBinary, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class Till(Base):
    __tablename__ = "tills"
    __table_args__ = (UniqueConstraint("store_id", "code", name="tills_store_code_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    code: Mapped[str]
    name: Mapped[str]
    is_active: Mapped[bool] = mapped_column(server_default="true")
    device_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, unique=True)
    device_registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TillCounter(Base):
    __tablename__ = "till_counters"

    till_id: Mapped[UUID] = mapped_column(ForeignKey("tills.id"), primary_key=True)
    next_receipt_number: Mapped[int] = mapped_column(server_default="1")
