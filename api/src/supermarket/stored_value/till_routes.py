"""Till routes for gift card loads in the open basket. The code goes in the POST body, never
in a URL; the answer is the basket, with the card's code masked."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictInt

from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout import basket_service
from supermarket.checkout.basket_routes import BasketOut, basket_out
from supermarket.core.context import Ctx

router = APIRouter(prefix="/api/baskets/current/card-loads", tags=["baskets"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]


class CardLoadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    amount_minor: StrictInt


@router.post("", response_model=BasketOut)
def add_load(body: CardLoadBody, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, basket_service.add_card_load(ctx, body.code, body.amount_minor))


@router.post("/{load_id}/void", response_model=BasketOut)
def void_load(load_id: UUID, ctx: TillCtx) -> BasketOut:
    return basket_out(ctx, basket_service.void_card_load(ctx, load_id))
