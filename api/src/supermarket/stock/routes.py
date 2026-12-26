from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from supermarket.auth.deps import CtxDep, require
from supermarket.auth.permissions import Permission
from supermarket.catalogue.service import MAX_PAGE
from supermarket.checkout.free_text import refuse_card_text
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.stock import service
from supermarket.stock.costing import value_minor
from supermarket.stock.models import StockMovement
from supermarket.stock.rules import MovementType

router = APIRouter(prefix="/api/stock", tags=["stock"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.STOCK_VIEW), scope="function")]


class AdjustmentBody(BaseModel):
    product_id: UUID
    movement_type: MovementType
    quantity_delta: int
    reason: str
    batch_id: UUID | None = None  # draw from this batch only; else earliest expiry first
    undated: bool = False  # draw from what no batch holds: goods without a known date
    idempotency_key: UUID


class BalanceOut(BaseModel):
    product_id: UUID
    sku: str
    name: str
    unit_type: Literal["each", "weight"]
    unit: Literal["piece", "g"]
    # Null, like the value, while the product is being counted, without stock_counts.post: whoever
    # counts must not know what to expect.
    quantity: int | None
    being_counted: bool  # only told without stock_counts.post
    # Null without costs.view; the average is also null while unknown.
    avg_cost_micro: int | None
    value_minor: int | None


class BalancePage(BaseModel):
    items: list[BalanceOut]
    next_cursor: str | None


class MovementOut(BaseModel):
    id: UUID
    product_id: UUID
    movement_type: str
    quantity_delta: int | None  # null when the page says `being_counted`
    reason: str | None
    reference_type: str | None
    reference_id: UUID | None
    created_by: UUID | None
    created_by_username: str | None = None
    occurred_at: datetime
    unit_cost_micro: int | None  # null without costs.view, or unknown
    # A count correction that takes part of a posted count's back, since a delivery or a return
    # it had seen was corrected.
    offsets_count: bool = False


class AdjustmentOut(MovementOut):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


class MovementPage(BaseModel):
    being_counted: bool  # the quantities are left out, as in BalanceOut
    items: list[MovementOut]
    next_cursor: str | None


def movement_out(m: StockMovement, username: str | None = None, *, show_cost: bool) -> MovementOut:
    return MovementOut(
        id=m.id,
        product_id=m.product_id,
        movement_type=m.movement_type,
        quantity_delta=m.quantity_delta,
        reason=m.reason,
        reference_type=m.reference_type,
        reference_id=m.reference_id,
        created_by=m.created_by,
        created_by_username=username,
        occurred_at=m.occurred_at,
        unit_cost_micro=m.unit_cost_micro if show_cost else None,
    )


def shows_costs(ctx: Ctx) -> bool:
    return Permission.COSTS_VIEW in ctx.permissions


def counts_blind(ctx: Ctx) -> bool:
    return Permission.STOCK_COUNTS_POST not in ctx.permissions


def store_id_of(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


@router.get("")
def list_stock(
    ctx: ViewCtx,
    search: str | None = None,
    negative_only: bool = False,
    product_id: UUID | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> BalancePage:
    page = service.list_balances(
        ctx.session,
        store_id_of(ctx),
        search=search,
        negative_only=negative_only,
        product_id=product_id,
        after=cursor,
        limit=limit,
        blind=counts_blind(ctx),
    )
    show_cost = shows_costs(ctx)
    hidden: set[UUID] = set()
    if counts_blind(ctx):
        ids = [r.product_id for r in page.items]
        hidden = service.counted_now(ctx.session, store_id_of(ctx), ids)
    items = [
        BalanceOut(
            product_id=r.product_id,
            sku=r.sku,
            name=r.name,
            unit_type=r.unit_type,
            unit="g" if r.unit_type == "weight" else "piece",
            quantity=None if r.product_id in hidden else r.quantity,
            being_counted=r.product_id in hidden,
            avg_cost_micro=r.avg_cost_micro if show_cost else None,
            value_minor=(
                value_minor(r.quantity, r.avg_cost_micro)
                if show_cost and r.product_id not in hidden
                else None
            ),
        )
        for r in page.items
    ]
    return BalancePage(items=items, next_cursor=page.next_cursor)


@router.get("/{product_id}/movements")
def list_movements(
    product_id: UUID,
    ctx: ViewCtx,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> MovementPage:
    page = service.list_movements(
        ctx.session, store_id_of(ctx), product_id, after=cursor, limit=limit
    )
    show_cost = shows_costs(ctx)
    items = [movement_out(m, u, show_cost=show_cost) for m, u in page.items]
    offsets = service.count_offsets(ctx.session, [m for m, _ in page.items])
    items = [item.model_copy(update={"offsets_count": item.id in offsets}) for item in items]
    hidden = counts_blind(ctx) and bool(
        service.counted_now(ctx.session, store_id_of(ctx), [product_id])
    )
    if hidden:
        items = [item.model_copy(update={"quantity_delta": None}) for item in items]
    return MovementPage(items=items, next_cursor=page.next_cursor, being_counted=hidden)


@router.post("/adjustments", status_code=201)
def adjust(body: AdjustmentBody, ctx: CtxDep) -> AdjustmentOut:
    """A request sent again with the same key answers the movement made the first time."""
    refuse_card_text(body.reason)  # no card number in any free text (§2)
    movement, created = service.adjust_stock(
        ctx,
        product_id=body.product_id,
        movement_type=body.movement_type,
        quantity_delta=body.quantity_delta,
        reason=body.reason,
        batch_id=body.batch_id,
        undated=body.undated,
        idempotency_key=body.idempotency_key,
    )
    out = movement_out(movement, show_cost=shows_costs(ctx))
    return AdjustmentOut(**dict(out), replayed_at=None if created else movement.occurred_at)
