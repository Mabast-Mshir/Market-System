"""Reorder suggestions. They hold no costs; the order made from them follows the rules of
orders."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.core.context import Ctx
from supermarket.purchasing import orders, suggestions
from supermarket.purchasing.order_routes import OrderMadeOut, order_made_out
from supermarket.purchasing.suggestions import SuggestedLineIn

router = APIRouter(prefix="/api/purchase-suggestions", tags=["purchase suggestions"])

ManageCtx = Annotated[Ctx, Depends(require(Permission.PURCHASE_ORDERS_MANAGE), scope="function")]
Limit = Annotated[int, Query(ge=1, le=catalogue.MAX_PAGE)]


class SuggestedOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: Annotated[list[SuggestedLineIn], Field(max_length=orders.LINES_MAX)]
    idempotency_key: UUID


class SuggestedSupplierOut(BaseModel):
    supplier_id: UUID
    code: str
    name: str
    lead_time_days: int
    products: int


class SuggestionsOut(BaseModel):
    suggested_at: datetime | None  # null before the first refresh
    suppliers: list[SuggestedSupplierOut]
    without_supplier: int  # products that nobody can be asked for


class DraftOut(BaseModel):
    id: UUID
    number: str


class SuggestionOut(BaseModel):
    """Quantities in base units, as they were at `suggested_at`; the drafts are as of now."""

    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    supplier_id: UUID | None  # null, like the next three, without a preferred supplier
    pack_size: int | None
    packs: int | None
    capped: bool  # more is needed than the packs of one order line
    lead_time_days: int | None
    balance: int
    on_order: int
    in_draft: int  # on draft orders of this store: not on order until they are sent
    drafts: list[DraftOut]  # the newest first
    min_level: int
    reorder_level: int
    sold: int  # net of returns, in the last `sales_days` days
    sales_days: int  # 0 when no day has been summed up yet
    cover_days: int
    suggested_at: datetime


class SuggestionPage(BaseModel):
    items: list[SuggestionOut]
    next_cursor: str | None


def _groups_out(ctx: Ctx) -> SuggestionsOut:
    found = suggestions.groups(ctx)
    return SuggestionsOut(
        suggested_at=suggestions.refreshed_at(ctx),
        suppliers=[
            SuggestedSupplierOut(
                supplier_id=g.supplier.id,
                code=g.supplier.code,
                name=g.supplier.name,
                lead_time_days=g.supplier.lead_time_days,
                products=g.products,
            )
            for g in found
            if g.supplier is not None
        ],
        without_supplier=sum(g.products for g in found if g.supplier is None),
    )


@router.get("")
def list_suggestions(ctx: ManageCtx) -> SuggestionsOut:
    return _groups_out(ctx)


@router.get("/products")
def list_suggested_products(
    ctx: ManageCtx,
    supplier_id: UUID | None = None,
    cursor: str | None = None,
    limit: Limit = suggestions.PAGE_SIZE,
) -> SuggestionPage:
    """The products of one supplier; without `supplier_id`, those that have none."""
    items, next_cursor = suggestions.list_products(ctx, supplier_id, cursor=cursor, limit=limit)
    return SuggestionPage(
        items=[
            SuggestionOut(
                product_id=item.product.id,
                sku=item.product.sku,
                name=item.product.name,
                unit_type=item.product.unit_type,
                supplier_id=s.supplier_id,
                pack_size=s.pack_size,
                packs=s.packs,
                capped=s.capped,
                lead_time_days=s.lead_time_days,
                balance=s.balance,
                on_order=s.on_order,
                in_draft=sum(draft.quantity for draft in item.drafts),
                drafts=[DraftOut(id=d.order_id, number=d.number) for d in item.drafts],
                min_level=s.min_level,
                reorder_level=s.reorder_level,
                sold=s.sold,
                sales_days=s.sales_days,
                cover_days=s.cover_days,
                suggested_at=s.suggested_at,
            )
            for item in items
            for s in (item.suggestion,)
        ],
        next_cursor=next_cursor,
    )


@router.post("/refresh")
def refresh(ctx: ManageCtx) -> SuggestionsOut:
    suggestions.refresh(ctx.session, suggestions.store_of(ctx), ctx.clock.now())
    return _groups_out(ctx)


@router.post("/{supplier_id}/order", status_code=201)
def order_suggested(supplier_id: UUID, body: SuggestedOrderBody, ctx: ManageCtx) -> OrderMadeOut:
    order, created = suggestions.order_suggested(ctx, supplier_id, body.lines, body.idempotency_key)
    return order_made_out(ctx, order, created)
