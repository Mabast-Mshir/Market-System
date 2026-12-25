"""Purchase orders. Costs are null without costs.view."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.core.context import Ctx
from supermarket.purchasing import orders
from supermarket.purchasing.order_models import PurchaseOrder, PurchaseOrderLine
from supermarket.purchasing.orders import OrderLineIn
from supermarket.stores.service import get_store
from supermarket.suppliers import service as suppliers

router = APIRouter(prefix="/api/purchase-orders", tags=["purchase orders"])

ReadCtx = Annotated[
    Ctx,
    Depends(
        require_any(Permission.PURCHASE_ORDERS_MANAGE, Permission.GOODS_IN_RECEIVE),
        scope="function",
    ),
]
ManageCtx = Annotated[Ctx, Depends(require(Permission.PURCHASE_ORDERS_MANAGE), scope="function")]
Limit = Annotated[int, Query(ge=1, le=catalogue.MAX_PAGE)]
Status = Literal["draft", "sent", "partly_received", "received", "cancelled"]
Lines = Annotated[list[OrderLineIn], Field(max_length=orders.LINES_MAX)]


class OrderCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_id: UUID
    lines: Lines
    notes: str | None = None
    expected_date: date | None = None
    idempotency_key: UUID


class OrderUpdateBody(BaseModel):
    """The whole draft: what is left out of `notes` and `expected_date` is cleared."""

    model_config = ConfigDict(extra="forbid")

    supplier_id: UUID
    lines: Lines
    notes: str | None = None
    expected_date: date | None = None
    expected_updated_at: AwareDatetime


class OrderVersionBody(BaseModel):
    """The version the caller read: another one is refused with order_changed."""

    model_config = ConfigDict(extra="forbid")

    expected_updated_at: AwareDatetime


class OrderCopyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID


class OrderLineOut(BaseModel):
    id: UUID
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    discontinued: bool
    supplier_sku: str | None
    pack_size: int  # base units
    packs: int
    quantity: int  # ordered, base units
    quantity_received: int  # base units
    pack_cost_minor: int | None  # null without costs.view, or unknown


class LeftOutOut(BaseModel):
    product_id: UUID
    sku: str
    name: dict[str, str]


class OrderOut(BaseModel):
    id: UUID
    number: str
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    supplier_active: bool
    status: Status
    expected_date: date | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None
    closed_at: datetime | None
    closed_short: bool
    cancelled_at: datetime | None
    lines: list[OrderLineOut]
    left_out: list[LeftOutOut]  # discontinued lines a copy did not take over
    total_cost_minor: int | None  # null without costs.view, or a cost is unknown


class OrderMadeOut(OrderOut):
    """The answer to a request with a key. `replayed_at` is set when it was sent again: when the
    order was made, which is shown as it is now."""

    replayed_at: datetime | None = None


class OrderSummaryOut(BaseModel):
    id: UUID
    number: str
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    status: Status
    expected_date: date | None
    created_at: datetime
    closed_short: bool
    line_count: int
    total_cost_minor: int | None  # null without costs.view, or a cost is unknown


class OrderPage(BaseModel):
    items: list[OrderSummaryOut]
    next_cursor: str | None


class OrderTextOut(BaseModel):
    text: str
    updated_at: datetime  # of the version the text is of


def _sees_costs(ctx: Ctx) -> bool:
    return Permission.COSTS_VIEW in ctx.permissions


def _line_out(line: PurchaseOrderLine, costs: bool) -> OrderLineOut:
    product = line.product
    return OrderLineOut(
        id=line.id,
        product_id=product.id,
        sku=product.sku,
        name=product.name,
        unit_type=product.unit_type,
        discontinued=product.status == "discontinued",
        supplier_sku=line.supplier_sku,
        pack_size=line.pack_size,
        packs=line.packs,
        quantity=line.quantity_ordered,
        quantity_received=line.quantity_received,
        pack_cost_minor=line.pack_cost_minor if costs else None,
    )


def order_out(ctx: Ctx, order: PurchaseOrder) -> OrderOut:
    supplier = suppliers.get_supplier(ctx.session, order.supplier_id)
    costs = _sees_costs(ctx)
    return OrderOut(
        id=order.id,
        number=order.number,
        supplier_id=supplier.id,
        supplier_code=supplier.code,
        supplier_name=supplier.name,
        supplier_active=supplier.active,
        status=order.status,
        expected_date=order.expected_date,
        notes=order.notes,
        created_at=order.created_at,
        updated_at=order.updated_at,
        sent_at=order.sent_at,
        closed_at=order.closed_at,
        closed_short=order.closed_short,
        cancelled_at=order.cancelled_at,
        lines=[_line_out(ln, costs) for ln in order.lines],
        left_out=order.left_out,
        total_cost_minor=orders.total_cost_minor(order.lines) if costs else None,
    )


def order_made_out(ctx: Ctx, order: PurchaseOrder, created: bool) -> OrderMadeOut:
    return OrderMadeOut(
        **dict(order_out(ctx, order)), replayed_at=None if created else order.created_at
    )


@router.get("")
def list_orders(
    ctx: ReadCtx,
    status: Status | None = None,
    supplier_id: UUID | None = None,
    cursor: str | None = None,
    limit: Limit = orders.PAGE_SIZE,
) -> OrderPage:
    items, next_cursor = orders.list_orders(
        ctx, status=status, supplier_id=supplier_id, cursor=cursor, limit=limit
    )
    costs = _sees_costs(ctx)
    return OrderPage(
        items=[
            OrderSummaryOut(
                id=s.order.id,
                number=s.order.number,
                supplier_id=s.order.supplier_id,
                supplier_code=s.supplier_code,
                supplier_name=s.supplier_name,
                status=s.order.status,
                expected_date=s.order.expected_date,
                created_at=s.order.created_at,
                closed_short=s.order.closed_short,
                line_count=s.line_count,
                total_cost_minor=s.total_cost_minor if costs else None,
            )
            for s in items
        ],
        next_cursor=next_cursor,
    )


@router.post("", status_code=201)
def create_order(body: OrderCreateBody, ctx: ManageCtx) -> OrderMadeOut:
    order, created = orders.create_order(
        ctx,
        body.supplier_id,
        body.lines,
        body.idempotency_key,
        notes=body.notes,
        expected_date=body.expected_date,
    )
    return order_made_out(ctx, order, created)


@router.get("/{order_id}")
def get_order(order_id: UUID, ctx: ReadCtx) -> OrderOut:
    return order_out(ctx, orders.get_order(ctx, order_id))


@router.put("/{order_id}")
def update_order(order_id: UUID, body: OrderUpdateBody, ctx: ManageCtx) -> OrderOut:
    order = orders.update_order(
        ctx,
        order_id,
        body.supplier_id,
        body.lines,
        expected_updated_at=body.expected_updated_at,
        notes=body.notes,
        expected_date=body.expected_date,
    )
    return order_out(ctx, order)


@router.post("/{order_id}/send")
def send_order(order_id: UUID, body: OrderVersionBody, ctx: ManageCtx) -> OrderOut:
    return order_out(ctx, orders.send_order(ctx, order_id, body.expected_updated_at))


@router.post("/{order_id}/cancel")
def cancel_order(order_id: UUID, body: OrderVersionBody, ctx: ManageCtx) -> OrderOut:
    return order_out(ctx, orders.cancel_order(ctx, order_id, body.expected_updated_at))


@router.post("/{order_id}/close-short")
def close_short(order_id: UUID, body: OrderVersionBody, ctx: ManageCtx) -> OrderOut:
    return order_out(ctx, orders.close_short(ctx, order_id, body.expected_updated_at))


@router.post("/{order_id}/copy", status_code=201)
def copy_order(order_id: UUID, body: OrderCopyBody, ctx: ManageCtx) -> OrderMadeOut:
    order, created = orders.copy_order(ctx, order_id, body.idempotency_key)
    return order_made_out(ctx, order, created)


@router.get("/{order_id}/text")
def order_text(order_id: UUID, ctx: ManageCtx) -> OrderTextOut:
    order = orders.get_order(ctx, order_id)
    locale = get_store(ctx.session, order.store_id).default_locale
    return OrderTextOut(text=orders.order_text(order, locale), updated_at=order.updated_at)
