import base64
import binascii
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import exists, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import User
from supermarket.catalogue.models import Product
from supermarket.catalogue.service import (
    MAX_PAGE,
    Page,
    _decode_cursor,
    _escape_like,
    get_product,
)
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound, PermissionDenied, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.stock.batches import (
    Cause,
    Delivered,
    NewBatch,
    correct_batch,
    draw_down,
    open_batch,
    put_back,
)
from supermarket.stock.costing import average_after_receipt
from supermarket.stock.models import StockBalance, StockBatch, StockMovement
from supermarket.stock.rules import ADJUSTMENT_PERMISSIONS, MovementType, validate_delta
from supermarket.stores.models import Store

MAX_REASON = 500


@dataclass(frozen=True)
class BalanceRow:
    product_id: UUID
    sku: str
    name: str
    unit_type: str
    quantity: int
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
    occurred_at: datetime | None = None,
) -> StockMovement:
    """Append a ledger row and move the balance, in the caller's transaction.

    The balance row is locked before anything is computed, so concurrent callers never lose an
    update to the quantity or the average cost. `unit_cost_micro` is what a delivery cost, or what
    the goods of an undone movement were recorded at (None: unknown); every other movement is
    stamped with the average. Only a delivery changes the average (and `correct_receipt`).

    `new_batch` is the batch a delivery opens. Stock going out is drawn from the batch
    `batch_id` names, then from the open batches by earliest expiry; one that is empty, or not
    of this store and product, is passed over, since a batch never blocks a sale. Stock coming
    in without a batch has no known batch.

    `wasted_return` is the customer return whose goods this `damaged` movement throws away at
    once: they are the returned units themselves, so nothing is drawn from the batches.

    `batches_back` is what an undone movement drew from each batch; only for the
    `receipt_correction` that brings those goods back.

    `occurred_at` is the moment of the document the movement belongs to; left out, it is now.
    """
    received = movement_type == MovementType.RECEIVED
    corrects = movement_type == MovementType.RECEIPT_CORRECTION
    if unit_cost_micro is not None and not (received or corrects):
        raise ValueError(f"unit_cost_micro is not accepted for {movement_type.value}")
    if new_batch is not None and not received:
        raise ValueError(f"new_batch is not accepted for {movement_type.value}")
    if batches_back and not (corrects and sum(batches_back.values()) <= quantity_delta):
        raise ValueError("batches_back is only accepted for goods brought back by a correction")
    if batch_id is not None and quantity_delta > 0:
        raise ValueError("batch_id is only accepted for stock going out")
    if wasted_return is not None:
        if batch_id is not None:
            raise ValueError("wasted_return draws from no batch: batch_id is not accepted")
        _check_wasted_return(ctx, wasted_return, product_id, movement_type, quantity_delta)
    store_id = _store_id(ctx)
    try:
        validate_delta(movement_type, quantity_delta)
    except ValueError as exc:
        raise ValidationFailed(str(exc), code="invalid_delta") from exc
    reason = _clean_reason(reason)
    now = occurred_at or ctx.clock.now()
    quantity, average = _lock_balance(ctx.session, store_id, product_id, now)
    movement = _append(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        unit_cost_micro=unit_cost_micro if received or corrects else average,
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
        draw_down(ctx.session, movement, batch_id)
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


def adjust_stock(
    ctx: Ctx,
    *,
    product_id: UUID,
    movement_type: MovementType,
    quantity_delta: int,
    reason: str,
) -> StockMovement:
    required = ADJUSTMENT_PERMISSIONS.get(movement_type)
    if required is None:
        raise ValidationFailed(
            f"{movement_type.value} cannot be recorded by hand", code="not_adjustable"
        )
    if required not in ctx.permissions:
        raise PermissionDenied("Permission denied", details={"missing": [str(required)]})
    cleaned = required_reason(reason)
    movement = record_movement(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        reason=cleaned,
    )
    audit.record(
        ctx,
        action="stock.adjusted",
        entity_type="stock_movement",
        entity_id=movement.id,
        after={
            "product_id": product_id,
            "movement_type": movement_type.value,
            "quantity_delta": quantity_delta,
        },
        reason=movement.reason,
    )
    return movement


# ---- reading ----------------------------------------------------------------------------


def _encode_balance_cursor(row: BalanceRow) -> str:
    raw = json.dumps([row.sku.lower(), str(row.product_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _display_name(names: dict[str, str], locale: str) -> str:
    if names.get(locale):
        return names[locale]
    return next((v for _, v in sorted(names.items()) if v), "")


def list_balances(
    session: Session,
    store_id: UUID,
    *,
    search: str | None,
    negative_only: bool,
    after: str | None,
    limit: int = 50,
) -> Page[BalanceRow]:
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
    if negative_only:
        stmt = stmt.where(quantity < 0)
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
