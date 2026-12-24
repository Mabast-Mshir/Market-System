"""Stock counts while the shop trades.

A count is open while people walk the shop and add entries from their phones. A manager then
reviews it: entries stop, unless the count is reopened. Posting corrects the stock of every
product by what was counted less what was expected when it was counted (count_rules), so what is
sold in the meantime stays sold. Only movements that mend the records, a delivery's correction
for one, still change that difference: the review works them in, and posting does so again when it
holds the lock of the product's stock.

Entries come over poor connections. The phone chooses their ids, and an entry is never edited: a
recount replaces the entries it names, those that have not arrived yet included. So a request
that comes late, or twice, changes nothing.

Counting is blind: nothing here tells someone without stock_counts.post what the system expects,
errors included. The routes leave it out of what they answer.

Lock order: the count's row (shared by entries, exclusive for everything else), `store_counters`,
the records of the store (stock.service.lock_records), the claims in product order, then stock in
product order. A product is in one unposted count at
most: `stock_count_claims` has it as its key, so two counts that add it at once meet there.
Setting products to zero locks no stock: one statement reads every balance at one moment, after
the claims are taken, because a count that just gave a claim up has corrected the stock. It keeps
out every document and mend while it runs, so that each is clearly before or after the entries.

More than CHUNK products are posted by the worker, CHUNK a transaction. What is to be done is
written down when posting starts, and each transaction holds the count's row, so it does not
matter who posts, how many at once, or where the last one stopped.
"""

import base64
import binascii
import json
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID

from sqlalchemy import CursorResult, exists, func, insert, literal, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError
from sqlalchemy.orm import Session, aliased

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Category, Product
from supermarket.core.clock import Clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import Conflict, DomainError, NotFound, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.stock.count_models import (
    StockCount,
    StockCountClaim,
    StockCountDroppedEntry,
    StockCountEntry,
    StockCountProduct,
    StockCountResult,
)
from supermarket.stock.count_rules import Area
from supermarket.stock.models import StockBalance, StockMovement
from supermarket.stock.rules import MAX_DELTA, MovementType
from supermarket.stock.service import (
    StockNow,
    in_category,
    lock_records,
    lock_stock,
    record_movement,
)
from supermarket.stores.service import lock_counter
from supermarket.suppliers import service as suppliers

logger = logging.getLogger(__name__)

PAGE_SIZE = 50
CHUNK = 200  # products corrected in one transaction, and at most in the request itself

Scope = Literal["all", "category", "negative", "scanned"]

# Two entries compare what was received up to each of them, so only the moment from which both
# sums start must be the same. A movement may have been timed before it waited for the stock.
_MARGIN = timedelta(days=1)
_ARRIVALS = "('received', 'receipt_correction', 'supplier_return')"


@dataclass(frozen=True)
class CountSummary:
    count: StockCount
    category_name: dict[str, str] | None
    created_by_name: str | None
    posted_by_name: str | None


@dataclass(frozen=True)
class EntryRow:
    entry: StockCountEntry
    product: Product
    counted_by_name: str | None


class Progress(NamedTuple):
    done: int  # failed ones included
    total: int
    failed: int


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return ctx.store_id


# ---- the count --------------------------------------------------------------------------------


def _count_query(ctx: Ctx, count_id: UUID):
    return select(StockCount).where(
        StockCount.id == count_id, StockCount.store_id == _store_id(ctx)
    )


def _found(count: StockCount | None) -> StockCount:
    if count is None:
        raise NotFound("Stock count not found")
    return count


def get_count(ctx: Ctx, count_id: UUID) -> StockCount:
    return _found(ctx.session.scalar(_count_query(ctx, count_id)))


def _lock_count(ctx: Ctx, count_id: UUID, *, shared: bool = False) -> StockCount:
    """The count as it is now, its row locked to the end of the transaction. Entries share the
    lock: they do not wait for one another, only for a change of the count itself."""
    return _found(
        ctx.session.scalar(
            _count_query(ctx, count_id)
            .with_for_update(read=shared)
            .execution_options(populate_existing=True)
        )
    )


def _refuse_cancelled(count: StockCount) -> None:
    if count.status == "cancelled":
        raise Conflict("The stock count was cancelled", code="count_cancelled")


def _refuse_posting(count: StockCount) -> None:
    if count.status in ("posting", "posted"):
        raise Conflict("The stock count is being posted, or is posted", code="count_posted")


def _require_open(count: StockCount) -> None:
    _refuse_cancelled(count)
    _refuse_posting(count)
    if count.status != "open":
        raise Conflict("The stock count is being reviewed", code="count_not_open")


def _require_review(count: StockCount) -> None:
    _refuse_cancelled(count)
    _refuse_posting(count)
    if count.status != "review":
        raise Conflict("Finish counting and review it first", code="count_not_in_review")


def _record(ctx: Ctx, action: str, count: StockCount, after: dict[str, Any]) -> None:
    """No costs in the audit of a count."""
    audit.record(
        ctx,
        action=f"stock_count.{action}",
        entity_type="stock_count",
        entity_id=count.id,
        after={"number": count.number} | after,
    )


def _summaries():
    created, posted = aliased(User), aliased(User)
    return (
        select(StockCount, Category.name, created.display_name, posted.display_name)
        .outerjoin(Category, Category.id == StockCount.category_id)
        .outerjoin(created, created.id == StockCount.created_by)
        .outerjoin(posted, posted.id == StockCount.posted_by)
    )


def summary_of(ctx: Ctx, count: StockCount) -> CountSummary:
    row = ctx.session.execute(_summaries().where(StockCount.id == count.id)).one()
    return CountSummary(*row)


def list_counts(
    ctx: Ctx, *, status: str | None, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[CountSummary], str | None]:
    """Newest first."""
    stmt = _summaries().where(StockCount.store_id == _store_id(ctx))
    if status is not None:
        stmt = stmt.where(StockCount.status == status)
    if cursor:
        stmt = stmt.where(
            tuple_(StockCount.created_at, StockCount.id) < tuple_(*decode_time_cursor(cursor))
        )
    rows = ctx.session.execute(
        stmt.order_by(StockCount.created_at.desc(), StockCount.id.desc()).limit(limit + 1)
    ).all()
    items = [CountSummary(*row) for row in rows[:limit]]
    if len(rows) <= limit:
        return items, None
    last = items[-1].count
    return items, encode_time_cursor(last.created_at, last.id)


def _created_already(
    ctx: Ctx, count_id: UUID, scope: Scope, category_id: UUID | None
) -> StockCount | None:
    found = ctx.session.scalar(
        select(StockCount)
        .where(StockCount.id == count_id)
        .execution_options(populate_existing=True)
    )
    if found is None:
        return None
    if (found.store_id, found.scope, found.category_id) != (ctx.store_id, scope, category_id):
        raise _count_id_used()
    return found


def _count_id_used() -> Conflict:
    return Conflict("This id was used for another stock count", code="idempotency_conflict")


def create_count(
    ctx: Ctx, count_id: UUID, scope: Scope, category_id: UUID | None = None
) -> StockCount:
    """An open count under the id the client chose; sent again, the one it made, as it is now."""
    session, store_id = ctx.session, _store_id(ctx)
    if (scope == "category") != (category_id is not None):
        raise ValidationFailed(
            "A category goes with the scope category, and only with it",
            code="count_category_invalid",
        )
    found = _created_already(ctx, count_id, scope, category_id)
    if found is not None:
        return found
    if category_id is not None and session.get(Category, category_id) is None:
        raise NotFound("Category not found")
    counter = lock_counter(session, store_id)  # a twin waits here
    found = _created_already(ctx, count_id, scope, category_id)
    if found is not None:
        return found
    count = StockCount(
        id=count_id,
        store_id=store_id,
        number=f"SC-{counter.next_sc_number:06d}",
        scope=scope,
        category_id=category_id,
        status="open",
        created_by=ctx.actor.user_id,
        created_at=ctx.clock.now(),
    )
    try:
        with session.begin_nested():
            session.add(count)
    except IntegrityError as exc:
        # this store's numbers are locked, so the twin of the id belongs to another store
        if catalogue.constraint_name(exc) != "stock_counts_pkey":
            raise
        raise _count_id_used() from exc
    counter.next_sc_number += 1
    if scope == "negative":
        session.execute(
            insert(StockCountProduct).from_select(
                ["count_id", "product_id"],
                select(literal(count_id), StockBalance.product_id).where(
                    StockBalance.store_id == store_id, StockBalance.quantity < 0
                ),
            )
        )
    session.flush()
    _record(ctx, "create", count, {"scope": scope, "category_id": category_id})
    return count


def _move_to(ctx: Ctx, count: StockCount, status: str) -> None:
    count.status = status
    count.version += 1
    ctx.session.flush()
    _record(ctx, status, count, {})


def to_review(ctx: Ctx, count_id: UUID) -> StockCount:
    count = _lock_count(ctx, count_id)
    if count.status == "review":
        return count
    _require_open(count)
    _move_to(ctx, count, "review")
    return count


def reopen(ctx: Ctx, count_id: UUID) -> StockCount:
    count = _lock_count(ctx, count_id)
    if count.status == "open":
        return count
    _require_review(count)
    _move_to(ctx, count, "open")
    return count


def cancel(ctx: Ctx, count_id: UUID) -> StockCount:
    count = _lock_count(ctx, count_id)
    if count.status == "cancelled":
        return count
    _refuse_posting(count)
    _move_to(ctx, count, "cancelled")
    _give_up_claims(ctx, count)
    return count


# ---- entries ----------------------------------------------------------------------------------

_LIVE = StockCountEntry.replaced_at.is_(None)

_RECEIVED = text(
    f"""
    SELECT CAST(coalesce(sum(quantity_delta), 0) AS bigint) FROM stock_movements
    WHERE store_id = :store_id AND product_id = :product_id AND occurred_at >= :since
      AND movement_type IN {_ARRIVALS}
    """
)

# What counts have given way for corrections of documents (purchasing/counted.py). Such a
# correction moved no stock, so wherever it is added up, this is added too.
_OFFSETS = """
    SELECT CAST(coalesce(sum(o.quantity), 0) AS bigint) FROM stock_count_offsets o
    WHERE o.store_id = :store_id AND o.product_id = :product_id
"""


def _posted_after(place: str) -> str:
    """Whether the document that movement `c` corrects was posted after a place in the ledger. A
    line of a delivery has a place even if nothing of it came."""
    return f"""(
        c.reference_type = 'goods_receipt' AND EXISTS (
            SELECT FROM goods_receipt_lines d
            WHERE d.receipt_id = c.reference_id AND d.product_id = c.product_id
              AND d.ledger_position > {place}
        )
        OR c.reference_type = 'supplier_return' AND EXISTS (
            SELECT FROM stock_movements d
            WHERE d.store_id = c.store_id AND d.product_id = c.product_id
              AND d.occurred_at >= :since AND d.id > {place}
              AND d.movement_type = 'supplier_return' AND d.reference_id = c.reference_id
        )
    )"""


# Corrections made after a place in the ledger, on documents that were posted before it. (The
# void of a supplier return is one too: the goods never left.)
_CORRECTED = text(
    f"""
    SELECT CAST(coalesce(sum(c.quantity_delta), 0) AS bigint) FROM stock_movements c
    WHERE c.store_id = :store_id AND c.product_id = :product_id AND c.occurred_at >= :since
      AND c.movement_type = 'receipt_correction' AND c.id > :place
      AND NOT {_posted_after(":place")}
    """
)


def _arrivals(session: Session, count: StockCount, product_id: UUID, area: Area) -> tuple[int, int]:
    """`received` and `corrected` of a new entry (count_rules). The product's stock is locked."""
    where = {
        "store_id": count.store_id,
        "product_id": product_id,
        "since": count.created_at - _MARGIN,
    }
    received = session.scalar(_RECEIVED, where) + session.scalar(text(_OFFSETS), where)
    if area == "stockroom":
        return received, 0
    stockroom = session.scalar(
        select(StockCountEntry.ledger_position)
        .where(
            StockCountEntry.count_id == count.id,
            StockCountEntry.product_id == product_id,
            StockCountEntry.area == "stockroom",
            _LIVE,
        )
        .order_by(StockCountEntry.ledger_position.desc())
        .limit(1)
    )
    if stockroom is None:
        return received, 0
    after = where | {"place": stockroom}
    corrected = session.scalar(_CORRECTED, after)
    offset = session.scalar(text(f"{_OFFSETS} AND o.movement_id > :place"), after)
    return received, corrected + offset


def _entry_id_used() -> Conflict:
    return Conflict("This id was used for another entry", code="idempotency_conflict")


def _sent_before(
    ctx: Ctx, count: StockCount, entry_id: UUID, product_id: UUID, area: Area, quantity: int
) -> StockCountEntry | None:
    """The entry with this id, as it is now, if it was sent before."""
    entry = ctx.session.get(StockCountEntry, entry_id, populate_existing=True)
    if entry is not None:
        if (entry.count_id, entry.product_id, entry.area, entry.quantity) != (
            count.id,
            product_id,
            area,
            quantity,
        ):
            raise _entry_id_used()
        return entry
    dropped = ctx.session.get(StockCountDroppedEntry, entry_id)
    if dropped is not None:
        if (dropped.count_id, dropped.product_id) != (count.id, product_id):
            raise _entry_id_used()
        raise Conflict("The entry was replaced by a recount", code="entry_replaced")
    return None


def _in_scope(session: Session, count: StockCount, product_id: UUID) -> bool:
    if count.category_id is not None:
        return bool(
            session.scalar(
                select(exists().where(Product.id == product_id, in_category(count.category_id)))
            )
        )
    if count.scope == "negative":
        return session.get(StockCountProduct, (count.id, product_id)) is not None
    return True


def _claim(session: Session, count: StockCount, product_id: UUID) -> None:
    """Take the product for this count, or refuse. If another transaction is just taking it,
    this one waits to see whether it does."""
    while True:
        taken = session.scalar(
            upsert(StockCountClaim)
            .values(store_id=count.store_id, product_id=product_id, count_id=count.id)
            .on_conflict_do_nothing()
            .returning(StockCountClaim.count_id)
        )
        if taken is not None:
            return
        holder = session.execute(
            select(StockCount.id, StockCount.number)
            .join(StockCountClaim, StockCountClaim.count_id == StockCount.id)
            .where(
                StockCountClaim.store_id == count.store_id,
                StockCountClaim.product_id == product_id,
            )
        ).one_or_none()
        if holder is None:
            continue  # given up in between
        if holder.id != count.id:
            raise Conflict(
                f"The product is being counted in {holder.number}",
                code="in_other_count",
                details={"number": holder.number},
            )
        return


def add_entry(
    ctx: Ctx, count_id: UUID, entry_id: UUID, *, product_id: UUID, area: Area, quantity: int
) -> StockCountEntry:
    """What someone found of a product, added to its other entries. Sent again, it changes
    nothing and answers the entry as it is now, replaced or not."""
    if not 0 <= quantity <= MAX_DELTA:
        raise ValidationFailed("Invalid quantity", code="quantity_invalid")
    session = ctx.session
    count = _lock_count(ctx, count_id, shared=True)
    sent = _sent_before(ctx, count, entry_id, product_id, area, quantity)
    if sent is not None:
        return sent
    _require_open(count)
    product = catalogue.get_product(session, product_id)
    if not _in_scope(session, count, product_id):
        raise Conflict("The product is not in this count", code="product_not_in_count")
    _claim(session, count, product_id)
    # Fixed from here on, by the claim.
    if session.scalar(select(Product.unit_type).where(Product.id == product_id)) != (
        product.unit_type
    ):
        raise Conflict(
            "The product's unit type was just changed",
            code="unit_type_changed",
            details={"product_id": str(product_id)},
        )
    # The tills wait for this product from here to the end of the request.
    balance = lock_stock(ctx, [product_id])[product_id].quantity
    received, corrected = _arrivals(session, count, product_id, area)
    entry = StockCountEntry(
        id=entry_id,
        count_id=count.id,
        product_id=product_id,
        area=area,
        quantity=quantity,
        balance_at_entry=balance,
        received_at_entry=received,
        corrected_at_entry=corrected,
        ledger_position=uuid7(),
        counted_by=ctx.actor.user_id,
        counted_at=ctx.clock.now(),
    )
    try:
        with session.begin_nested():
            session.add(entry)
    except IntegrityError as exc:
        if catalogue.constraint_name(exc) != "stock_count_entries_pkey":
            raise
        # the same request, sent twice, committed first
        twin = _sent_before(ctx, count, entry_id, product_id, area, quantity)
        if twin is None:
            raise
        return twin
    return entry


def recount(ctx: Ctx, count_id: UUID, product_id: UUID, entry_ids: Collection[UUID]) -> None:
    """Replace the product's entries: they count no more, and it can be counted again.

    `entry_ids` are all the entries the client knows of, also those it sent without getting an
    answer: one that arrives later is refused. Refused if someone else added another entry.
    Sent again, it changes nothing, whatever was counted since."""
    session, ids = ctx.session, set(entry_ids)
    count = _lock_count(ctx, count_id)
    known = session.scalars(
        select(StockCountEntry)
        .where(StockCountEntry.id.in_(ids))
        .execution_options(populate_existing=True)
    ).all()
    dropped = session.scalars(
        select(StockCountDroppedEntry).where(StockCountDroppedEntry.entry_id.in_(ids))
    ).all()
    if any((e.count_id, e.product_id) != (count.id, product_id) for e in (*known, *dropped)):
        raise _entry_id_used()
    live = [e for e in known if e.replaced_at is None]
    unseen = ids - {e.id for e in known} - {e.entry_id for e in dropped}
    if ids and not live and not unseen:
        return
    _require_open(count)
    catalogue.get_product(session, product_id)
    others = session.scalar(
        select(func.count()).where(
            StockCountEntry.count_id == count.id,
            StockCountEntry.product_id == product_id,
            StockCountEntry.id.not_in(ids),
            _LIVE,
        )
    )
    if others:
        raise Conflict("Someone added another entry of the product", code="entries_changed")
    now = ctx.clock.now()
    if live:
        for entry in live:
            entry.replaced_by = ctx.actor.user_id
            entry.replaced_at = now
        session.execute(
            StockCountClaim.__table__.delete().where(
                StockCountClaim.store_id == count.store_id,
                StockCountClaim.product_id == product_id,
                StockCountClaim.count_id == count.id,
            )
        )
    try:
        with session.begin_nested():
            session.add_all(
                StockCountDroppedEntry(
                    entry_id=entry_id,
                    count_id=count.id,
                    product_id=product_id,
                    dropped_by=ctx.actor.user_id,
                    dropped_at=now,
                )
                for entry_id in unseen
            )
    except IntegrityError as exc:
        # the count is locked, so the twin of the id belongs to another one
        if catalogue.constraint_name(exc) != "stock_count_dropped_entries_pkey":
            raise
        raise _entry_id_used() from exc


def _entries_query():
    return (
        select(StockCountEntry, Product, User.display_name)
        .join(Product, Product.id == StockCountEntry.product_id)
        .outerjoin(User, User.id == StockCountEntry.counted_by)
    )


def entry_row(ctx: Ctx, entry: StockCountEntry) -> EntryRow:
    row = ctx.session.execute(_entries_query().where(StockCountEntry.id == entry.id)).one()
    return EntryRow(*row)


def list_entries(
    ctx: Ctx,
    count_id: UUID,
    *,
    product_id: UUID | None,
    cursor: str | None,
    limit: int = PAGE_SIZE,
) -> tuple[list[EntryRow], str | None]:
    """The entries that count, the latest first."""
    count = get_count(ctx, count_id)
    place = StockCountEntry.ledger_position
    stmt = _entries_query().where(StockCountEntry.count_id == count.id, _LIVE)
    if product_id is not None:
        stmt = stmt.where(StockCountEntry.product_id == product_id)
    if cursor:
        try:
            last_place, last_id = map(UUID, cursor.split("."))
        except ValueError as exc:
            raise ValidationFailed("Invalid cursor", code="invalid_cursor") from exc
        stmt = stmt.where(tuple_(place, StockCountEntry.id) < tuple_(last_place, last_id))
    rows = ctx.session.execute(
        stmt.order_by(place.desc(), StockCountEntry.id.desc()).limit(limit + 1)
    ).all()
    items = [EntryRow(*row) for row in rows[:limit]]
    last = items[-1].entry if len(rows) > limit else None
    return items, f"{last.ledger_position}.{last.id}" if last else None


def list_products(
    ctx: Ctx, count_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[tuple[Product, bool]], str | None]:
    """The fixed products of a count of negative stock, by SKU, and whether each was counted.
    Other counts have no such list."""
    count = get_count(ctx, count_id)
    stmt = (
        select(Product, _entry_in(count, Product.id).is_not(None))
        .join(StockCountProduct, StockCountProduct.product_id == Product.id)
        .where(StockCountProduct.count_id == count.id)
    )
    rows = ctx.session.execute(_by_sku(stmt, cursor, limit)).all()
    items = [(product, counted) for product, counted in rows[:limit]]
    return items, catalogue._encode_cursor(items[-1][0]) if len(rows) > limit else None


def _by_sku(stmt, cursor: str | None, limit: int):
    if cursor:
        sku, last_id = catalogue._decode_cursor(cursor)
        stmt = stmt.where(tuple_(func.lower(Product.sku), Product.id) > tuple_(sku, last_id))
    return stmt.order_by(func.lower(Product.sku), Product.id).limit(limit + 1)


# A count writes up to 100,000 rows at once. Until they are analysed the database believes there
# are none, and a join to them may compare every row with every other. So statements about whole
# counts look their entries and results up by product: a subquery with a LIMIT is never
# turned into a join.

# ---- the review -------------------------------------------------------------------------------

# Per product: what was counted and what was expected, as count_rules.expected works it out, and
# the places from which count_rules.records_changed looks for mends (tests hold them together).
_COUNTED = """
    SELECT product_id, counted, last_at,
           CASE WHEN stockroom_at IS NULL THEN last_at
                ELSE coalesce(shelf_at, last_at) END AS reference_at,
           CASE WHEN shelf_at IS NULL THEN last_at
                ELSE coalesce(stockroom_at, last_at) END AS goods_seen_at,
           CASE WHEN shelf_at IS NULL OR stockroom_at IS NULL THEN last_balance
                ELSE shelf_balance + stockroom_received - shelf_received
                     + CASE WHEN stockroom_at < shelf_at THEN shelf_corrected ELSE 0 END
           END AS expected
    FROM (
        SELECT product_id, CAST(sum(quantity) AS bigint) AS counted,
               (array_agg(balance_at_entry ORDER BY ledger_position DESC))[1] AS last_balance,
               (array_agg(ledger_position ORDER BY ledger_position DESC))[1] AS last_at,
               (array_agg(ledger_position ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'shelf'))[1] AS shelf_at,
               (array_agg(balance_at_entry ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'shelf'))[1] AS shelf_balance,
               (array_agg(received_at_entry ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'shelf'))[1] AS shelf_received,
               (array_agg(corrected_at_entry ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'shelf'))[1] AS shelf_corrected,
               (array_agg(ledger_position ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'stockroom'))[1] AS stockroom_at,
               (array_agg(received_at_entry ORDER BY ledger_position DESC)
                   FILTER (WHERE area = 'stockroom'))[1] AS stockroom_received
        FROM stock_count_entries
        WHERE count_id = :count_id AND replaced_at IS NULL
        GROUP BY product_id
    ) entries
"""


def _with_mends(counted: str, only: str = "") -> str:
    """The start of a statement: `counted`, rows of _COUNTED, and `mended`, the products among them
    with a count_rules.records_changed. It starts from the mends, which are few and have an index
    of their own (stock_movements_mends_idx, with this same condition). `only` limits them."""
    return f"""
    WITH counted AS MATERIALIZED ({counted}),
    mends AS MATERIALIZED (
        SELECT * FROM stock_movements
        WHERE store_id = :store_id AND occurred_at >= :since {only}
          AND (movement_type = 'receipt_correction'
               OR movement_type IN ('count_correction', 'opening_balance')
                  AND reference_type IS DISTINCT FROM 'stock_count')
    ),
    mended AS MATERIALIZED (
        SELECT product_id, CAST(sum(quantity) AS bigint) AS quantity
        FROM (
            SELECT c.product_id, c.quantity_delta AS quantity
            FROM mends c JOIN counted e ON e.product_id = c.product_id
            WHERE c.movement_type <> 'receipt_correction' AND c.id > e.reference_at
               OR c.movement_type = 'receipt_correction' AND c.id > e.last_at
                  AND NOT {_posted_after("e.goods_seen_at")}
            UNION ALL
            SELECT o.product_id, o.quantity
            FROM stock_count_offsets o JOIN counted e ON e.product_id = o.product_id
            WHERE o.store_id = :store_id AND o.movement_id > e.last_at
        ) made
        GROUP BY product_id
    )"""


# `expected` has the records' changes in it: as they are now, or, once a product is posted, as they
# were then. The cost of a line: once it is posted, the one it was posted at; before, the one it
# would be. `kind` puts the lines in groups: a difference with a known value, one without, no
# difference.
_LINES = f"""
    {_with_mends(_COUNTED)},
    changed AS (
        SELECT e.product_id, e.counted, e.expected,
               CASE WHEN r.done_at IS NOT NULL THEN r.records_changed
                    WHEN :fixed THEN 0 ELSE coalesce(m.quantity, 0) END AS records_changed,
               r.movement_id, r.unit_cost_micro, r.error,
               CASE WHEN r.product_id IS NULL THEN NULL WHEN r.done_at IS NULL THEN 'waiting'
                    WHEN r.error IS NULL THEN 'posted' ELSE 'failed' END AS result
        FROM counted e
        LEFT JOIN mended m ON m.product_id = e.product_id
        LEFT JOIN LATERAL (
            SELECT * FROM stock_count_results
            WHERE count_id = :count_id AND product_id = e.product_id LIMIT 1
        ) r ON true
    ),
    priced AS (
        SELECT c.product_id, c.counted, c.expected + c.records_changed AS expected,
               c.records_changed, c.counted - c.expected - c.records_changed AS difference,
               CASE WHEN c.movement_id IS NOT NULL THEN c.unit_cost_micro
                    ELSE coalesce(b.avg_cost_micro, offer.unit_cost_micro) END AS cost,
               c.result, c.error
        FROM changed c
        LEFT JOIN stock_balances b ON b.store_id = :store_id AND b.product_id = c.product_id
        LEFT JOIN ({suppliers.PREFERRED_COSTS}) offer ON offer.product_id = c.product_id
    )
"""


def _of_count(count: StockCount) -> dict[str, Any]:
    """The parameters of a statement about what a count found."""
    return {
        "count_id": count.id,
        "store_id": count.store_id,
        "since": count.created_at - _MARGIN,
    }


def _of_lines(count: StockCount) -> dict[str, Any]:
    """Those of _LINES. What was done to the records later no longer touches a closed count."""
    return _of_count(count) | {"fixed": count.status in ("posted", "cancelled")}


_REVIEW = text(
    f"""
    {_LINES},
    ranked AS (
        SELECT *, CASE WHEN difference = 0 THEN 2 WHEN :costs AND cost IS NOT NULL THEN 0
                       ELSE 1 END AS kind,
               abs(CAST(difference AS numeric))
                   * CASE WHEN :costs AND cost IS NOT NULL THEN cost ELSE 1 END AS weight
        FROM priced
        WHERE NOT :only_failed OR result = 'failed'
    ),
    page AS (
        SELECT * FROM ranked
        WHERE CAST(:after_kind AS integer) IS NULL
           OR (kind, -weight, product_id)
              > (:after_kind, -CAST(:after_weight AS numeric), CAST(:after_id AS uuid))
        ORDER BY kind, weight DESC, product_id
        LIMIT :limit
    )
    SELECT page.*, p.sku, p.name, p.unit_type
    FROM page JOIN products p ON p.id = page.product_id
    ORDER BY kind, weight DESC, product_id
    """
)

_TOTALS = text(
    f"""
    {_LINES}
    SELECT count(*) AS products, count(*) FILTER (WHERE difference <> 0) AS different,
           count(*) FILTER (WHERE difference <> 0 AND cost IS NULL) AS without_cost,
           coalesce(sum(CAST(difference AS numeric) * cost) FILTER (WHERE difference > 0), 0)
               AS surplus_micro,
           coalesce(sum(CAST(difference AS numeric) * cost) FILTER (WHERE difference < 0), 0)
               AS missing_micro
    FROM priced
    """
)


@dataclass(frozen=True)
class ReviewLine:
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: str
    counted: int
    expected: int  # with records_changed
    records_changed: int  # since it was counted
    difference: int
    unit_cost_micro: int | None
    result: str | None  # waiting, posted, failed; None: there is nothing to post, or not yet
    error: str | None


@dataclass(frozen=True)
class ReviewTotals:
    products: int
    different: int
    without_cost: int  # of the different ones
    surplus_micro: int
    missing_micro: int  # below 0


def _decode_review_cursor(cursor: str) -> dict[str, Any]:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        kind, weight, product_id = json.loads(
            base64.b64decode(padded, altchars=b"-_", validate=True)
        )
        if kind not in (0, 1, 2) or not re.fullmatch(r"[0-9]{1,40}", weight):
            raise invalid
        return {"after_kind": int(kind), "after_weight": weight, "after_id": UUID(product_id)}
    # includes JSON and Unicode decode errors, and values of another type or number
    except (binascii.Error, ValueError, TypeError, AttributeError) as exc:
        raise invalid from exc


def review_lines(
    ctx: Ctx,
    count_id: UUID,
    *,
    only_failed: bool = False,
    cursor: str | None,
    limit: int = PAGE_SIZE,
) -> tuple[list[ReviewLine], str | None]:
    """The counted products: the largest difference in value first, then the differences whose
    value is not known by quantity, then what agrees. Without costs.view no value is known, so
    the order does not tell."""
    count = get_count(ctx, count_id)
    after = (
        _decode_review_cursor(cursor)
        if cursor
        else {"after_kind": None, "after_weight": None, "after_id": None}
    )
    rows = ctx.session.execute(
        _REVIEW,
        _of_lines(count)
        | {
            "costs": Permission.COSTS_VIEW in ctx.permissions,
            "only_failed": only_failed,
            "limit": limit + 1,
        }
        | after,
    ).all()
    items = [
        ReviewLine(
            r.product_id,
            r.sku,
            r.name,
            r.unit_type,
            r.counted,
            r.expected,
            r.records_changed,
            r.difference,
            r.cost,
            r.result,
            r.error,
        )
        for r in rows[:limit]
    ]
    if len(rows) <= limit:
        return items, None
    last = rows[limit - 1]
    raw = json.dumps([last.kind, str(last.weight), str(last.product_id)]).encode()
    return items, base64.urlsafe_b64encode(raw).decode().rstrip("=")


def review_totals(ctx: Ctx, count_id: UUID) -> ReviewTotals:
    count = get_count(ctx, count_id)
    row = ctx.session.execute(_TOTALS, _of_lines(count)).one()
    return ReviewTotals(
        row.products,
        row.different,
        row.without_cost,
        int(row.surplus_micro),
        int(row.missing_micro),
    )


def _entry_in(count: StockCount, product_id):
    """The id of an entry that the count has of the product, or NULL."""
    return (
        select(StockCountEntry.id)
        .where(
            StockCountEntry.count_id == count.id, StockCountEntry.product_id == product_id, _LIVE
        )
        .limit(1)
        .correlate(Product, StockBalance)
        .scalar_subquery()
    )


def _uncounted(count: StockCount):
    """The conditions, on Product and StockBalance, of the products in the count's scope that
    have stock (more or less than 0) and no entry."""
    conditions = [
        StockBalance.store_id == count.store_id,
        StockBalance.quantity != 0,
        Product.id == StockBalance.product_id,
        _entry_in(count, StockBalance.product_id).is_(None),
    ]
    if count.category_id is not None:
        conditions.append(in_category(count.category_id))
    elif count.scope == "negative":
        conditions.append(
            exists().where(
                StockCountProduct.count_id == count.id,
                StockCountProduct.product_id == StockBalance.product_id,
            )
        )
    elif count.scope == "scanned":
        conditions.append(literal(False))  # only what was scanned is in it
    return conditions


def count_uncounted(ctx: Ctx, count: StockCount) -> int:
    return (
        ctx.session.scalar(
            select(func.count()).select_from(StockBalance, Product).where(*_uncounted(count))
        )
        or 0
    )


@dataclass(frozen=True)
class UncountedProduct:
    product: Product
    quantity: int
    unit_cost_micro: int | None  # as in the review
    other_count: str | None  # the number of the unposted count that has it


def list_uncounted(
    ctx: Ctx, count_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[UncountedProduct], str | None, int]:
    """What is in scope, has stock and was not counted, by SKU, as it is now; and how many
    products that is. Once posting starts, what was left out can no longer be told."""
    count = get_count(ctx, count_id)
    _refuse_cancelled(count)
    _refuse_posting(count)
    stmt = (
        select(Product, StockBalance.quantity, StockBalance.avg_cost_micro)
        .join(StockBalance, StockBalance.product_id == Product.id)
        .where(*_uncounted(count))
    )
    rows = ctx.session.execute(_by_sku(stmt, cursor, limit)).all()
    others = {
        product_id: number
        for product_id, number in ctx.session.execute(
            select(StockCountClaim.product_id, StockCount.number)
            .join(StockCount, StockCount.id == StockCountClaim.count_id)
            .where(
                StockCountClaim.store_id == count.store_id,
                StockCountClaim.product_id.in_([r.Product.id for r in rows[:limit]]),
            )
        )
    }
    unknown = [r.Product.id for r in rows[:limit] if r.avg_cost_micro is None]
    offers = suppliers.preferred_costs(ctx.session, unknown) if unknown else {}
    items = [
        UncountedProduct(
            r.Product,
            r.quantity,
            offers.get(r.Product.id) if r.avg_cost_micro is None else r.avg_cost_micro,
            others.get(r.Product.id),
        )
        for r in rows[:limit]
    ]
    after = catalogue._encode_cursor(items[-1].product) if len(rows) > limit else None
    return items, after, count_uncounted(ctx, count)


_ZERO_ENTRIES = text(
    f"""
    INSERT INTO stock_count_entries (
        id, count_id, product_id, area, quantity, not_found, balance_at_entry,
        received_at_entry, corrected_at_entry, ledger_position, counted_by, counted_at
    )
    SELECT uuidv7(), :count_id, c.product_id, 'shelf', 0, true, coalesce(b.quantity, 0),
           (
               SELECT coalesce(sum(m.quantity_delta), 0) FROM stock_movements m
               WHERE m.store_id = c.store_id AND m.product_id = c.product_id
                 AND m.occurred_at >= :since AND m.movement_type IN {_ARRIVALS}
           ) + (
               SELECT coalesce(sum(o.quantity), 0) FROM stock_count_offsets o
               WHERE o.store_id = c.store_id AND o.product_id = c.product_id
           ), 0, :place, :counted_by, :counted_at
    FROM stock_count_claims c
    LEFT JOIN stock_balances b ON b.store_id = c.store_id AND b.product_id = c.product_id
    WHERE c.count_id = :count_id AND (
        SELECT e.id FROM stock_count_entries e
        WHERE e.count_id = :count_id AND e.product_id = c.product_id AND e.replaced_at IS NULL
        LIMIT 1
    ) IS NULL
    """
)


def _rows(result) -> int:
    assert isinstance(result, CursorResult)
    return result.rowcount


def set_to_zero(ctx: Ctx, count_id: UUID) -> tuple[StockCount, int, int]:
    """Not found: count 0 of every product in scope that was not counted. Returns how many
    entries that made, and how many products were left out because another count has them."""
    session = ctx.session
    count = _lock_count(ctx, count_id)
    _require_review(count)
    lock_records(ctx, exclusive=True)
    session.execute(
        upsert(StockCountClaim)
        .from_select(
            ["store_id", "product_id", "count_id"],
            select(StockBalance.store_id, StockBalance.product_id, literal(count.id))
            .select_from(StockBalance, Product)
            .where(*_uncounted(count))
            .order_by(StockBalance.product_id),  # two counts take them in one order
        )
        .on_conflict_do_nothing()
    )
    zeroed = _rows(
        session.execute(
            _ZERO_ENTRIES,
            {
                "count_id": count.id,
                "since": count.created_at - _MARGIN,
                "place": uuid7(),
                "counted_by": ctx.actor.user_id,
                "counted_at": ctx.clock.now(),
            },
        )
    )
    left_out = count_uncounted(ctx, count)
    if zeroed:
        count.version += 1
        session.flush()
        _record(ctx, "set_to_zero", count, {"products": zeroed, "in_other_count": left_out})
    return count, zeroed, left_out


# ---- posting ----------------------------------------------------------------------------------

# Also a product whose difference is explained by now: its result says so.
_DIFFERENCES = text(
    f"""
    {_with_mends(_COUNTED)}
    INSERT INTO stock_count_results (count_id, product_id, counted, expected, records_changed)
    SELECT :count_id, e.product_id, e.counted, e.expected, coalesce(m.quantity, 0)
    FROM counted e LEFT JOIN mended m ON m.product_id = e.product_id
    WHERE e.counted <> e.expected OR m.quantity <> 0
    ON CONFLICT DO NOTHING
    """
)

_ONE = "AND product_id = :product_id"
_CHANGED_NOW = text(
    f"""
    {_with_mends(_COUNTED.replace("GROUP BY", f"{_ONE} GROUP BY"), _ONE)}
    SELECT quantity FROM mended
    """
)


def _give_up_claims(ctx: Ctx, count: StockCount) -> int:
    return _rows(
        ctx.session.execute(
            StockCountClaim.__table__.delete().where(StockCountClaim.count_id == count.id)
        )
    )


def progress(session: Session, count_id: UUID) -> Progress:
    result = StockCountResult
    return Progress(
        *session.execute(
            select(func.count(result.done_at), func.count(), func.count(result.error)).where(
                result.count_id == count_id
            )
        ).one()
    )


def post_count(ctx: Ctx, count_id: UUID, version: int) -> StockCount:
    """Correct the stock: at once if at most CHUNK products differ, else the worker does it.
    `version` is that of the count when it was reviewed. A count that is being posted, or is,
    is returned as it is."""
    session = ctx.session
    count = _lock_count(ctx, count_id)
    if count.status in ("posting", "posted"):
        return count
    _require_review(count)
    if count.version != version:
        raise Conflict("The count was changed since you reviewed it", code="count_changed")
    lock_records(ctx, exclusive=True)  # it may be closed at once: see _close
    different = _rows(session.execute(_DIFFERENCES, _of_count(count)))
    count.status = "posting"
    count.posted_by = ctx.actor.user_id
    session.flush()
    if different <= CHUNK:
        _post_some(ctx, count)
    else:
        _record(ctx, "post_started", count, {"different": different})
    return count


def _is_the_connections_fault(exc: Exception) -> bool:
    """A deadlock, a full disk, a lost connection: the product is not to blame, try again."""
    return isinstance(exc, DBAPIError) and (
        exc.connection_invalidated or isinstance(exc, OperationalError | InterfaceError)
    )


def _correct(
    ctx: Ctx,
    count: StockCount,
    product_id: UUID,
    stock: StockNow,
    difference: int,
    cost: int | None,
) -> tuple[StockMovement, bool]:
    """Move the stock of one product, which is locked and is `stock` now. Returns the movement,
    and whether the product had no average cost and got `cost`."""
    kind = MovementType.COUNT_CORRECTION
    if difference > 0 and stock.quantity == 0:
        moved = ctx.session.scalar(
            select(
                exists().where(
                    StockMovement.store_id == count.store_id,
                    StockMovement.product_id == product_id,
                )
            )
        )
        if not moved:
            kind = MovementType.OPENING_BALANCE
    movement = record_movement(
        ctx,
        product_id=product_id,
        movement_type=kind,
        quantity_delta=difference,
        reason=None,
        reference=("stock_count", count.id),
        cost_if_unknown=cost,
    )
    return movement, stock.average is None and movement.unit_cost_micro is not None


def _post_some(ctx: Ctx, count: StockCount) -> tuple[int, int]:
    """Correct the next CHUNK products of a count whose row is locked, and close it if they were
    the last. A product that fails is marked, and does not hold up the others. Returns how many
    products it did, and how many of them failed."""
    session = ctx.session
    result = StockCountResult
    waiting = session.execute(
        select(result.product_id, (result.counted - result.expected).label("found"))
        .where(result.count_id == count.id, result.done_at.is_(None))
        .order_by(result.product_id)
        .limit(CHUNK + 1)
    ).all()
    last, waiting = len(waiting) <= CHUNK, waiting[:CHUNK]
    product_ids = [w.product_id for w in waiting]
    costs = suppliers.preferred_costs(session, product_ids)
    # Up to 100,000 rows, so before any stock is locked.
    products = _give_up_claims(ctx, count) if last else 0
    done = []
    for product_id, found in waiting:
        # From here on the tills wait for this product, and nobody mends its records.
        stock = lock_stock(ctx, [product_id])[product_id]
        records_changed = (
            session.scalar(_CHANGED_NOW, _of_count(count) | {"product_id": product_id}) or 0
        )
        difference = found - records_changed
        outcome: dict[str, Any] = {
            "count_id": count.id,
            "product_id": product_id,
            "records_changed": records_changed,
            "correction": difference,
            "movement_id": None,
            "unit_cost_micro": None,
            "set_average": False,
            "ledger_position": None,
            "error": None,
        }
        done.append(outcome)
        if difference == 0:
            outcome["ledger_position"] = uuid7()
            continue
        try:
            with session.begin_nested():
                movement, set_average = _correct(
                    ctx, count, product_id, stock, difference, costs.get(product_id)
                )
                outcome["movement_id"] = outcome["ledger_position"] = movement.id
                outcome["unit_cost_micro"] = movement.unit_cost_micro
                outcome["set_average"] = set_average
        except Exception as exc:
            if _is_the_connections_fault(exc):
                raise
            logger.warning("stock count %s: product %s failed", count.id, product_id, exc_info=True)
            outcome["correction"] = None
            outcome["error"] = exc.code if isinstance(exc, DomainError) else type(exc).__name__
    if done:
        now = ctx.clock.now()
        session.execute(update(result), [outcome | {"done_at": now} for outcome in done])
    if last:
        _close(ctx, count, products)
    session.flush()
    return len(done), sum(outcome["error"] is not None for outcome in done)


def _close(ctx: Ctx, count: StockCount, products: int) -> None:
    """The records are locked. So each document is corrected either before, and the count has
    seen it, or after, and then finds the count posted (purchasing/counted.py): also for the
    products that agreed, whose stock is not locked here."""
    count.status = "posted"
    count.ledger_position = uuid7()
    count.posted_at = ctx.clock.now()
    ctx.session.flush()
    result = StockCountResult
    up, down, wrong = ctx.session.execute(
        select(
            func.count().filter(result.correction > 0),
            func.count().filter(result.correction < 0),
            func.count(result.error),
        ).where(result.count_id == count.id)
    ).one()
    not_found = ctx.session.scalar(
        select(func.count()).where(
            StockCountEntry.count_id == count.id, StockCountEntry.not_found, _LIVE
        )
    )
    totals = {"products": products, "not_found": not_found, "up": up, "down": down}
    _record(ctx, "post", count, totals | {"failed": wrong})


class Waiting(NamedTuple):
    count_id: UUID
    store_id: UUID
    number: str
    posted_by: UUID | None
    username: str | None


def waiting_counts(session: Session) -> list[Waiting]:
    """The counts of every store that the worker has to post, the oldest first."""
    rows = session.execute(
        select(
            StockCount.id,
            StockCount.store_id,
            StockCount.number,
            StockCount.posted_by,
            User.username,
        )
        .outerjoin(User, User.id == StockCount.posted_by)
        .where(StockCount.status == "posting")
        .order_by(StockCount.created_at, StockCount.id)
    )
    return [Waiting(*row) for row in rows]


class Posted(NamedTuple):
    products: int
    failed: int
    finished: bool


def post_next(session: Session, clock: Clock, waiting: Waiting) -> Posted:
    """The worker's step: the next CHUNK products of a count, in the name of who posted it. The
    caller commits, and goes on until it is finished."""
    ctx = Ctx(
        session=session,
        clock=clock,
        actor=Actor(waiting.posted_by, waiting.username or "worker", "worker"),
        store_id=waiting.store_id,
    )
    count = _lock_count(ctx, waiting.count_id)
    if count.status != "posting":  # someone else finished it
        return Posted(0, 0, True)
    waiting_now = session.scalar(
        select(func.count()).where(
            StockCountResult.count_id == count.id, StockCountResult.done_at.is_(None)
        )
    )
    if (waiting_now or 0) <= CHUNK:
        # The records of a product that agreed when posting started may have changed since.
        lock_records(ctx, exclusive=True)
        session.execute(_DIFFERENCES, _of_count(count))
    products, failed = _post_some(ctx, count)
    return Posted(products, failed, count.status == "posted")
