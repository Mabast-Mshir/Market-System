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

An entry counts from the moment the goods were counted, which the phone tells by its age. It is
stored as if it had come at once (count_rules.as_of): its place in the ledger and its figures are
those of that moment, whatever has arrived or moved since. The time that the request itself
travels is not known, so what a slow one was overtaken by is taken to be before it: accepted.

Counting is blind: nothing here tells someone without stock_counts.post what the system expects,
errors included. The routes leave it out of what they answer.

Lock order: the count's row (shared by entries, exclusive for everything else), the records of the
store (stock.service.lock_records), the claims in product order, then stock in product order.
Documents take `store_counters` between the records and stock; a count takes it only when it is
started, and then nothing else of these. A product is in one unposted count at
most: `stock_count_claims` has it as its key, so two counts that add it at once meet there.
Setting products to zero locks no stock: one statement reads every balance at one moment, after
the claims are taken, because a count that just gave a claim up has corrected the stock. Products
that arrived or were counted elsewhere since the count began are left out of it. It keeps
out every document and mend while it runs, so that each is clearly before or after the entries.

Products are posted CHUNK a transaction, by the request if there are at most INLINE, else by the
worker. What is to be done is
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
from datetime import datetime, timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID

from sqlalchemy import (
    CursorResult,
    and_,
    except_,
    exists,
    func,
    insert,
    intersect,
    literal,
    or_,
    select,
    text,
    tuple_,
    union,
    update,
)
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
from supermarket.core.ids import uuid7, uuid7_ago
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.stock.count_models import (
    StockCount,
    StockCountClaim,
    StockCountDroppedEntry,
    StockCountEntry,
    StockCountMark,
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
CHUNK = 50  # products corrected in one transaction: a till may wait for all of them
INLINE = 200  # at most this many differing products are posted by the request itself

Reason = Literal["recount", "taken_out", "replaced"]
Scope = Literal["all", "category", "negative", "scanned"]

# Two entries compare what was received up to each of them, so only the moment from which both
# sums start must be the same. A movement may have been timed before it waited for the stock.
_MARGIN = timedelta(days=1)
# The same for what moved since a late entry was counted: no movement waits this long.
_WAIT = timedelta(hours=1)
# An older entry is refused: too much has happened for it to be worth anything.
MAX_AGE = timedelta(hours=12)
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
        start_position=uuid7(),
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
    listed = None
    if scope == "negative":
        listed = select(literal(count_id), StockBalance.product_id).where(
            StockBalance.store_id == store_id, StockBalance.quantity < 0
        )
    elif category_id is not None:
        listed = select(literal(count_id), Product.id).where(in_category(category_id))
    if listed is not None:
        # In id order, like everything written for many products: that is how their keys are locked.
        listed = listed.order_by(listed.selected_columns[1])
        session.execute(insert(StockCountProduct).from_select(["count_id", "product_id"], listed))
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

# What moved since a late entry was counted, to be taken off today's figures (count_rules.as_of).
# What another count corrected stays: it mended an error that this entry found too. But where a
# count gave way for a corrected document, the two cancel out, so both are taken off.
_SINCE = text(
    f"""
    SELECT CAST(coalesce(sum(m.quantity_delta) FILTER (WHERE NOT (
               m.movement_type IN ('count_correction', 'opening_balance')
               AND m.reference_type IS NOT DISTINCT FROM 'stock_count'
               AND NOT EXISTS (SELECT FROM stock_count_offsets o WHERE o.movement_id = m.id)
           )), 0) AS bigint) AS balance,
           CAST(coalesce(sum(m.quantity_delta) FILTER (WHERE m.movement_type IN {_ARRIVALS}), 0)
               AS bigint) AS received
    FROM stock_movements m
    WHERE m.store_id = :store_id AND m.product_id = :product_id AND m.occurred_at >= :moment
      AND m.id > :place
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


# Corrections made between two places in the ledger, on documents that were posted before the
# first. (The void of a supplier return is one too: the goods never left.)
_CORRECTED = text(
    f"""
    SELECT CAST(coalesce(sum(c.quantity_delta), 0) AS bigint) FROM stock_movements c
    WHERE c.store_id = :store_id AND c.product_id = :product_id AND c.occurred_at >= :since
      AND c.movement_type = 'receipt_correction' AND c.id > :place AND c.id < :until
      AND NOT {_posted_after(":place")}
    """
)


class _Moment(NamedTuple):
    """When an entry was counted: its place in the ledger, and, if it arrived late, from when on
    movements can be after it."""

    place: UUID
    since: datetime | None


def _figures(
    session: Session, count: StockCount, product_id: UUID, balance: int, at: _Moment
) -> tuple[int, int]:
    """`balance` and `received` of an entry (count_rules), from the balance of now. The product's
    stock is locked."""
    where = {
        "store_id": count.store_id,
        "product_id": product_id,
        "since": count.created_at - _MARGIN,
    }
    received = session.scalar(_RECEIVED, where) + session.scalar(text(_OFFSETS), where)
    if at.since is None:
        return balance, received
    after = where | {"moment": at.since, "place": at.place}
    later = session.execute(_SINCE, after).one()
    offset = session.scalar(text(f"{_OFFSETS} AND o.movement_id > :place"), after)
    return balance - later.balance, received - later.received - offset


def _corrected(session: Session, count: StockCount, product_id: UUID, shelf: UUID) -> int:
    """`corrected` of the shelf entry at this place (count_rules.corrected_between)."""
    stockroom = session.scalar(
        select(StockCountEntry.ledger_position)
        .where(
            *_of_product(count, product_id),
            StockCountEntry.area == "stockroom",
            StockCountEntry.ledger_position < shelf,
        )
        .order_by(StockCountEntry.ledger_position.desc())
        .limit(1)
    )
    if stockroom is None:
        return 0
    where = {
        "store_id": count.store_id,
        "product_id": product_id,
        "since": count.created_at - _MARGIN,
        "place": stockroom,
        "until": shelf,
    }
    offset = f"{_OFFSETS} AND o.movement_id > :place AND o.movement_id < :until"
    return session.scalar(_CORRECTED, where) + session.scalar(text(offset), where)


def _let_in(ctx: Ctx, count: StockCount, entry: StockCountEntry) -> None:
    """What a late entry changes for those that were counted after it and came before it."""
    later = ctx.session.scalars(
        select(StockCountEntry).where(
            *_of_product(count, entry.product_id),
            StockCountEntry.ledger_position > entry.ledger_position,
        )
    ).all()
    for other in later:
        if other.not_found:  # it was found
            other.replaced_by = ctx.actor.user_id
            other.replaced_at = ctx.clock.now()
        elif entry.area == "stockroom" and other.area == "shelf":
            other.corrected_at_entry = _corrected(
                ctx.session, count, entry.product_id, other.ledger_position
            )
    ctx.session.flush()


def _not_used(reason: str, at: datetime, number: str | None = None) -> Conflict:
    """An entry that something later has made void: why, when, and by which other count."""
    return Conflict(
        "The product was counted again, or taken out, after this was counted",
        code="entry_replaced",
        details={"reason": reason, "at": at.isoformat(), "number": number},
    )


def _refuse_void(
    session: Session,
    count: StockCount,
    product_id: UUID,
    area: Area,
    place: UUID,
    after: Collection[UUID],
) -> None:
    """Refuse a late entry if, since it was counted, the product was to be counted again, was
    taken out, was replaced in this area, or was counted by a count that is posted by now. Not if
    its phone says that it was counted `after` the entry that replaced."""
    mark = StockCountMark
    found = session.scalar(
        select(mark)
        .where(
            mark.count_id == count.id,
            mark.product_id == product_id,
            or_(mark.area.is_(None), mark.area == area),
            mark.ledger_position > place,
            or_(mark.entry_id.is_(None), mark.entry_id.not_in(after)),
        )
        .order_by(mark.ledger_position.desc())
        .limit(1)
    )
    if found is not None:
        raise _not_used(found.reason, found.happened_at)
    other = session.execute(
        select(StockCount.number, StockCountEntry.counted_at)
        .join(StockCount, StockCount.id == StockCountEntry.count_id)
        .where(
            StockCountEntry.product_id == product_id,
            _LIVE,
            StockCountEntry.ledger_position > place,
            StockCount.store_id == count.store_id,
            StockCount.status == "posted",
        )
        .order_by(StockCountEntry.ledger_position.desc())
        .limit(1)
    ).one_or_none()
    if other is not None:
        raise _not_used("other_count", other.counted_at, other.number)


def _mark(
    ctx: Ctx,
    count: StockCount,
    product_id: UUID,
    reason: Reason,
    entry: StockCountEntry | None = None,
) -> None:
    """From now on, or from `entry`, which replaced the others of its area."""
    ctx.session.add(
        StockCountMark(
            count_id=count.id,
            product_id=product_id,
            area=entry.area if entry else None,
            reason=reason,
            ledger_position=entry.ledger_position if entry else uuid7(),
            happened_at=entry.counted_at if entry else ctx.clock.now(),
            entry_id=entry.id if entry else None,
            made_by=ctx.actor.user_id,
        )
    )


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
        raise _not_used(dropped.reason, dropped.dropped_at)
    return None


def _in_scope(session: Session, count: StockCount, product_id: UUID) -> bool:
    if count.category_id is not None:
        claim = session.get(StockCountClaim, (count.store_id, product_id), populate_existing=True)
        if claim is not None and claim.count_id == count.id:
            return True  # it was counted before it left the category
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


def _of_product(count: StockCount, product_id: UUID):
    return (
        StockCountEntry.count_id == count.id,
        StockCountEntry.product_id == product_id,
        _LIVE,
    )


def _drop_unseen(
    ctx: Ctx,
    count: StockCount,
    product_id: UUID,
    entry_ids: Collection[UUID],
    reason: Reason,
    now: datetime,
) -> None:
    """Entries that have not arrived yet are refused when they do."""
    try:
        with ctx.session.begin_nested():
            ctx.session.add_all(
                StockCountDroppedEntry(
                    entry_id=entry_id,
                    count_id=count.id,
                    product_id=product_id,
                    reason=reason,
                    dropped_by=ctx.actor.user_id,
                    dropped_at=now,
                )
                for entry_id in entry_ids
            )
    except IntegrityError as exc:
        # The count is locked, or the product is, so the twin of the id belongs to another one.
        if catalogue.constraint_name(exc) != "stock_count_dropped_entries_pkey":
            raise
        raise _entry_id_used() from exc


class _Named(NamedTuple):
    live: list[StockCountEntry]  # those that count
    unseen: set[UUID]  # ids that never arrived


def _named(
    ctx: Ctx, count: StockCount, product_id: UUID, entry_ids: set[UUID], area: Area | None = None
) -> _Named:
    """What is known of entries that a client names. Refused if one is of something else."""
    session, dropped_entry = ctx.session, StockCountDroppedEntry
    known = session.scalars(
        select(StockCountEntry)
        .where(StockCountEntry.id.in_(entry_ids))
        .execution_options(populate_existing=True)
    ).all()
    dropped = session.scalars(
        select(dropped_entry).where(dropped_entry.entry_id.in_(entry_ids))
    ).all()
    if any((e.count_id, e.product_id) != (count.id, product_id) for e in (*known, *dropped)) or (
        area is not None and any(e.area != area for e in known)
    ):
        raise _entry_id_used()
    return _Named(
        [e for e in known if e.replaced_at is None],
        entry_ids - {e.id for e in known} - {e.entry_id for e in dropped},
    )


class _Replacing(NamedTuple):
    """The entry that takes the place of others."""

    id: UUID
    area: Area
    place: UUID


def _replace(
    ctx: Ctx,
    count: StockCount,
    product_id: UUID,
    named: _Named,
    entry_ids: set[UUID],
    reason: Reason,
    by: _Replacing | None = None,
) -> list[StockCountEntry]:
    """The product's entries, or those in the area of the entry that replaces them, count no more.
    `entry_ids` are all that the client knows of: refused if someone else added another one; but
    what was counted after the entry that replaces is not its concern, and stays. A zero of the
    review goes too: who counts is not told of it. Returns those that counted until now."""
    others = [
        entry
        for entry in ctx.session.scalars(
            select(StockCountEntry).where(
                *_of_product(count, product_id), StockCountEntry.id.not_in(entry_ids)
            )
        )
        if by is None
        or entry.area == by.area
        and entry.ledger_position < by.place
        and by.id not in (entry.counted_after or ())
    ]
    if any(not entry.not_found for entry in others):
        raise Conflict("Someone added another entry of the product", code="entries_changed")
    now = ctx.clock.now()
    replaced = [*named.live, *others]
    for entry in replaced:
        entry.replaced_by = ctx.actor.user_id
        entry.replaced_at = now
    _drop_unseen(ctx, count, product_id, named.unseen, reason, now)
    return replaced


def add_entry(
    ctx: Ctx,
    count_id: UUID,
    entry_id: UUID,
    *,
    product_id: UUID,
    area: Area,
    quantity: int,
    replaces: Collection[UUID] | None = None,
    after: Collection[UUID] = (),
    age_seconds: float = 0,
) -> StockCountEntry:
    """What someone found of a product, added to its other entries. Sent again, it changes
    nothing and answers the entry as it is now, replaced or not, however old it is by now.

    `age_seconds`: how long ago it was counted, if it was not sent at once. It is refused if the
    product was counted again since. `after`: the entries of the same phone that it is known to
    come after, though they had no answer yet.

    With `replaces` it takes the place of all entries that the product has in that area, named as
    in `recount`, in one step. Those of the other area stay as they were counted."""
    if not 0 <= quantity <= MAX_DELTA:
        raise ValidationFailed("Invalid quantity", code="quantity_invalid")
    session = ctx.session
    # Its age is that at the arrival, not after waiting for the locks.
    arrived, now = uuid7(), ctx.clock.now()
    count = _lock_count(ctx, count_id, shared=True)
    sent = _sent_before(ctx, count, entry_id, product_id, area, quantity)
    if sent is not None:
        return sent
    _require_open(count)
    if age_seconds > MAX_AGE.total_seconds():
        raise ValidationFailed("It was counted too long ago: count it again", code="entry_too_old")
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
    # Asked again: while this waited, another entry may have replaced it.
    sent = _sent_before(ctx, count, entry_id, product_id, area, quantity)
    if sent is not None:
        return sent
    late = age_seconds > 0
    if late:
        began = UUID(int=count.start_position.int + 1)  # nothing was counted before
        counted_at = now - timedelta(seconds=age_seconds)
        at = _Moment(max(uuid7_ago(arrived, age_seconds), began), counted_at - _WAIT)
        counted_at = max(counted_at, count.created_at)
    else:
        at, counted_at = _Moment(uuid7(), None), now
    if late:
        _refuse_void(session, count, product_id, area, at.place, after)
    if replaces is not None:
        ids = set(replaces) - {entry_id}
        named = _named(ctx, count, product_id, ids, area)
        by = _Replacing(entry_id, area, at.place)
        _replace(ctx, count, product_id, named, ids, "replaced", by)
        session.flush()
    then, received = _figures(session, count, product_id, balance, at)
    corrected = _corrected(session, count, product_id, at.place) if area == "shelf" else 0
    entry = StockCountEntry(
        id=entry_id,
        count_id=count.id,
        product_id=product_id,
        area=area,
        quantity=quantity,
        balance_at_entry=then,
        received_at_entry=received,
        corrected_at_entry=corrected,
        ledger_position=at.place,
        waited_seconds=round(age_seconds),
        counted_after=list(after) or None,
        counted_by=ctx.actor.user_id,
        counted_at=counted_at,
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
    if replaces is not None:
        _mark(ctx, count, product_id, "replaced", entry)
    if late:
        _let_in(ctx, count, entry)
    return entry


def recount(ctx: Ctx, count_id: UUID, product_id: UUID, entry_ids: Collection[UUID]) -> None:
    """Replace the product's entries: they count no more, and it can be counted again.

    `entry_ids` are all the entries the client knows of, also those it sent without getting an
    answer: one that arrives later is refused. Refused if someone else added another entry.
    Sent again, it changes nothing, whatever was counted since."""
    ids = set(entry_ids)
    count = _lock_count(ctx, count_id)
    named = _named(ctx, count, product_id, ids)
    if ids and not named.live and not named.unseen:
        return
    _require_open(count)
    catalogue.get_product(ctx.session, product_id)
    _replace(ctx, count, product_id, named, ids, "recount")
    _mark(ctx, count, product_id, "recount")
    # the claim stays: the product is still being counted here


def send_back(ctx: Ctx, count_id: UUID, version: int, product_ids: Collection[UUID]) -> StockCount:
    """The review ends: the count is open again, and nothing that was counted of these products
    counts any more, zeros included. `version` is that of the count when it was reviewed, so the
    reviewer has seen every entry that goes."""
    session, ids = ctx.session, sorted(set(product_ids))
    count = _lock_count(ctx, count_id)
    _require_review(count)
    _refuse_changed(count, version)
    entries = session.scalars(
        select(StockCountEntry).where(
            StockCountEntry.count_id == count.id, StockCountEntry.product_id.in_(ids), _LIVE
        )
    ).all()
    if {entry.product_id for entry in entries} != set(ids):
        raise Conflict("The product is not in this count", code="product_not_in_count")
    now = ctx.clock.now()
    for entry in entries:
        entry.replaced_by = ctx.actor.user_id
        entry.replaced_at = now
    for product_id in ids:
        _mark(ctx, count, product_id, "recount")
    count.status = "open"
    count.version += 1
    session.flush()
    _record(ctx, "send_back", count, {"product_ids": ids})
    return count


def take_out(ctx: Ctx, count_id: UUID, product_id: UUID, entry_ids: Collection[UUID]) -> None:
    """A product that was scanned by mistake is no longer in the count: its entries are replaced
    by nothing, and its claim goes, so that another count can have it.

    `entry_ids` as in `recount`, and refused as there. While the count is open; whoever may post
    it may also do so while reviewing. Sent again, it changes nothing."""
    session, ids = ctx.session, set(entry_ids)
    count = _lock_count(ctx, count_id)
    named = _named(ctx, count, product_id, ids)
    claim = session.get(StockCountClaim, (count.store_id, product_id), populate_existing=True)
    claimed = claim is not None and claim.count_id == count.id
    if not claimed and not named.live and not named.unseen:
        return  # it is not in this count, or no more
    if ids and not named.live and not named.unseen and _has_entry(session, count, product_id):
        return  # it was taken out, and scanned again since
    _refuse_cancelled(count)
    _refuse_posting(count)
    if not (count.status == "review" and Permission.STOCK_COUNTS_POST in ctx.permissions):
        _require_open(count)
    catalogue.get_product(session, product_id)
    gone = _replace(ctx, count, product_id, named, ids, "taken_out")
    _mark(ctx, count, product_id, "taken_out")
    if claimed:
        session.delete(claim)
    count.version += 1
    session.flush()
    _record(
        ctx,
        "take_out",
        count,
        {
            "product_id": product_id,
            "entries": sum(not entry.not_found for entry in gone),
            "counted": sum(entry.quantity for entry in gone),
        },
    )


def _has_entry(session: Session, count: StockCount, product_id: UUID) -> bool:
    """Whether someone counted it, not only the review's zero."""
    return bool(
        session.scalar(
            select(exists().where(*_of_product(count, product_id), ~StockCountEntry.not_found))
        )
    )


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
    """The entries that count, the latest first. The zeros of the review are left out without
    stock_counts.post: one says that the system has stock of the product."""
    count = get_count(ctx, count_id)
    place = StockCountEntry.ledger_position
    stmt = _entries_query().where(StockCountEntry.count_id == count.id, _LIVE)
    if Permission.STOCK_COUNTS_POST not in ctx.permissions:
        stmt = stmt.where(~StockCountEntry.not_found)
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


class ToCount(NamedTuple):
    product: Product
    counted: bool  # by someone: a zero of the review is not told
    again: bool  # it was counted, and has to be counted again


def list_products(
    ctx: Ctx, count_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[ToCount], str | None]:
    """What this count waits for, by SKU: the fixed products of a count of negative stock, counted
    or not, and in every count those to be counted again."""
    count = get_count(ctx, count_id)
    again = Product.id.in_(select(_to_recount(count).subquery().c.product_id))
    asked = again
    if count.scope == "negative":
        fixed = select(StockCountProduct.product_id).where(StockCountProduct.count_id == count.id)
        asked = or_(again, Product.id.in_(fixed))
    counted = _entry_in(count, Product.id, ~StockCountEntry.not_found).is_not(None)
    stmt = select(Product, counted, again).where(asked)
    rows = ctx.session.execute(_by_sku(stmt, cursor, limit)).all()
    items = [ToCount(*row) for row in rows[:limit]]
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
    SELECT product_id, counted, last_at, waited,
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
               max(waited_seconds) AS waited,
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
        SELECT e.product_id, e.counted, e.expected, e.waited,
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
               c.result, c.error, c.waited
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
    late_seconds: int  # how long the entry that came latest had waited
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
            r.waited,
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


def _entry_in(count: StockCount, product_id, *conditions):
    """The id of an entry that the count has of the product, or NULL."""
    return (
        select(StockCountEntry.id)
        .where(
            StockCountEntry.count_id == count.id,
            StockCountEntry.product_id == product_id,
            _LIVE,
            *conditions,
        )
        .limit(1)
        .correlate(Product, StockBalance, StockCountClaim)
        .scalar_subquery()
    )


def _uncounted(count: StockCount):
    """The products in the count's scope that have stock (more or less than 0) and no entry."""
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
    return select(StockBalance.product_id).select_from(StockBalance, Product).where(*conditions)


def _to_recount(count: StockCount):
    """What was counted, and then nothing: it was to be counted again. The count still has it."""
    return select(StockCountClaim.product_id).where(
        StockCountClaim.count_id == count.id,
        _entry_in(count, StockCountClaim.product_id).is_(None),
    )


# Goods that came into the store since the count began, or were found by whoever typed them in:
# who counts may have passed their place. A line of a delivery that was finished since counts even
# if nothing good came, by what was typed: its correction would find the product counted as 0.
_ARRIVED = f"""
    SELECT c.product_id FROM stock_movements c
    WHERE c.store_id = :store_id AND c.occurred_at >= :since AND c.id > :start
      AND (c.movement_type IN ('received', 'customer_return', 'transfer_in')
           OR c.movement_type = 'receipt_correction' AND c.quantity_delta > 0
              AND {_posted_after(":start")}
           OR c.movement_type IN ('count_correction', 'opening_balance') AND c.quantity_delta > 0
              AND c.reference_type IS DISTINCT FROM 'stock_count')
    UNION
    SELECT d.product_id FROM goods_receipts r JOIN goods_receipt_lines d ON d.receipt_id = r.id
    WHERE r.store_id = :store_id AND r.posted_at >= :since AND d.ledger_position > :start
"""


def _with_start(count: StockCount) -> dict[str, Any]:
    return _of_count(count) | {"start": count.start_position}


def _arrived(count: StockCount):
    where = _with_start(count)
    del where["count_id"]
    return select(
        text(_ARRIVED)
        .bindparams(**where)
        .columns(StockBalance.product_id)
        .subquery("arrived")
        .c.product_id
    )


def _claimed_elsewhere(count: StockCount):
    """What another unposted count has, with that count's number."""
    return (
        select(StockCountClaim.product_id, StockCount.number)
        .join(StockCount, StockCount.id == StockCountClaim.count_id)
        .where(StockCountClaim.store_id == count.store_id, StockCount.id != count.id)
    )


def _posted_since(count: StockCount):
    """What a count posted since this one began, the last one last."""
    return (
        select(StockCountEntry.product_id, StockCount.number)
        .join(StockCount, StockCount.id == StockCountEntry.count_id)
        .where(
            StockCount.store_id == count.store_id,
            StockCount.status == "posted",
            StockCount.ledger_position > count.start_position,
            _LIVE,
        )
        .order_by(StockCount.ledger_position)
    )


def _moved_in(count: StockCount):
    """What came into the count's category since it began, new products too."""
    assert count.category_id is not None
    return (
        select(Product.id)
        .where(in_category(count.category_id))
        .except_(select(StockCountProduct.product_id).where(StockCountProduct.count_id == count.id))
    )


def _since(count: StockCount):
    """The products of which something happened since the count began that makes "not counted"
    say nothing about whether they are there."""
    found = [
        _arrived(count),
        _claimed_elsewhere(count).with_only_columns(StockCountClaim.product_id),
        _posted_since(count).with_only_columns(StockCountEntry.product_id).order_by(None),
    ]
    if count.category_id is not None:
        found.append(select(_moved_in(count).subquery().c.id))
    return union(*found)


def _not_found(count: StockCount):
    """The uncounted products that can be taken to be gone. Set operations, because they cost the
    same whatever the database believes about rows that were just written."""
    return except_(_uncounted(count), _since(count))


def _set_aside(count: StockCount):
    """The other uncounted ones: they have to be counted by hand. So does what was to be counted
    again and is not in the scope any more, or was only in it because it was scanned."""
    return union(
        intersect(_uncounted(count), _since(count)), except_(_to_recount(count), _uncounted(count))
    )


def _how_many(ctx: Ctx, products) -> int:
    return ctx.session.scalar(select(func.count()).select_from(products.subquery())) or 0


@dataclass(frozen=True)
class UncountedProduct:
    product: Product
    quantity: int
    unit_cost_micro: int | None  # as in the review


Why = Literal["arrived", "counted", "category", "recount"]


@dataclass(frozen=True)
class SetAsideProduct(UncountedProduct):
    why: Why
    other_count: str | None  # the number of the other count that has it, or had it last


@dataclass(frozen=True)
class UncountedPage[Row]:
    items: list[Row]
    next_cursor: str | None
    not_found: int  # how many products set_to_zero would set, on all pages
    pieces: int  # by how much that changes their stock in all, up or down
    grams: int  # the same of weighed goods
    set_aside: int  # how many it leaves out


def _uncounted_page(
    ctx: Ctx, count_id: UUID, group, cursor: str | None, limit: int
) -> tuple[StockCount, UncountedPage[UncountedProduct]]:
    count = get_count(ctx, count_id)
    _refuse_cancelled(count)
    _refuse_posting(count)
    # Compiling these statements takes PostgreSQL longer than running them.
    ctx.session.execute(text("SET LOCAL jit = off"))
    listed = group(count).subquery()
    stmt = (
        select(Product, StockBalance.quantity, StockBalance.avg_cost_micro)
        .join(listed, listed.c.product_id == Product.id)
        .join(
            StockBalance,
            and_(StockBalance.product_id == Product.id, StockBalance.store_id == count.store_id),
        )
    )
    rows = ctx.session.execute(_by_sku(stmt, cursor, limit)).all()
    unknown = [r.Product.id for r in rows[:limit] if r.avg_cost_micro is None]
    offers = suppliers.preferred_costs(ctx.session, unknown) if unknown else {}
    items = [
        UncountedProduct(
            r.Product,
            r.quantity,
            offers.get(r.Product.id) if r.avg_cost_micro is None else r.avg_cost_micro,
        )
        for r in rows[:limit]
    ]
    zeros = _not_found(count).subquery()
    amount = func.sum(func.abs(StockBalance.quantity))
    not_found, pieces, grams = ctx.session.execute(
        select(
            func.count(),
            func.coalesce(amount.filter(Product.unit_type == "each"), 0),
            func.coalesce(amount.filter(Product.unit_type == "weight"), 0),
        )
        .select_from(zeros)
        .join(Product, Product.id == zeros.c.product_id)
        .join(
            StockBalance,
            and_(StockBalance.product_id == Product.id, StockBalance.store_id == count.store_id),
        )
    ).one()
    return count, UncountedPage(
        items,
        catalogue._encode_cursor(items[-1].product) if len(rows) > limit else None,
        not_found,
        int(pieces),
        int(grams),
        _how_many(ctx, _set_aside(count)),
    )


def list_uncounted(
    ctx: Ctx, count_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> UncountedPage[UncountedProduct]:
    """What is in scope, has stock and was not counted, by SKU, as it is now: what set_to_zero
    sets. Once posting starts, what was left out can no longer be told."""
    return _uncounted_page(ctx, count_id, _not_found, cursor, limit)[1]


def list_set_aside(
    ctx: Ctx, count_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> UncountedPage[SetAsideProduct]:
    """What was not counted either, but arrived or was counted since the count began, came into its
    category, or was to be counted again."""
    count, page = _uncounted_page(ctx, count_id, _set_aside, cursor, limit)
    ids = [item.product.id for item in page.items]
    arrived = _arrived(count).subquery()
    came = set(
        ctx.session.scalars(select(arrived.c.product_id).where(arrived.c.product_id.in_(ids)))
    )
    others: dict[UUID, str] = {}
    for query, product_id in (
        (_posted_since(count), StockCountEntry.product_id),
        (_claimed_elsewhere(count), StockCountClaim.product_id),
    ):
        others |= dict(ctx.session.execute(query.where(product_id.in_(ids))).all())

    recount = set(
        ctx.session.scalars(
            _to_recount(count)
            .where(StockCountClaim.product_id.in_(ids))
            .except_(_uncounted(count).where(StockBalance.product_id.in_(ids)))
        )
    )

    def why(product_id: UUID) -> Why:
        if product_id in recount:
            return "recount"
        if product_id in others:
            return "counted"
        return "arrived" if product_id in came else "category"

    items = [
        SetAsideProduct(
            item.product,
            item.quantity,
            item.unit_cost_micro,
            why(item.product.id),
            others.get(item.product.id),
        )
        for item in page.items
    ]
    return UncountedPage(
        items, page.next_cursor, page.not_found, page.pieces, page.grams, page.set_aside
    )


def _zero_entries(count: StockCount, user_id: UUID | None, now: datetime):
    """A zero for every product that is claimed and can still be taken to be gone. That is asked
    again: while the claims were taken, a till may have taken a product back."""
    claimed = select(StockCountClaim.product_id).where(StockCountClaim.count_id == count.id)
    found = intersect(claimed, _not_found(count)).subquery()
    received = text(
        f"""(
            SELECT coalesce(sum(m.quantity_delta), 0) FROM stock_movements m
            WHERE m.store_id = :store_id AND m.product_id = found.product_id
              AND m.occurred_at >= :since AND m.movement_type IN {_ARRIVALS}
        ) + (
            SELECT coalesce(sum(o.quantity), 0) FROM stock_count_offsets o
            WHERE o.store_id = :store_id AND o.product_id = found.product_id
        )"""
    ).bindparams(store_id=count.store_id, since=count.created_at - _MARGIN)
    found = found.alias("found")
    values = {
        "id": func.uuidv7(),
        "count_id": literal(count.id),
        "product_id": found.c.product_id,
        "area": literal("shelf"),
        "quantity": literal(0),
        "not_found": literal(True),
        "balance_at_entry": StockBalance.quantity,
        "received_at_entry": received,
        "corrected_at_entry": literal(0),
        "ledger_position": literal(uuid7()),
        "waited_seconds": literal(0),
        "counted_by": literal(user_id, StockCountEntry.counted_by.type),
        "counted_at": literal(now, StockCountEntry.counted_at.type),
    }
    return insert(StockCountEntry).from_select(
        list(values),
        select(*values.values())
        .join_from(
            found,
            StockBalance,
            and_(
                StockBalance.product_id == found.c.product_id,
                StockBalance.store_id == count.store_id,
            ),
        )
        .order_by(found.c.product_id),
        include_defaults=False,
    )


# Claims just taken that led to no entry. Those of products that are being recounted stay.
# Worked out once, before the claims are looked at: the database takes rows that were just written
# to be few, and would work it out again for every claim.
_UNUSED_CLAIMS = text(
    """
    WITH unused AS MATERIALIZED (
        SELECT product_id FROM stock_count_claims WHERE count_id = :count_id
        EXCEPT
        SELECT product_id FROM stock_count_entries WHERE count_id = :count_id
    )
    DELETE FROM stock_count_claims c USING unused u
    WHERE c.count_id = :count_id AND c.product_id = u.product_id
    """
)


def _rows(result) -> int:
    assert isinstance(result, CursorResult)
    return result.rowcount


def _refuse_changed(count: StockCount, version: int) -> None:
    if count.version != version:
        raise Conflict("The count was changed since you reviewed it", code="count_changed")


def set_to_zero(ctx: Ctx, count_id: UUID, version: int) -> tuple[StockCount, int, int]:
    """Not found: count 0 of every product in scope that was not counted, except those that
    arrived or were counted elsewhere since the count began. `version` is that of the count when
    it was reviewed. Returns how many entries that made, and how many products it left out."""
    session = ctx.session
    count = _lock_count(ctx, count_id)
    _require_review(count)
    _refuse_changed(count, version)
    lock_records(ctx, exclusive=True)
    chosen = _not_found(count).subquery()
    session.execute(
        upsert(StockCountClaim)
        .from_select(
            ["store_id", "product_id", "count_id"],
            # two counts take them in one order
            select(literal(count.store_id), chosen.c.product_id, literal(count.id)).order_by(
                chosen.c.product_id
            ),
        )
        .on_conflict_do_nothing()
    )
    zeroed = _rows(
        session.execute(
            _zero_entries(count, ctx.actor.user_id, ctx.clock.now()),
            execution_options={"preserve_rowcount": True},
        )
    )
    # Always: a product that was to be counted again had its claim already, so there can be as many
    # zeros as new claims and still one claim that led to nothing.
    session.execute(_UNUSED_CLAIMS, {"count_id": count.id})
    left_out = _how_many(ctx, _set_aside(count))
    if zeroed:
        count.version += 1
        session.flush()
        _record(ctx, "set_to_zero", count, {"products": zeroed, "set_aside": left_out})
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
    ORDER BY e.product_id
    ON CONFLICT DO NOTHING
    """
)

_THESE = "AND product_id = ANY(:product_ids)"
_CHANGED_NOW = text(
    f"""
    {_with_mends(_COUNTED.replace("GROUP BY", f"{_THESE} GROUP BY"), _THESE)}
    SELECT product_id, quantity FROM mended
    """
)


def _give_up_claims(ctx: Ctx, count: StockCount) -> None:
    ctx.session.execute(
        StockCountClaim.__table__.delete().where(StockCountClaim.count_id == count.id)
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


def start_posting(ctx: Ctx, count_id: UUID, version: int) -> tuple[StockCount, int | None]:
    """Write down what is to be corrected. `version` is that of the count when it was reviewed.
    Returns the count, and how many products that is; a count that is being posted already, or
    is, is returned as it is, with None."""
    count = _lock_count(ctx, count_id)
    if count.status in ("posting", "posted"):
        return count, None
    _require_review(count)
    _refuse_changed(count, version)
    different = _rows(ctx.session.execute(_DIFFERENCES, _of_count(count)))
    count.status = "posting"
    count.posted_by = ctx.actor.user_id
    ctx.session.flush()
    if different > INLINE:
        _record(ctx, "post_started", count, {"different": different})
    return count, different


def post_count(ctx: Ctx, count_id: UUID, version: int) -> StockCount:
    """Correct the stock: here if at most INLINE products differ, else the worker does it. This
    commits, first the start and then every CHUNK products, so that no till waits for more than
    those. If it is interrupted, the worker goes on where it stopped."""
    count, different = start_posting(ctx, count_id, version)
    if different is not None and different <= INLINE:
        ctx.session.commit()
        while not post_some(ctx, count_id).finished:
            ctx.session.commit()
    return get_count(ctx, count_id)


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
    if last:
        _give_up_claims(ctx, count)
    # From here on the tills wait for these products, and nobody mends their records. What was
    # mended is read by a later statement, so it has what the locks waited for.
    stock = lock_stock(ctx, product_ids)
    these = _of_count(count) | {"product_ids": product_ids}
    changed = {row.product_id: row.quantity for row in session.execute(_CHANGED_NOW, these)}
    done = []
    for product_id, found in waiting:
        records_changed = changed.get(product_id, 0)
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
                    ctx, count, product_id, stock[product_id], difference, costs.get(product_id)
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
        _close(ctx, count)
    session.flush()
    return len(done), sum(outcome["error"] is not None for outcome in done)


def _close(ctx: Ctx, count: StockCount) -> None:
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
    products, not_found = ctx.session.execute(
        select(
            func.count(StockCountEntry.product_id.distinct()),
            func.count().filter(StockCountEntry.not_found),
        ).where(StockCountEntry.count_id == count.id, _LIVE)
    ).one()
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


def post_some(ctx: Ctx, count_id: UUID) -> Posted:
    """The next CHUNK products of a count. The caller commits, and goes on until it is
    finished."""
    count = _lock_count(ctx, count_id)
    if count.status != "posting":  # someone else finished it
        return Posted(0, 0, True)
    waiting = ctx.session.scalar(
        select(func.count()).where(
            StockCountResult.count_id == count.id, StockCountResult.done_at.is_(None)
        )
    )
    if (waiting or 0) <= CHUNK:
        # It may be closed now. The records of a product that agreed when posting started may
        # have changed since.
        lock_records(ctx, exclusive=True)
        ctx.session.execute(_DIFFERENCES, _of_count(count))
    products, failed = _post_some(ctx, count)
    return Posted(products, failed, count.status == "posted")


def post_next(session: Session, clock: Clock, waiting: Waiting) -> Posted:
    """The worker's step: `post_some`, in the name of who posted the count."""
    ctx = Ctx(
        session=session,
        clock=clock,
        actor=Actor(waiting.posted_by, waiting.username or "worker", "worker"),
        store_id=waiting.store_id,
    )
    return post_some(ctx, waiting.count_id)
