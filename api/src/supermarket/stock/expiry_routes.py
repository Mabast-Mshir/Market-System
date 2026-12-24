"""Batches that expire soon, or already have: to mark down or throw away."""

from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel

from supermarket.catalogue.service import MAX_PAGE
from supermarket.checkout.rules import business_day
from supermarket.checkout.settings_service import EXPIRY_ALERT_MAX, get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.stock import service
from supermarket.stock.costing import value_minor
from supermarket.stock.routes import ViewCtx, shows_costs, store_id_of
from supermarket.stores.service import get_store

router = APIRouter(prefix="/api/stock/expiring", tags=["stock"])


class ExpiringOut(BaseModel):
    batch_id: UUID
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    lot_code: str | None
    expiry_date: date
    days_left: int  # from the business day; negative once expired
    quantity_remaining: int  # base units
    value_minor: int | None  # at the average cost; null without costs.view, or unknown


class ExpiringPage(BaseModel):
    items: list[ExpiringOut]
    days: int  # the window that was used
    next_cursor: str | None


class ExpiringCount(BaseModel):
    count: int
    days: int


def _today(ctx: Ctx) -> date:
    store = get_store(ctx.session, store_id_of(ctx))
    return business_day(ctx.clock.now(), store.timezone, store.business_day_cutoff)


def _alert_days(ctx: Ctx) -> int:
    return get_checkout_settings(ctx.session, store_id_of(ctx)).expiry_alert_days


@router.get("")
def list_expiring(
    ctx: ViewCtx,
    days: Annotated[int | None, Query(ge=0, le=EXPIRY_ALERT_MAX)] = None,
    category_id: UUID | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> ExpiringPage:
    """Up to `days` after the business day, the store's setting if left out. Those already
    expired come first."""
    today = _today(ctx)
    window = _alert_days(ctx) if days is None else days
    page = service.list_expiring(
        ctx.session,
        store_id_of(ctx),
        today + timedelta(days=window),
        category_id=category_id,
        after=cursor,
        limit=limit,
    )
    show_cost = shows_costs(ctx)
    return ExpiringPage(
        items=[
            ExpiringOut(
                batch_id=row.batch_id,
                product_id=row.product_id,
                sku=row.sku,
                name=row.name,
                unit_type=row.unit_type,
                lot_code=row.lot_code,
                expiry_date=row.expiry_date,
                days_left=(row.expiry_date - today).days,
                quantity_remaining=row.quantity_remaining,
                value_minor=value_minor(row.quantity_remaining, row.avg_cost_micro)
                if show_cost
                else None,
            )
            for row in page.items
        ],
        days=window,
        next_cursor=page.next_cursor,
    )


@router.get("/count")
def count_expiring(ctx: ViewCtx) -> ExpiringCount:
    """How many batches the list shows with the store's own setting: for the menu."""
    days = _alert_days(ctx)
    until = _today(ctx) + timedelta(days=days)
    return ExpiringCount(
        count=service.count_expiring(ctx.session, store_id_of(ctx), until), days=days
    )
