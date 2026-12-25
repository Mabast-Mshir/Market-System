"""Returns to suppliers. Costs, and the credit expected, are null without costs.view."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.core.context import Ctx
from supermarket.purchasing import supplier_returns
from supermarket.purchasing.counted import counted_since
from supermarket.purchasing.receipt_routes import CountedSinceOut
from supermarket.purchasing.receipts import sees_costs
from supermarket.purchasing.supplier_return_models import SupplierReturn
from supermarket.purchasing.supplier_returns import ReturnSummary, SupplierReturnIn
from supermarket.stock.routes import counts_blind, store_id_of
from supermarket.stock.service import counted_now

router = APIRouter(prefix="/api/supplier-returns", tags=["supplier returns"])

ManageCtx = Annotated[Ctx, Depends(require(Permission.SUPPLIER_RETURNS_MANAGE), scope="function")]
# Whoever records waste says which date is on it, too.
BatchesCtx = Annotated[
    Ctx,
    Depends(
        require_any(Permission.SUPPLIER_RETURNS_MANAGE, Permission.STOCK_RECORD_WASTE),
        scope="function",
    ),
]
Limit = Annotated[int, Query(ge=1, le=catalogue.MAX_PAGE)]


class SupplierReturnVoidBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


class SupplierReturnLineOut(BaseModel):
    id: UUID
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    quantity: int  # base units
    reason: str
    batch_id: UUID | None  # the batch that was named, with its lot code and date
    lot_code: str | None
    expiry_date: date | None
    unit_cost_micro: int | None  # the average then; null without costs.view, or unknown
    # The stock count that had counted the goods when the return was voided: the stock of the
    # product stayed as it was. Null: voiding brought it back, or the return is not voided.
    counted_since: CountedSinceOut | None


class SupplierReturnSummaryOut(BaseModel):
    id: UUID
    number: str
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    status: Literal["posted", "voided"]
    credit_note_number: str | None
    expected_credit_minor: int | None  # null without costs.view, or not given
    posted_by_id: UUID | None
    posted_by_name: str | None
    posted_at: datetime
    voided_at: datetime | None
    line_count: int


class SupplierReturnOut(SupplierReturnSummaryOut):
    notes: str | None
    voided_by_id: UUID | None
    voided_by_name: str | None
    void_reason: str | None
    lines: list[SupplierReturnLineOut]


class SupplierReturnMadeOut(SupplierReturnOut):
    """The answer to a request that posts or voids. `replayed_at` is set when it was sent again:
    when it was done the first time."""

    replayed_at: datetime | None = None


class OpenBatchOut(BaseModel):
    id: UUID
    lot_code: str | None
    expiry_date: date
    # Base units. Null, as in the stock list, while the product is being counted, without
    # stock_counts.post.
    quantity_remaining: int | None


class SupplierReturnPage(BaseModel):
    items: list[SupplierReturnSummaryOut]
    next_cursor: str | None


def _summary_values(ctx: Ctx, s: ReturnSummary) -> dict[str, Any]:
    r = s.supplier_return
    return {
        "id": r.id,
        "number": r.number,
        "supplier_id": s.supplier.id,
        "supplier_code": s.supplier.code,
        "supplier_name": s.supplier.name,
        "status": r.status,
        "credit_note_number": r.credit_note_number,
        "expected_credit_minor": r.expected_credit_minor if sees_costs(ctx) else None,
        "posted_by_id": r.posted_by,
        "posted_by_name": s.posted_by_name,
        "posted_at": r.posted_at,
        "voided_at": r.voided_at,
        "line_count": s.line_count,
    }


def _return_out(ctx: Ctx, found: SupplierReturn) -> SupplierReturnOut:
    summary = supplier_returns.summary_of(ctx, found)
    costs = sees_costs(ctx)
    counted = counted_since(ctx.session, [found.id])
    return SupplierReturnOut(
        **_summary_values(ctx, summary),
        notes=found.notes,
        voided_by_id=found.voided_by,
        voided_by_name=summary.voided_by_name,
        void_reason=found.void_reason,
        lines=[
            SupplierReturnLineOut(
                id=ln.id,
                product_id=ln.product_id,
                sku=ln.product.sku,
                name=ln.product.name,
                unit_type=ln.product.unit_type,
                quantity=ln.quantity,
                reason=ln.reason,
                batch_id=ln.batch_id,
                lot_code=ln.batch.lot_code if ln.batch else None,
                expiry_date=ln.batch.expiry_date if ln.batch else None,
                unit_cost_micro=ln.unit_cost_micro if costs else None,
                counted_since=(
                    CountedSinceOut(number=counted[found.id, ln.product_id])
                    if (found.id, ln.product_id) in counted
                    else None
                ),
            )
            for ln in supplier_returns.lines_of(ctx.session, found.id)
        ],
    )


@router.get("")
def list_supplier_returns(
    ctx: ManageCtx,
    supplier_id: UUID | None = None,
    cursor: str | None = None,
    limit: Limit = supplier_returns.PAGE_SIZE,
) -> SupplierReturnPage:
    """Newest first."""
    items, next_cursor = supplier_returns.list_supplier_returns(
        ctx, supplier_id=supplier_id, cursor=cursor, limit=limit
    )
    return SupplierReturnPage(
        items=[SupplierReturnSummaryOut(**_summary_values(ctx, s)) for s in items],
        next_cursor=next_cursor,
    )


@router.post("", status_code=201)
def create_supplier_return(body: SupplierReturnIn, ctx: ManageCtx) -> SupplierReturnMadeOut:
    """Posts at once. 409 supplier_return_over_stock lists the products whose recorded stock is
    smaller, in `details.products`: send it again with `allow_negative` to confirm."""
    made, created = supplier_returns.create_supplier_return(ctx, body)
    return SupplierReturnMadeOut(
        **dict(_return_out(ctx, made)), replayed_at=None if created else made.posted_at
    )


@router.get("/batches/{product_id}")
def list_open_batches(product_id: UUID, ctx: BatchesCtx) -> list[OpenBatchOut]:
    """What a line of a return, or waste, can name in `batch_id`, the first to expire first."""
    batches = supplier_returns.open_batches(ctx, product_id)
    hidden = counts_blind(ctx) and bool(counted_now(ctx.session, store_id_of(ctx), [product_id]))
    return [
        OpenBatchOut(
            id=batch.id,
            lot_code=batch.lot_code,
            expiry_date=batch.expiry_date,
            quantity_remaining=None if hidden else batch.quantity_remaining,
        )
        for batch in batches
    ]


@router.get("/{return_id}")
def get_supplier_return(return_id: UUID, ctx: ManageCtx) -> SupplierReturnOut:
    return _return_out(ctx, supplier_returns.get_supplier_return(ctx, return_id))


@router.post("/{return_id}/void")
def void_supplier_return(
    return_id: UUID, body: SupplierReturnVoidBody, ctx: ManageCtx
) -> SupplierReturnMadeOut:
    made, voided = supplier_returns.void_supplier_return(ctx, return_id, body.reason)
    return SupplierReturnMadeOut(
        **dict(_return_out(ctx, made)), replayed_at=None if voided else made.voided_at
    )
