from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout import basket_service as service
from supermarket.checkout.approval import ApprovalIn
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.core.context import Ctx

router = APIRouter(prefix="/api/baskets", tags=["baskets"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]


class ScanBody(BaseModel):
    code: str


class AddLineBody(BaseModel):
    product_id: UUID
    quantity: int | None = None


class QuantityBody(BaseModel):
    quantity: int


class VoidLineBody(BaseModel):
    reason: str | None = None


class OverrideBody(BaseModel):
    unit_price_minor: int
    reason: str
    approval: ApprovalIn | None = None


class VoidBasketBody(BaseModel):
    reason: str
    approval: ApprovalIn | None = None


class LineOut(BaseModel):
    id: UUID
    position: int
    product_id: UUID
    sku: str
    name: dict[str, Any]
    unit_type: str
    tax_class_id: UUID
    tax_class_code: str
    tax_rate_bp: int
    barcode: str | None
    quantity: int
    unit_price_minor: int
    original_price_minor: int
    price_source: str
    amount_minor: int
    discount_minor: int
    voided_at: datetime | None
    voided_by: UUID | None
    voided_till_id: UUID | None
    voided_shift_id: UUID | None
    void_approved_by: UUID | None
    override_by: UUID | None
    override_approved_by: UUID | None
    override_reason: str | None
    created_at: datetime


class TaxBandOut(BaseModel):
    rate_bp: int
    amount_minor: int
    tax_minor: int


class TotalsOut(BaseModel):
    amount_minor: int
    tax_minor: int
    total_minor: int
    bands: list[TaxBandOut]


class BasketOut(BaseModel):
    id: UUID
    status: str
    lines: list[LineOut]
    totals: TotalsOut
    suspended_at: datetime | None
    expires_at: datetime | None


def _line_out(line: BasketLine, discount: int) -> LineOut:
    data = {
        c.key: getattr(line, c.key) for c in BasketLine.__table__.columns if c.key != "basket_id"
    }
    return LineOut(**data, discount_minor=discount)


def basket_out(ctx: Ctx, basket: Basket) -> BasketOut:
    lines = service.lines_of(ctx.session, basket.id)
    totals = service.basket_totals(ctx, lines)
    mode = service.rounding_mode(ctx)
    return BasketOut(
        id=basket.id,
        status=basket.status,
        lines=[_line_out(ln, service.original_amount(ln, mode) - ln.amount_minor) for ln in lines],
        totals=TotalsOut(
            amount_minor=totals.amount_minor,
            tax_minor=totals.tax_minor,
            total_minor=totals.total_minor,
            bands=[
                TaxBandOut(rate_bp=b.rate_bp, amount_minor=b.amount_minor, tax_minor=b.tax_minor)
                for b in totals.bands
            ],
        ),
        suspended_at=basket.suspended_at,
        expires_at=basket.expires_at,
    )


@router.get("/current", response_model=BasketOut | None)
def get_current(ctx: TillCtx) -> BasketOut | None:
    basket = service.current_basket(ctx)
    return basket_out(ctx, basket) if basket else None


@router.post("/current/scan", response_model=BasketOut)
def scan(body: ScanBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.scan(ctx, body.code))


@router.post("/current/lines", response_model=BasketOut)
def add_line(body: AddLineBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.add_product(ctx, body.product_id, body.quantity))


@router.patch("/current/lines/{line_id}", response_model=BasketOut)
def set_quantity(line_id: UUID, body: QuantityBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.set_quantity(ctx, line_id, body.quantity))


@router.post("/current/lines/{line_id}/void", response_model=BasketOut)
def void_line(line_id: UUID, body: VoidLineBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.void_line(ctx, line_id, body.reason))


@router.post("/current/lines/{line_id}/override", response_model=BasketOut)
def override(line_id: UUID, body: OverrideBody, ctx: TillCtx) -> BasketOut:
    basket = service.override_price(
        ctx,
        line_id,
        unit_price_minor=body.unit_price_minor,
        reason=body.reason,
        approval=body.approval,
    )
    return basket_out(ctx, basket)


@router.post("/current/void", status_code=204)
def void_basket(body: VoidBasketBody, ctx: TillCtx) -> Response:
    service.void_basket(ctx, body.reason, body.approval)
    return Response(status_code=204)


@router.post("/current/suspend", response_model=BasketOut)
def suspend(ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.suspend(ctx))


@router.get("/suspended", response_model=list[BasketOut])
def suspended(ctx: TillCtx) -> list[BasketOut]:
    return [basket_out(ctx, b) for b in service.list_suspended(ctx)]


@router.post("/{basket_id}/resume", response_model=BasketOut)
def resume(basket_id: UUID, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.resume(ctx, basket_id))
