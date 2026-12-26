"""Stock counts. Entries change only under a lock of the count's row (stock/counts.py)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ARRAY, BigInteger, DateTime, ForeignKey, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from supermarket.core.db import Base
from supermarket.core.ids import uuid7


class StockCount(Base):
    """Cancelled, never deleted."""

    __tablename__ = "stock_counts"

    id: Mapped[UUID] = mapped_column(primary_key=True)  # chosen by the client
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    number: Mapped[str]
    scope: Mapped[str]  # all, category, negative, scanned
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    status: Mapped[str]  # open, review, posting, posted, cancelled
    # +1 whenever what a review shows may have changed: reopened, reviewed again, set to zero
    version: Mapped[int] = mapped_column(default=1)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    start_position: Mapped[UUID]  # the same, among the movements
    posted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))  # who started it
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when it ended
    ledger_position: Mapped[UUID | None]  # the same, among the movements


class StockCountProduct(Base):
    """Insert-only: the products of a count of a category or of negative stock, as they were when it
    was created. Negative stock is counted by this list. A category's products are those it has
    now; the list tells which of them came into it since."""

    __tablename__ = "stock_count_products"

    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)


class StockCountClaim(Base):
    """The unposted count that a product is counted in: from its first entry until the count is
    posted or cancelled, also between a recount and the next entry. So it is in one at most."""

    __tablename__ = "stock_count_claims"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"))


class StockCountEntry(Base):
    """What someone found, in base units. Never edited: a recount replaces it."""

    __tablename__ = "stock_count_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True)  # chosen by the client
    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    area: Mapped[str]  # shelf, stockroom
    quantity: Mapped[int] = mapped_column(BigInteger)
    not_found: Mapped[bool] = mapped_column(default=False)  # a zero set by the review
    # Read together, under the lock of the product's balance (count_rules.CountEntry), as of when
    # it was counted.
    balance_at_entry: Mapped[int] = mapped_column(BigInteger)
    received_at_entry: Mapped[int] = mapped_column(BigInteger)
    corrected_at_entry: Mapped[int] = mapped_column(BigInteger)
    # Its place among the product's movements and entries, like GoodsReceiptLine.ledger_position.
    # That is when it was counted, not when it arrived.
    ledger_position: Mapped[UUID]
    waited_seconds: Mapped[int] = mapped_column(default=0)  # until it arrived
    counted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    counted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Entries of the same phone that it knew to come before this one, though it had no answer for
    # them: how long requests travel can blur the order of the places.
    counted_after: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid))
    replaced_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StockCountDroppedEntry(Base):
    """Insert-only: an id that a recount replaced before its entry arrived."""

    __tablename__ = "stock_count_dropped_entries"

    entry_id: Mapped[UUID] = mapped_column(primary_key=True)
    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    reason: Mapped[str] = mapped_column(default="recount")  # as StockCountMark.reason
    dropped_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    dropped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StockCountMark(Base):
    """Insert-only: at this place what was counted of a product before it stopped counting: it was
    to be counted again, was taken out of the count, or, in one area, an entry replaced it. So an
    entry from before that arrives later is not used either."""

    __tablename__ = "stock_count_marks"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    area: Mapped[str | None]  # None: both
    reason: Mapped[str]  # recount, taken_out, replaced
    ledger_position: Mapped[UUID]
    happened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry_id: Mapped[UUID | None]  # the entry that replaced
    made_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class StockCountResult(Base):
    """A product to correct, or whose records were mended, written when posting starts. Done: it
    has its correction, with the movement unless that is 0, or why it could not be corrected."""

    __tablename__ = "stock_count_results"

    count_id: Mapped[UUID] = mapped_column(ForeignKey("stock_counts.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    counted: Mapped[int] = mapped_column(BigInteger)
    expected: Mapped[int] = mapped_column(BigInteger)  # by its entries alone
    # Mended in the records since it was counted (count_rules.records_changed): when posting
    # started, and once it is done, when it was corrected.
    records_changed: Mapped[int] = mapped_column(BigInteger)
    correction: Mapped[int | None] = mapped_column(BigInteger)  # counted less all that; 0: none
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    movement_id: Mapped[UUID | None]
    ledger_position: Mapped[UUID | None]  # its place, also where there was nothing to correct
    unit_cost_micro: Mapped[int | None] = mapped_column(BigInteger)  # as on the movement
    # The product had no average cost, and got this one (read by purchasing/cost_history.py).
    set_average: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None]


class StockCountOffset(Base):
    """Insert-only: by how much a posted count's correction gave way when a document that the
    count had seen was corrected later, or voided (purchasing/counted.py)."""

    __tablename__ = "stock_count_offsets"

    movement_id: Mapped[UUID] = mapped_column(primary_key=True)
    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"))
    # Not a foreign key: it would wait for a count that is being posted, which waits for this.
    count_id: Mapped[UUID]
    quantity: Mapped[int] = mapped_column(BigInteger)
    document_id: Mapped[UUID]  # the correction of a delivery, or the voided supplier return
    # The first count that had seen the document, whose correction this takes back. Not a foreign
    # key either.
    first_count_id: Mapped[UUID]
    # Where the cost history replays it: in the place of the count's own correction.
    history_place: Mapped[UUID | None]
