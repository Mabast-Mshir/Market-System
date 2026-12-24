from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from supermarket.auth.deps import require_any, require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout.sale_routes import SaleLineOut
from supermarket.core.context import Ctx
from supermarket.returns import service
from supermarket.returns.models import Return
from supermarket.returns.service import ReturnBody

router = APIRouter(prefix="/api", tags=["returns"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]
ReturnableCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.TILL_SELL, Permission.REFUNDS_ISSUE), scope="function"),
]


class ReturnLineOut(BaseModel):
    id: UUID
    sale_line_id: UUID | None
    product_id: UUID
    quantity: int
    unit_price_minor: int
    refund_minor: int
    tax_rate_bp: int
    tax_minor: int
    disposition: str


class ReturnOut(BaseModel):
    id: UUID
    store_id: UUID
    till_id: UUID
    shift_id: UUID
    sale_id: UUID | None
    idempotency_key: UUID
    receipt_code: str
    receipt_number: int
    business_day: date
    occurred_at: datetime
    created_by: UUID
    approved_by: UUID | None
    refund_minor: int
    tax_minor: int
    method: str
    is_cash: bool
    reference: str | None
    cash_rounding_minor: int
    reason: str | None
    stored_value_account_id: UUID | None  # a refund to store credit: the note it issued
    lines: list[ReturnLineOut]


class ReturnMadeOut(ReturnOut):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


class ReturnableLineOut(BaseModel):
    line: SaleLineOut
    returned_quantity: int
    remaining_quantity: int


class RefundMethodOut(BaseModel):
    method: str
    remaining_minor: int


class RefundLimitsOut(BaseModel):
    # what may still go out in cash or by bank card, together; null: the sale used no gift card,
    # store credit or points
    non_credit_max_minor: int | None
    methods: list[RefundMethodOut]  # those of them that can still take a refund


class ReturnableOut(BaseModel):
    lines: list[ReturnableLineOut]
    refund_limits: RefundLimitsOut


def return_out(ctx: Ctx, ret: Return) -> ReturnOut:
    cols = {c.key: getattr(ret, c.key) for c in Return.__table__.columns}
    return ReturnOut(
        **cols,
        lines=[
            ReturnLineOut.model_validate(ln, from_attributes=True)
            for ln in service.lines_of_return(ctx, ret.id)
        ],
    )


@router.post("/returns", response_model=ReturnMadeOut, status_code=201)
def create(body: ReturnBody, ctx: TillCtx, response: Response) -> ReturnMadeOut:
    ret, created = service.create_return(ctx, body)
    if not created:
        response.status_code = 200
    stored = dict(return_out(ctx, ret))
    return ReturnMadeOut(**stored, replayed_at=None if created else ret.occurred_at)


@router.get("/sales/{sale_id}/returnable", response_model=ReturnableOut)
def returnable(sale_id: UUID, ctx: ReturnableCtx) -> ReturnableOut:
    lines, limits = service.returnable(ctx, sale_id)
    return ReturnableOut(
        lines=[
            ReturnableLineOut(
                line=SaleLineOut.model_validate(r.line, from_attributes=True),
                returned_quantity=r.returned_quantity,
                remaining_quantity=r.remaining_quantity,
            )
            for r in lines
        ],
        refund_limits=RefundLimitsOut.model_validate(limits.as_details()),
    )
