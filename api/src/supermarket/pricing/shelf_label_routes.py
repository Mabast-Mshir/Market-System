from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.pricing import shelf_labels as service
from supermarket.pricing.shelf_labels import ITEMS_MAX, LabelContent, PrintedIn

router = APIRouter(prefix="/api/shelf-labels", tags=["shelf labels"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
EditCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_EDIT), scope="function")]


class ContentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_ids: list[UUID] = Field(min_length=1, max_length=ITEMS_MAX)
    at: datetime | None = None


class ContentOut(BaseModel):
    """The labels, with the store's sheet: who may print need not read the settings."""

    sheet: str
    labels: list[LabelContent]


class LabelPageOut(BaseModel):
    sheet: str
    items: list[LabelContent]
    next_cursor: str | None


class PrintedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PrintedIn] = Field(min_length=1, max_length=ITEMS_MAX)


class PrintedOut(BaseModel):
    count: int


def _store(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def _moment(ctx: Ctx, at: datetime | None) -> datetime:
    if at is None:
        return service.default_at(ctx.session, _store(ctx), ctx.clock.now())
    if at.utcoffset() is None:
        raise ValidationFailed(
            "Dates and times need a time zone", code="datetime_invalid", details={"field": "at"}
        )
    return at


def _sheet(ctx: Ctx) -> str:
    return get_checkout_settings(ctx.session, _store(ctx)).shelf_label_sheet


@router.post("/content")
def content(body: ContentIn, ctx: ViewCtx) -> ContentOut:
    at = _moment(ctx, body.at)
    labels = service.label_content(ctx.session, _store(ctx), body.product_ids, at)
    return ContentOut(sheet=_sheet(ctx), labels=labels)


@router.get("/out-of-date")
def out_of_date(
    ctx: ViewCtx,
    at: datetime | None = None,
    category_id: UUID | None = None,
    cursor: str | None = None,
) -> LabelPageOut:
    page = service.out_of_date(ctx, at=_moment(ctx, at), category_id=category_id, cursor=cursor)
    return LabelPageOut(sheet=_sheet(ctx), items=page.items, next_cursor=page.next_cursor)


@router.post("/printed")
def printed(body: PrintedBody, ctx: EditCtx) -> PrintedOut:
    return PrintedOut(count=service.record_printed(ctx, body.items))
