import base64
import binascii
import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    and_,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.auth.permissions import Permission
from supermarket.catalogue.models import Category, Product
from supermarket.catalogue.service import (
    MAX_PAGE,
    Page,
    _decode_cursor,
    _escape_like,
    constraint_name,
    get_product,
)
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.stock.batches import (
    Cause,
    Delivered,
    NewBatch,
    batch_short,
    chosen_batch,
    correct_batch,
    draw_down,
    held_in_batches,
    open_batch,
    put_back,
)
from supermarket.stock.costing import average_after_receipt
from supermarket.stock.count_models import (
    StockCount,
    StockCountClaim,
    StockCountOffset,
    StockCountProduct,
)
from supermarket.stock.models import StockAdjustmentKey, StockBalance, StockBatch, StockMovement
from supermarket.stock.rules import ADJUSTMENT_PERMISSIONS, MovementType, validate_delta
from supermarket.stores.models import Store

MAX_REASON = 500
ADJUSTMENT_KEY = "stock_adjustment_keys_pkey"


@dataclass(frozen=True)
class BalanceRow:
    product_id: UUID
    sku: str
    name: str
    unit_type: str
    quantity: int
    avg_cost_micro: int | None


@dataclass(frozen=True)
class ExpiringRow:
    batch_id: UUID
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: str
    lot_code: str | None
    expiry_date: date
    quantity_remaining: int
    avg_cost_micro: int | None


@dataclass(frozen=True)
class UndatedRow:
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: str
    quantity: int  # of the stock, what no open batch holds
    avg_cost_micro: int | None


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def _clean_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    if "\x00" in reason or len(reason) > MAX_REASON:
        raise ValidationFailed(
            f"Reason must be at most {MAX_REASON} characters, without NUL", code="invalid_reason"
        )
    return reason


def required_reason(reason: str | None) -> str:
    cleaned = (_clean_reason(reason) or "").strip()
    if not cleaned:
        raise ValidationFailed("A reason is required", code="reason_required")
    return cleaned


def _check_delta(movement_type: MovementType, quantity_delta: int) -> None:
    try:
        validate_delta(movement_type, quantity_delta)
    except ValueError as exc:
        raise ValidationFailed(str(exc), code="invalid_delta") from exc


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_PAGE:
        raise ValidationFailed(f"limit must be between 1 and {MAX_PAGE}", code="invalid_limit")


# ---- recording --------------------------------------------------------------------------


# One statement: the product FOR SHARE, then its balance row FOR UPDATE (locks are taken in
# the order of the clauses). It finds nothing when either row is missing.
_LOCK_PRODUCT_AND_BALANCE = text(
    """
    SELECT b.quantity, b.avg_cost_micro
    FROM products p
    JOIN stock_balances b ON b.product_id = p.id AND b.store_id = :store_id
    WHERE p.id = :product_id
    FOR SHARE OF p
    FOR UPDATE OF b
    """
)


def _lock_balance(
    session: Session, store_id: UUID, product_id: UUID, now: datetime
) -> tuple[int, int | None]:
    """Lock the product and its balance row, creating the row at 0 if it is missing; returns
    the quantity and the average cost.

    FOR SHARE on the product: a concurrent unit-type change (which locks the row FOR UPDATE and
    then looks for movements) waits for this transaction, or this one waits for it.
    """
    row = session.execute(
        _LOCK_PRODUCT_AND_BALANCE, {"store_id": store_id, "product_id": product_id}
    ).one_or_none()
    if row is None:
        # The product's first movement in this store, or no such product.
        found = session.scalar(
            select(Product.id).where(Product.id == product_id).with_for_update(read=True)
        )
        if found is None:
            raise NotFound("Product not found")
        # The no-op update locks and returns the row if another transaction creates it first.
        row = session.execute(
            insert(StockBalance)
            .values(store_id=store_id, product_id=product_id, quantity=0, updated_at=now)
            .on_conflict_do_update(
                index_elements=[StockBalance.store_id, StockBalance.product_id],
                set_={"quantity": StockBalance.quantity},
            )
            .returning(StockBalance.quantity, StockBalance.avg_cost_micro)
        ).one()
    return row.quantity, row.avg_cost_micro


def lock_records(ctx: Ctx, *, exclusive: bool = False) -> None:
    """Taken, shared, by everything that posts, corrects or voids a document that moves stock, or
    corrects the stock by hand, before it locks any stock; exclusive by a stock count that sets
    many products to zero, so that none of these happens while it reads the stock. Tills do not
    take it."""
    how = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    ctx.session.execute(
        text(f"SELECT {how}(hashtextextended(:key, 0))"), {"key": f"stock-records:{ctx.store_id}"}
    )


class StockNow(NamedTuple):
    quantity: int
    average: int | None


def lock_stock(ctx: Ctx, product_ids: Collection[UUID]) -> dict[UUID, StockNow]:
    """Lock the stock of these products, in product order, and return how much there is and its
    average cost: for a document that needs to know before anything moves."""
    store_id, now = _store_id(ctx), ctx.clock.now()
    return {
        product_id: StockNow(*_lock_balance(ctx.session, store_id, product_id, now))
        for product_id in sorted(set(product_ids))
    }


def _append(
    ctx: Ctx,
    *,
    product_id: UUID,
    movement_type: MovementType,
    quantity_delta: int,
    unit_cost_micro: int | None,
    reason: str | None,
    reference: tuple[str, UUID] | None,
    occurred_at: datetime,
) -> StockMovement:
    movement = StockMovement(
        id=uuid7(),
        occurred_at=occurred_at,
        store_id=_store_id(ctx),
        product_id=product_id,
        movement_type=movement_type.value,
        quantity_delta=quantity_delta,
        reason=reason,
        reference_type=reference[0] if reference else None,
        reference_id=reference[1] if reference else None,
        created_by=ctx.actor.user_id,
        unit_cost_micro=unit_cost_micro,
    )
    ctx.session.add(movement)
    ctx.session.flush()
    return movement


def _set_balance(
    ctx: Ctx, product_id: UUID, quantity: int, average: int | None, now: datetime
) -> bool:
    """Returns whether the product has open batches. That is asked here, not in the statement
    that takes the lock: that one may have waited, and then still sees the batches as they were
    before."""
    store_id = _store_id(ctx)
    return bool(
        ctx.session.scalar(
            update(StockBalance)
            .where(StockBalance.store_id == store_id, StockBalance.product_id == product_id)
            .values(quantity=quantity, avg_cost_micro=average, updated_at=now)
            .returning(
                exists().where(
                    StockBatch.store_id == store_id,
                    StockBatch.product_id == product_id,
                    StockBatch.quantity_remaining > 0,
                )
            )
        )
    )


_COUNTED = (MovementType.COUNT_CORRECTION, MovementType.OPENING_BALANCE)

# In Session.info: the last movement this session recorded, and its transaction.
_LAST_MOVEMENT = "stock.last_movement"


def _check_wasted_return(
    ctx: Ctx, returned: StockMovement, product_id: UUID, movement_type: MovementType, delta: int
) -> None:
    """ValueError unless the movement throws away exactly what `returned`, the movement recorded
    just before it in this transaction, brought back. The two then cancel out while the balance
    row stays locked, so leaving the batches alone cannot make them exceed the stock; with
    anything in between, or a second use, it could."""
    last, transaction = ctx.session.info.get(_LAST_MOVEMENT, (None, None))
    if not (
        movement_type == MovementType.DAMAGED
        and returned is last
        and transaction is ctx.session.get_transaction()
        and returned in ctx.session  # not rolled back with a savepoint
        and returned.movement_type == MovementType.CUSTOMER_RETURN.value
        and (returned.store_id, returned.product_id) == (ctx.store_id, product_id)
        and returned.quantity_delta == -delta
    ):
        raise ValueError(
            "wasted_return is only accepted for damaging all of a customer return recorded just "
            "before in the same transaction"
        )


def record_movement(
    ctx: Ctx,
    *,
    product_id: UUID,
    movement_type: MovementType,
    quantity_delta: int,
    reason: str | None,
    reference: tuple[str, UUID] | None = None,
    unit_cost_micro: int | None = None,
    new_batch: NewBatch | None = None,
    batch_id: UUID | None = None,
    wasted_return: StockMovement | None = None,
    batches_back: Mapping[UUID, int] | None = None,
    gives_way: bool = False,
    undated: bool = False,
    cost_if_unknown: int | None = None,
    occurred_at: datetime | None = None,
) -> StockMovement:
    """Append a ledger row and move the balance, in the caller's transaction.

    The balance row is locked before anything is computed, so concurrent callers never lose an
    update to the quantity or the average cost. `unit_cost_micro` is what a delivery cost, or what
    the goods of an undone movement were recorded at (None: unknown); every other movement is
    stamped with the average. Only a delivery changes the average (and `correct_receipt`), but
    `cost_if_unknown`, for a stock count, becomes the average where there is none yet.

    `new_batch` is the batch a delivery opens. Stock going out is drawn from the batch
    `batch_id` names, then from the open batches by earliest expiry; one that is empty, or not
    of this store and product, is passed over, since a batch never blocks a sale. Stock coming
    in without a batch has no known batch.

    `wasted_return` is the customer return whose goods this `damaged` movement throws away at
    once: they are the returned units themselves, so nothing is drawn from the batches.

    `batches_back` is what an undone movement drew from each batch; only for the movement that
    brings those goods back: a `receipt_correction`, or a `count_correction` that gives way.

    `gives_way`: a stock count's correction is taken back by this one (purchasing/counted.py). It
    is recorded at the `unit_cost_micro` of that one. Goods going out leave the stock with no
    known batch, which is where the count had put them, and the batches only what that does not
    cover.

    `undated`: goods with no known date go out. They leave the stock with no known batch, and the
    batches only what that does not cover.

    `occurred_at` is the moment of the document the movement belongs to; left out, it is now.
    """
    received = movement_type == MovementType.RECEIVED
    corrects = movement_type == MovementType.RECEIPT_CORRECTION
    if gives_way and movement_type != MovementType.COUNT_CORRECTION:
        raise ValueError(f"gives_way is not accepted for {movement_type.value}")
    given_cost = received or corrects or gives_way
    if unit_cost_micro is not None and not given_cost:
        raise ValueError(f"unit_cost_micro is not accepted for {movement_type.value}")
    if cost_if_unknown is not None and movement_type not in _COUNTED:
        raise ValueError(f"cost_if_unknown is not accepted for {movement_type.value}")
    if new_batch is not None and not received:
        raise ValueError(f"new_batch is not accepted for {movement_type.value}")
    if batches_back and not (
        (corrects or gives_way) and sum(batches_back.values()) <= quantity_delta
    ):
        raise ValueError("batches_back is only accepted for goods brought back by a correction")
    if batch_id is not None and quantity_delta > 0:
        raise ValueError("batch_id is only accepted for stock going out")
    if wasted_return is not None:
        if batch_id is not None:
            raise ValueError("wasted_return draws from no batch: batch_id is not accepted")
        _check_wasted_return(ctx, wasted_return, product_id, movement_type, quantity_delta)
    store_id = _store_id(ctx)
    _check_delta(movement_type, quantity_delta)
    reason = _clean_reason(reason)
    now = occurred_at or ctx.clock.now()
    quantity, average = _lock_balance(ctx.session, store_id, product_id, now)
    if average is None:
        average = cost_if_unknown
    movement = _append(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        unit_cost_micro=unit_cost_micro if given_cost else average,
        reason=reason,
        reference=reference,
        occurred_at=now,
    )
    if received:
        average = average_after_receipt(quantity, average, quantity_delta, unit_cost_micro)
    balance = quantity + quantity_delta
    has_open_batches = _set_balance(ctx, product_id, balance, average, now)
    if new_batch is not None:
        open_batch(ctx.session, movement, new_batch, quantity)
    elif quantity_delta < 0 and has_open_batches and wasted_return is None:
        spare = balance if gives_way or undated else None
        draw_down(ctx.session, movement, batch_id, spare)
    elif batches_back:
        put_back(ctx.session, movement, batches_back, balance)
    ctx.session.info[_LAST_MOVEMENT] = (movement, ctx.session.get_transaction())
    return movement


@dataclass(frozen=True)
class CorrectedReceipt:
    movement_id: UUID | None  # none when the quantity stays: no stock moved
    batch_id: UUID | None  # the delivery's batch from now on
    average_before: int | None
    average_after: int | None


def correct_receipt(
    ctx: Ctx,
    *,
    product_id: UUID,
    old: Delivered,
    new: Delivered,
    batch_id: UUID | None,
    average: int | None,
    delivered_at: datetime,
    correction_id: UUID,
    reason: str,
    reference: tuple[str, UUID],
    occurred_at: datetime,
) -> CorrectedReceipt:
    """Make stock, average cost and batches say `new` instead of `old` for one line of a posted
    delivery: one `receipt_correction` movement for the difference in quantity, if there is one.
    `batch_id` is the batch the line has now, `correction_id` the document of the correction.
    `average` is the average cost from now on; the caller works it out from the product's history
    after `lock_stock`. All of it under the lock of the balance row, like `record_movement`."""
    store_id = _store_id(ctx)
    quantity, before = _lock_balance(ctx.session, store_id, product_id, occurred_at)
    delta = new.quantity - old.quantity
    movement = None
    if delta:
        movement = _append(
            ctx,
            product_id=product_id,
            movement_type=MovementType.RECEIPT_CORRECTION,
            quantity_delta=delta,
            unit_cost_micro=new.unit_cost_micro,
            reason=reason,
            reference=reference,
            occurred_at=occurred_at,
        )
    balance = quantity + delta
    if (balance, average) != (quantity, before):
        _set_balance(ctx, product_id, balance, average, occurred_at)
    corrected = correct_batch(
        ctx.session,
        store_id,
        product_id,
        old,
        new,
        batch_id,
        delivered_at=delivered_at,
        balance=balance,
        cause=Cause(occurred_at, movement.id)
        if movement
        else Cause(occurred_at, None, correction_id),
    )
    ctx.session.info.pop(_LAST_MOVEMENT, None)  # a wasted return no longer directly follows
    return CorrectedReceipt(movement.id if movement else None, corrected, before, average)


def _adjusted(ctx: Ctx, key: UUID, body_hash: str) -> StockMovement | None:
    """The movement an adjustment with this key already made, if there is one."""
    stored = ctx.session.scalar(
        select(StockAdjustmentKey)
        .where(StockAdjustmentKey.key == key)
        .execution_options(populate_existing=True)
    )
    if stored is None:
        return None
    if stored.body_hash != body_hash:
        raise Conflict("This key was used for another adjustment", code="idempotency_conflict")
    return ctx.session.scalars(
        select(StockMovement).where(StockMovement.id == stored.movement_id)
    ).one()


def adjust_stock(
    ctx: Ctx,
    *,
    product_id: UUID,
    movement_type: MovementType,
    quantity_delta: int,
    reason: str,
    idempotency_key: UUID,
    batch_id: UUID | None = None,
    undated: bool = False,
) -> tuple[StockMovement, bool]:
    """Record waste or a correction by hand. All of what `batch_id` names comes out of that
    batch, or the adjustment is refused; with `undated`, out of the stock that no batch holds. How
    much that is, is not told while the product is counted, as in the stock list. Returns the
    movement, and whether this request made it: a retry with the same key gets the one made the
    first time, and False."""
    required = ADJUSTMENT_PERMISSIONS.get(movement_type)
    if required is None:
        raise ValidationFailed(
            f"{movement_type.value} cannot be recorded by hand", code="not_adjustable"
        )
    if required not in ctx.permissions:
        raise PermissionDenied("Permission denied", details={"missing": [str(required)]})
    cleaned = required_reason(reason)
    _check_delta(movement_type, quantity_delta)
    if (batch_id is not None or undated) and quantity_delta > 0:
        raise ValidationFailed("Stock coming in has no known batch", code="batch_not_accepted")
    if batch_id is not None and undated:
        raise ValidationFailed("Goods of a batch have a date", code="batch_not_accepted")
    store_id = _store_id(ctx)
    body = [store_id, product_id, movement_type, quantity_delta, cleaned, batch_id]
    if undated:
        body.append("undated")
    body_hash = hashlib.sha256(json.dumps(body, default=str).encode()).hexdigest()
    early = _adjusted(ctx, idempotency_key, body_hash)
    if early is not None:
        return early, False
    lock_records(ctx)
    stock = lock_stock(ctx, [product_id])[product_id]
    raced = _adjusted(ctx, idempotency_key, body_hash)  # committed while we waited
    if raced is not None:
        return raced, False
    batch = None
    if batch_id is not None:
        batch = chosen_batch(ctx.session, store_id, product_id, batch_id)
        if batch.quantity_remaining < -quantity_delta:
            raise batch_short(batch)
    if undated:
        left = max(stock.quantity, 0) - held_in_batches(ctx.session, store_id, product_id)
        if left < -quantity_delta:
            blind = Permission.STOCK_COUNTS_POST not in ctx.permissions
            hidden = blind and counted_now(ctx.session, store_id, [product_id])
            raise Conflict(
                "There is not that much without a known date",
                code="batch_short",
                details={"batch_id": None, "remaining": None if hidden else left},
            )
    try:
        with ctx.session.begin_nested():
            movement = record_movement(
                ctx,
                product_id=product_id,
                movement_type=movement_type,
                quantity_delta=quantity_delta,
                reason=cleaned,
                batch_id=batch_id,
                undated=undated,
            )
            ctx.session.add(
                StockAdjustmentKey(
                    key=idempotency_key, movement_id=movement.id, body_hash=body_hash
                )
            )
    except IntegrityError as exc:
        # The product's stock is locked, so the twin of the key adjusted another one.
        if constraint_name(exc) != ADJUSTMENT_KEY:
            raise
        raise Conflict(
            "This key was used for another adjustment", code="idempotency_conflict"
        ) from exc
    after = {
        "product_id": product_id,
        "movement_type": movement_type.value,
        "quantity_delta": quantity_delta,
    }
    if batch is not None:
        after |= {
            "batch_id": batch.id,
            "lot_code": batch.lot_code,
            "expiry_date": batch.expiry_date,
        }
    if undated:
        after["undated"] = True
    audit.record(
        ctx,
        action="stock.adjusted",
        entity_type="stock_movement",
        entity_id=movement.id,
        after=after,
        reason=movement.reason,
    )
    return movement, True


# ---- reading ----------------------------------------------------------------------------


def _encode_balance_cursor(row: BalanceRow) -> str:
    raw = json.dumps([row.sku.lower(), str(row.product_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _display_name(names: dict[str, str], locale: str) -> str:
    if names.get(locale):
        return names[locale]
    return next((v for _, v in sorted(names.items()) if v), "")


def being_counted(store_id: UUID, product_id) -> ColumnElement[bool]:
    """Whether an unposted stock count covers the product: it is in the count's scope, or, in a
    count of what is scanned, was counted."""
    covering = select(StockCount.id).where(
        StockCount.store_id == store_id, StockCount.status.in_(("open", "review", "posting"))
    )
    roots = covering.with_only_columns(StockCount.category_id).where(StockCount.scope == "category")
    tree = select(Category.id).where(Category.id.in_(roots)).cte("counted_tree", recursive=True)
    tree = tree.union(select(Category.id).join(tree, Category.parent_id == tree.c.id))
    in_tree = select(Product.id).where(Product.category_id.in_(select(tree.c.id)))
    listed = select(StockCountProduct.product_id).where(
        StockCountProduct.count_id.in_(covering.where(StockCount.scope == "negative"))
    )
    claimed = select(StockCountClaim.product_id).where(StockCountClaim.store_id == store_id)
    return or_(
        covering.where(StockCount.scope == "all").exists(),
        product_id.in_(in_tree),
        product_id.in_(listed),
        product_id.in_(claimed),
    )


def counted_now(session: Session, store_id: UUID, product_ids: Collection[UUID]) -> set[UUID]:
    """Those of the products that are being counted."""
    return set(
        session.scalars(
            select(Product.id).where(
                Product.id.in_(product_ids), being_counted(store_id, Product.id)
            )
        )
    )


def list_balances(
    session: Session,
    store_id: UUID,
    *,
    search: str | None,
    negative_only: bool,
    after: str | None,
    limit: int = 50,
    blind: bool = False,
    product_id: UUID | None = None,
) -> Page[BalanceRow]:
    """`blind`: for someone who may not see the stock of products that are being counted. A list
    of negative stock leaves them out, because being on it would tell."""
    _check_limit(limit)
    term = (search or "").strip()
    if "\x00" in term:
        raise ValidationFailed("Search text contains an invalid character", code="invalid_search")
    locale = session.scalar(select(Store.default_locale).where(Store.id == store_id)) or "en"
    quantity = func.coalesce(StockBalance.quantity, 0)
    stmt = select(
        Product.id,
        Product.sku,
        Product.name,
        Product.unit_type,
        quantity.label("quantity"),
        StockBalance.avg_cost_micro,
    ).outerjoin(
        StockBalance,
        (StockBalance.product_id == Product.id) & (StockBalance.store_id == store_id),
    )
    if product_id is not None:
        stmt = stmt.where(Product.id == product_id)
    if negative_only:
        stmt = stmt.where(quantity < 0)
        if blind:
            stmt = stmt.where(~being_counted(store_id, Product.id))
    if term:
        pattern = _escape_like(term.lower())
        stmt = stmt.where(Product.search_text.ilike(f"%{pattern}%", escape="\\"))
    if after:
        sku, last_id = _decode_cursor(after)
        stmt = stmt.where(tuple_(func.lower(Product.sku), Product.id) > tuple_(sku, last_id))
    rows = session.execute(stmt.order_by(func.lower(Product.sku), Product.id).limit(limit + 1))
    items = [
        BalanceRow(
            r.id,
            r.sku,
            _display_name(r.name, locale),
            r.unit_type,
            r.quantity,
            r.avg_cost_micro,
        )
        for r in rows
    ]
    more = len(items) > limit
    items = items[:limit]
    return Page(items, _encode_balance_cursor(items[-1]) if more else None)


def _encode_movement_cursor(m: StockMovement) -> str:
    raw = json.dumps([m.occurred_at.isoformat(), str(m.id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_movement_cursor(cursor: str) -> tuple[datetime, UUID]:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not (isinstance(data, list) and len(data) == 2):
            raise invalid
        raw_time, raw_id = data
        if not (isinstance(raw_time, str) and isinstance(raw_id, str)):
            raise invalid
        occurred_at = datetime.fromisoformat(raw_time)
        if occurred_at.tzinfo is None:
            raise invalid
        return occurred_at, UUID(raw_id)
    except (binascii.Error, ValueError, OverflowError) as exc:
        raise invalid from exc


def list_movements(
    session: Session,
    store_id: UUID,
    product_id: UUID,
    *,
    after: str | None,
    limit: int = 50,
) -> Page[tuple[StockMovement, str | None]]:
    """Newest first; each item pairs the movement with its creator's username (None if unknown)."""
    _check_limit(limit)
    get_product(session, product_id)
    stmt = (
        select(StockMovement, User.username)
        .outerjoin(User, User.id == StockMovement.created_by)
        .where(StockMovement.store_id == store_id, StockMovement.product_id == product_id)
    )
    if after:
        occurred_at, last_id = _decode_movement_cursor(after)
        stmt = stmt.where(
            tuple_(StockMovement.occurred_at, StockMovement.id) < tuple_(occurred_at, last_id)
        )
    rows = [
        (m, username)
        for m, username in session.execute(
            stmt.order_by(StockMovement.occurred_at.desc(), StockMovement.id.desc()).limit(
                limit + 1
            )
        )
    ]
    more = len(rows) > limit
    items = rows[:limit]
    return Page(items, _encode_movement_cursor(items[-1][0]) if more else None)


def count_offsets(session: Session, movements: Collection[StockMovement]) -> set[UUID]:
    """Those of the movements that take a posted count's correction back."""
    corrections = [m.id for m in movements if m.movement_type == MovementType.COUNT_CORRECTION]
    if not corrections:
        return set()
    return set(
        session.scalars(
            select(StockCountOffset.movement_id).where(
                StockCountOffset.movement_id.in_(corrections)
            )
        )
    )


def _encode_expiry_cursor(row: ExpiringRow) -> str:
    raw = json.dumps([row.expiry_date.isoformat(), str(row.product_id), str(row.batch_id)])
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_expiry_cursor(cursor: str) -> tuple[date, UUID, UUID]:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not (isinstance(data, list) and all(isinstance(value, str) for value in data)):
            raise invalid
        expiry_date, product_id, batch_id = data
        return date.fromisoformat(expiry_date), UUID(product_id), UUID(batch_id)
    except (binascii.Error, ValueError) as exc:  # includes JSON and Unicode decode errors
        raise invalid from exc


def in_category(category_id: UUID) -> ColumnElement[bool]:
    """The condition that a product is in this category or one below it."""
    tree = select(Category.id).where(Category.id == category_id).cte(recursive=True)
    # UNION, not UNION ALL: a corrupt cycle ends
    tree = tree.union(select(Category.id).join(tree, Category.parent_id == tree.c.id))
    return Product.category_id.in_(select(tree.c.id))


def _expiring(store_id: UUID, until: date) -> tuple[ColumnElement[bool], ...]:
    """The conditions of the partial index stock_batches_expiry_idx."""
    return (
        StockBatch.store_id == store_id,
        StockBatch.quantity_remaining > 0,
        StockBatch.expiry_date <= until,
    )


def list_expiring(
    session: Session,
    store_id: UUID,
    until: date,
    *,
    category_id: UUID | None,
    after: str | None,
    limit: int = 50,
) -> Page[ExpiringRow]:
    """Open batches that expire on `until` or before, the earliest first. `category_id`
    includes its subcategories."""
    _check_limit(limit)
    order = (StockBatch.expiry_date, StockBatch.product_id, StockBatch.id)
    stmt = (
        select(
            StockBatch.id,
            StockBatch.product_id,
            Product.sku,
            Product.name,
            Product.unit_type,
            StockBatch.lot_code,
            StockBatch.expiry_date,
            StockBatch.quantity_remaining,
            StockBalance.avg_cost_micro,
        )
        .join(Product, Product.id == StockBatch.product_id)
        .outerjoin(
            StockBalance,
            (StockBalance.store_id == StockBatch.store_id)
            & (StockBalance.product_id == StockBatch.product_id),
        )
        .where(*_expiring(store_id, until))
    )
    if category_id is not None:
        stmt = stmt.where(in_category(category_id))
    if after:
        stmt = stmt.where(tuple_(*order) > tuple_(*_decode_expiry_cursor(after)))
    rows = [ExpiringRow(*row) for row in session.execute(stmt.order_by(*order).limit(limit + 1))]
    items = rows[:limit]
    return Page(items, _encode_expiry_cursor(items[-1]) if len(rows) > limit else None)


def count_expiring(session: Session, store_id: UUID, until: date) -> int:
    return (
        session.scalar(
            select(func.count()).select_from(StockBatch).where(*_expiring(store_id, until))
        )
        or 0
    )


def list_undated(
    session: Session,
    store_id: UUID,
    *,
    category_id: UUID | None,
    after: str | None,
    limit: int = 50,
    blind: bool = False,
) -> Page[UndatedRow]:
    """Products that track expiry and have more in stock than their open batches hold, by SKU.
    Nothing says when the rest expires. One statement, which works out for the whole store what
    the batches hold and which categories track expiry (batches.tracks_expiry).

    `blind`, as in list_balances: every product that is being counted is listed, whatever there
    is of it, because being on the list, or not, would tell."""
    _check_limit(limit)
    tracks = func.coalesce(Category.track_expiry, literal(False)).label("tracks")
    tree = (
        select(Category.id, tracks)
        .where(Category.parent_id.is_(None))
        .cte("expiry_tree", recursive=True)
    )
    tree = tree.union_all(
        select(Category.id, func.coalesce(Category.track_expiry, tree.c.tracks)).join(
            tree, Category.parent_id == tree.c.id
        )
    )
    held = (
        select(StockBatch.product_id, func.sum(StockBatch.quantity_remaining).label("quantity"))
        .where(StockBatch.store_id == store_id, StockBatch.quantity_remaining > 0)
        .group_by(StockBatch.product_id)
        .subquery()
    )
    left = func.coalesce(StockBalance.quantity, 0) - func.coalesce(held.c.quantity, 0)
    in_stock = and_(StockBalance.product_id == Product.id, StockBalance.store_id == store_id)
    stmt = (
        select(
            Product.id,
            Product.sku,
            Product.name,
            Product.unit_type,
            cast(left, BigInteger),
            StockBalance.avg_cost_micro,
        )
        .select_from(Product)
        .join(StockBalance, in_stock, isouter=blind)
        .outerjoin(tree, tree.c.id == Product.category_id)
        .outerjoin(held, held.c.product_id == Product.id)
        .where(
            or_(left > 0, being_counted(store_id, Product.id)) if blind else left > 0,
            func.coalesce(Product.track_expiry, tree.c.tracks, literal(False)),
        )
    )
    if category_id is not None:
        stmt = stmt.where(in_category(category_id))
    order = (func.lower(Product.sku), Product.id)
    if after:
        stmt = stmt.where(tuple_(*order) > tuple_(*_decode_cursor(after)))
    rows = [UndatedRow(*row) for row in session.execute(stmt.order_by(*order).limit(limit + 1))]
    items = rows[:limit]
    return Page(items, _encode_balance_cursor(items[-1]) if len(rows) > limit else None)
