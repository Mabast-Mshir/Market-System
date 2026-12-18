from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue.service import get_product
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.pricing import service
from supermarket.pricing.models import Price

router = APIRouter(prefix="/api", tags=["prices"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
EditCtx = Annotated[Ctx, Depends(require(Permission.PRICES_EDIT), scope="function")]


class SchedulePriceBody(BaseModel):
    amount: str
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None


class PriceOut(BaseModel):
    id: UUID
    amount_minor: int
    effective_from: datetime
    effective_to: datetime | None
    created_at: datetime
    created_by_username: str | None
    cancelled_at: datetime | None


class PricesOut(BaseModel):
    current: PriceOut | None
    history: list[PriceOut]


def price_out(price: Price, username: str | None) -> PriceOut:
    return PriceOut(
        id=price.id,
        amount_minor=price.amount_minor,
        effective_from=price.effective_from,
        effective_to=price.effective_to,
        created_at=price.created_at,
        created_by_username=username,
        cancelled_at=price.cancelled_at,
    )


def _store(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


@router.get("/products/{product_id}/prices")
def product_prices(product_id: UUID, ctx: ViewCtx) -> PricesOut:
    get_product(ctx.session, product_id)
    history = service.price_history(ctx.session, _store(ctx), product_id)
    now = ctx.clock.now()
    current = service.current_prices(ctx.session, _store(ctx), [product_id], now).get(product_id)
    names = {h.price.id: h.created_by_username for h in history}
    return PricesOut(
        current=price_out(current, names.get(current.id)) if current else None,
        history=[price_out(h.price, h.created_by_username) for h in history],
    )


@router.post("/products/{product_id}/prices", status_code=201)
def schedule_price(product_id: UUID, body: SchedulePriceBody, ctx: EditCtx) -> PriceOut:
    price = service.schedule_price(
        ctx,
        product_id,
        amount=body.amount,
        effective_from=body.effective_from,
        effective_to=body.effective_to,
    )
    return price_out(price, _username(ctx, price))


@router.post("/prices/{price_id}/cancel")
def cancel_price(price_id: UUID, ctx: EditCtx) -> PriceOut:
    price = service.cancel_price(ctx, price_id)
    return price_out(price, _username(ctx, price))


def _username(ctx: Ctx, price: Price) -> str | None:
    from supermarket.auth.models import User

    if price.created_by is None:
        return None
    user = ctx.session.get(User, price.created_by)
    return user.username if user else None
