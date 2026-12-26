from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, StrictInt

from supermarket.auth.deps import require, require_any, require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout import sale_service as service
from supermarket.checkout.sale_models import Sale
from supermarket.checkout.sale_service import ManualSaleBody, TenderBody
from supermarket.core.context import Ctx

router = APIRouter(prefix="/api", tags=["sales"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]
ManualCtx = Annotated[Ctx, Depends(require(Permission.SALES_MANUAL_ENTRY), scope="function")]
ReadCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.TILL_SELL, Permission.REPORTS_VIEW), scope="function"),
]


class SaleLookupBody(BaseModel):
    """In the body, not the URL (which is logged): a credit note may be scanned by mistake."""

    receipt_code: str


class CompleteBody(BaseModel):
    basket_id: UUID
    idempotency_key: UUID
    tenders: list[TenderBody] = Field(max_length=10)
    # The total the till showed; a different total now (a promotion started or ended) is a
    # 409 total_changed and nothing is written.
    expected_total_minor: StrictInt


class SaleLineOut(BaseModel):
    id: UUID
    position: int
    product_id: UUID
    sku: str
    name: dict[str, Any]
    unit_type: str
    quantity: int
    unit_price_minor: int
    original_price_minor: int
    price_source: str
    amount_minor: int
    discount_minor: int
    tax_class_code: str
    tax_rate_bp: int
    tax_minor: int


class SalePaymentOut(BaseModel):
    id: UUID
    method: str
    is_cash: bool
    amount_minor: int
    reference: str | None


class SaleOut(BaseModel):
    id: UUID
    store_id: UUID
    till_id: UUID | None
    shift_id: UUID | None
    basket_id: UUID | None
    idempotency_key: UUID
    receipt_code: str
    receipt_number: int | None
    business_day: date
    occurred_at: datetime
    recorded_at: datetime
    cashier_id: UUID
    amount_minor: int
    tax_minor: int
    total_minor: int  # goods and gift card loads
    card_loads_minor: int
    discount_minor: int
    cash_rounding_minor: int
    cash_tendered_minor: int
    change_minor: int
    is_manual: bool
    manual_note: str | None
    lines: list[SaleLineOut]
    payments: list[SalePaymentOut]


class ManualSaleOut(SaleOut):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


def sale_out(ctx: Ctx, sale: Sale) -> SaleOut:
    cols = {c.key: getattr(sale, c.key) for c in Sale.__table__.columns}
    return SaleOut(
        **cols,
        lines=[
            SaleLineOut.model_validate(ln, from_attributes=True)
            for ln in service.lines_of_sale(ctx, sale.id)
        ],
        payments=[
            SalePaymentOut.model_validate(p, from_attributes=True)
            for p in service.payments_of_sale(ctx, sale.id)
        ],
    )


@router.post("/baskets/current/complete", response_model=SaleOut, status_code=201)
def complete(body: CompleteBody, ctx: TillCtx, response: Response) -> SaleOut:
    sale, created = service.complete_basket(
        ctx,
        basket_id=body.basket_id,
        idempotency_key=body.idempotency_key,
        tenders=body.tenders,
        expected_total_minor=body.expected_total_minor,
    )
    if not created:
        response.status_code = 200
    return sale_out(ctx, sale)


@router.post("/sales/manual", response_model=ManualSaleOut, status_code=201)
def create_manual(body: ManualSaleBody, ctx: ManualCtx, response: Response) -> ManualSaleOut:
    sale, created = service.create_manual_sale(ctx, body)
    if not created:
        response.status_code = 200
    stored = dict(sale_out(ctx, sale))
    return ManualSaleOut(**stored, replayed_at=None if created else sale.recorded_at)


@router.post("/sales/lookup", response_model=SaleOut)
def lookup(body: SaleLookupBody, ctx: ReadCtx) -> SaleOut:
    return sale_out(ctx, service.find_by_receipt(ctx, body.receipt_code))


@router.get("/sales/{sale_id}", response_model=SaleOut)
def get_one(sale_id: UUID, ctx: ReadCtx) -> SaleOut:
    return sale_out(ctx, service.get_sale(ctx, sale_id))
