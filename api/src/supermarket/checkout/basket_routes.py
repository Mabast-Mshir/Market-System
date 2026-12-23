from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select

from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout import basket_service as service
from supermarket.checkout.approval import ApprovalIn
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.checkout.basket_pricing import PricedLine, price_lines
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.customers import loyalty
from supermarket.customers.models import Customer
from supermarket.customers.service import CustomerShortOut, short_out
from supermarket.pricing.promotion_service import ApplicationOut
from supermarket.pricing.promotions import Kind
from supermarket.stored_value.models import StoredValueAccount, live_loads
from supermarket.stored_value.service import mask_code

router = APIRouter(prefix="/api/baskets", tags=["baskets"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]


class ScanBody(BaseModel):
    code: str


class AddLineBody(BaseModel):
    product_id: UUID
    quantity: int | None = None


class CustomerBody(BaseModel):
    customer_id: UUID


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


class BasketPromotionOut(BaseModel):
    promotion_id: UUID
    name: dict[str, str]
    kind: Kind
    saving_minor: int
    line_ids: list[UUID]


class LineOut(BaseModel):
    """`discount_minor` is the override or label difference (original - amount); the
    promotions' discount is `promotion_discount_minor`, and `net_minor` is what is paid.
    A voided line is not priced: no promotion discount, net = amount."""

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
    markdown_label_id: UUID | None
    created_at: datetime
    promotion_discount_minor: int
    net_minor: int
    applications: list[ApplicationOut]


class TaxBandOut(BaseModel):
    rate_bp: int
    amount_minor: int
    tax_minor: int


class TotalsOut(BaseModel):
    """`total_minor` is what the customer pays: the goods and the gift card loads. Tax and
    the bands are of the goods only (a load is not a sale of goods)."""

    amount_minor: int
    tax_minor: int
    total_minor: int
    goods_total_minor: int
    bands: list[TaxBandOut]


class BasketCustomerOut(CustomerShortOut):
    """The member attached; `points_balance` is None while loyalty points are switched off."""

    points_balance: int | None


class CardLoadOut(BaseModel):
    id: UUID
    code_masked: str
    amount_minor: int


class BasketOut(BaseModel):
    id: UUID
    status: str
    lines: list[LineOut]
    totals: TotalsOut  # of the net amounts
    promotions: list[BasketPromotionOut]
    discount_minor: int  # promotions only
    customer: BasketCustomerOut | None  # the member attached
    card_loads: list[CardLoadOut]  # the live gift card loads, in the order added
    suspended_at: datetime | None
    expires_at: datetime | None


def _line_out(line: BasketLine, discount: int, priced: PricedLine | None) -> LineOut:
    data = {
        c.key: getattr(line, c.key) for c in BasketLine.__table__.columns if c.key != "basket_id"
    }
    return LineOut(
        **data,
        discount_minor=discount,
        promotion_discount_minor=priced.discount_minor if priced else 0,
        net_minor=priced.net_minor if priced else line.amount_minor,
        applications=[
            ApplicationOut(promotion_id=a.promotion_id, discount_minor=a.discount_minor)
            for a in (priced.applications if priced else ())
        ],
    )


def _customer_out(ctx: Ctx, customer: Customer) -> BasketCustomerOut:
    """The till shows the balance without needing customers.view."""
    assert ctx.store_id is not None
    balance = None
    if get_checkout_settings(ctx.session, ctx.store_id).loyalty_enabled:
        account = loyalty.get_account(ctx.session, customer.id)
        balance = account.balance if account else 0
    return BasketCustomerOut(**short_out(customer).model_dump(), points_balance=balance)


def basket_out(ctx: Ctx, basket: Basket) -> BasketOut:
    lines = service.lines_of(ctx.session, basket.id)
    customer = service.member_of(ctx.session, basket)
    priced = price_lines(ctx, lines, at=ctx.clock.now(), is_member=customer is not None)
    by_id = {p.line.id: p for p in priced.lines}
    totals = priced.totals
    mode = service.rounding_mode(ctx)
    loads = live_loads(ctx.session, basket.id)
    codes = dict(
        ctx.session.execute(
            select(StoredValueAccount.id, StoredValueAccount.code).where(
                StoredValueAccount.id.in_([ld.account_id for ld in loads])
            )
        ).all()
    )
    return BasketOut(
        id=basket.id,
        status=basket.status,
        lines=[
            _line_out(ln, service.original_amount(ln, mode) - ln.amount_minor, by_id.get(ln.id))
            for ln in lines
        ],
        promotions=[
            BasketPromotionOut(
                promotion_id=a.promotion_id,
                name=dict(a.name),
                kind=a.kind,
                saving_minor=a.saving_minor,
                line_ids=list(a.line_ids),
            )
            for a in priced.applied
        ],
        discount_minor=priced.discount_minor,
        customer=_customer_out(ctx, customer) if customer else None,
        card_loads=[
            CardLoadOut(
                id=ld.id, code_masked=mask_code(codes[ld.account_id]), amount_minor=ld.amount_minor
            )
            for ld in loads
        ],
        totals=TotalsOut(
            amount_minor=totals.amount_minor,
            tax_minor=totals.tax_minor,
            total_minor=totals.total_minor + service.loads_total(loads),
            goods_total_minor=totals.total_minor,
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


@router.post("/current/customer", response_model=BasketOut)
def attach_customer(body: CustomerBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.attach_customer(ctx, body.customer_id))


@router.delete("/current/customer", response_model=BasketOut)
def detach_customer(ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, service.detach_customer(ctx))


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
