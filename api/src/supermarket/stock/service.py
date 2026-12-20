import base64
import binascii
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_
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
from supermarket.stock.models import StockBalance, StockMovement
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


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_PAGE:
        raise ValidationFailed(f"limit must be between 1 and {MAX_PAGE}", code="invalid_limit")


# ---- recording --------------------------------------------------------------------------


def record_movement(
    ctx: Ctx,
    *,
    product_id: UUID,
    movement_type: MovementType,
    quantity_delta: int,
    reason: str | None,
    reference: tuple[str, UUID] | None = None,
) -> StockMovement:
    """Append a ledger row and move the balance, in the caller's transaction.

    The balance change is one atomic upsert, so concurrent callers never lose an update.
    """
    store_id = _store_id(ctx)
    try:
        validate_delta(movement_type, quantity_delta)
    except ValueError as exc:
        raise ValidationFailed(str(exc), code="invalid_delta") from exc
    reason = _clean_reason(reason)
    # FOR SHARE: a concurrent unit-type change (which locks the row FOR UPDATE and then looks
    # for movements) waits for this transaction, or this one waits for it.
    if (
        ctx.session.scalar(
            select(Product.id).where(Product.id == product_id).with_for_update(read=True)
        )
        is None
    ):
        raise NotFound("Product not found")
    now = ctx.clock.now()
    movement = StockMovement(
        id=uuid7(),
        occurred_at=now,
        store_id=store_id,
        product_id=product_id,
        movement_type=movement_type.value,
        quantity_delta=quantity_delta,
        reason=reason,
        reference_type=reference[0] if reference else None,
        reference_id=reference[1] if reference else None,
        created_by=ctx.actor.user_id,
    )
    ctx.session.add(movement)
    ctx.session.flush()
    upsert = insert(StockBalance).values(
        store_id=store_id, product_id=product_id, quantity=quantity_delta, updated_at=now
    )
    ctx.session.execute(
        upsert.on_conflict_do_update(
            index_elements=[StockBalance.store_id, StockBalance.product_id],
            set_={
                "quantity": StockBalance.quantity + upsert.excluded.quantity,
                "updated_at": upsert.excluded.updated_at,
            },
        )
    )
    return movement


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
    cleaned = _clean_reason(reason)
    if cleaned is None or not cleaned.strip():
        raise ValidationFailed("A reason is required", code="reason_required")
    movement = record_movement(
        ctx,
        product_id=product_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        reason=cleaned.strip(),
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
        Product.id, Product.sku, Product.name, Product.unit_type, quantity.label("quantity")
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
        BalanceRow(r.id, r.sku, _display_name(r.name, locale), r.unit_type, r.quantity)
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
