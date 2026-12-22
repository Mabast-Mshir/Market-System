from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.pricing import promotion_service as service
from supermarket.pricing.promotion_models import Promotion
from supermarket.pricing.promotion_service import PreviewIn, PreviewOut, PromotionIn, Status
from supermarket.pricing.promotions import Kind

router = APIRouter(prefix="/api/promotions", tags=["promotions"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
ManageCtx = Annotated[Ctx, Depends(require(Permission.PROMOTIONS_MANAGE), scope="function")]


class ProductTargetOut(BaseModel):
    type: Literal["product"] = "product"
    product_id: UUID
    sku: str
    name: dict[str, str]


class CategoryTargetOut(BaseModel):
    type: Literal["category"] = "category"
    category_id: UUID
    name: dict[str, str]


class SummaryOut(BaseModel):
    """The values the web needs to describe the promotion ("3 for 5.00", "10% off")."""

    kind: Kind
    x: int | None
    y: int | None
    percent_bp: int | None
    amount_minor: int | None
    price_minor: int | None
    min_spend_minor: int | None


class PromotionOut(BaseModel):
    id: UUID
    name: dict[str, str]
    kind: Kind
    priority: int
    stackable: bool
    members_only: bool
    starts_at: datetime
    ends_at: datetime
    x: int | None
    y: int | None
    percent_bp: int | None
    amount_minor: int | None
    price_minor: int | None
    min_spend_minor: int | None
    created_by: UUID | None
    created_at: datetime
    updated_at: datetime
    cancelled_at: datetime | None
    cancelled_by: UUID | None
    ended_early_at: datetime | None
    status: Status
    targets: list[ProductTargetOut | CategoryTargetOut]
    summary: SummaryOut


class PromotionPage(BaseModel):
    items: list[PromotionOut]
    next_cursor: str | None


def _store(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def _targets(rows: list[service.TargetRow]) -> list[ProductTargetOut | CategoryTargetOut]:
    out: list[ProductTargetOut | CategoryTargetOut] = []
    for r in rows:
        if r.product_id is not None:
            out.append(ProductTargetOut(product_id=r.product_id, sku=r.sku or "", name=r.name))
        elif r.category_id is not None:
            out.append(CategoryTargetOut(category_id=r.category_id, name=r.name))
    return out


def promotion_out(p: Promotion, targets: list[service.TargetRow], now: datetime) -> PromotionOut:
    values = {field: getattr(p, field) for field in service.VALUE_FIELDS}
    return PromotionOut(
        id=p.id,
        name=dict(p.name),
        kind=p.kind,  # type: ignore[arg-type]
        priority=p.priority,
        stackable=p.stackable,
        members_only=p.members_only,
        starts_at=p.starts_at,
        ends_at=p.ends_at,
        **values,
        created_by=p.created_by,
        created_at=p.created_at,
        updated_at=p.updated_at,
        cancelled_at=p.cancelled_at,
        cancelled_by=p.cancelled_by,
        ended_early_at=p.ended_early_at,
        status=service.status_at(p, now),
        targets=_targets(targets),
        summary=SummaryOut(kind=p.kind, **values),  # type: ignore[arg-type]
    )


def _one(ctx: Ctx, p: Promotion) -> PromotionOut:
    return promotion_out(p, service.targets_of(ctx.session, [p.id])[p.id], ctx.clock.now())


@router.get("")
def list_promotions(
    ctx: ViewCtx, status: Status | None = None, cursor: str | None = None
) -> PromotionPage:
    now = ctx.clock.now()
    page = service.list_promotions(ctx.session, _store(ctx), status=status, after=cursor, now=now)
    targets = service.targets_of(ctx.session, [p.id for p in page.items])
    return PromotionPage(
        items=[promotion_out(p, targets[p.id], now) for p in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("/preview")
def preview(body: PreviewIn, ctx: ViewCtx) -> PreviewOut:
    return service.preview(ctx, body)


@router.get("/{promotion_id}")
def get_promotion(promotion_id: UUID, ctx: ViewCtx) -> PromotionOut:
    return _one(ctx, service.get_promotion(ctx.session, _store(ctx), promotion_id))


@router.post("", status_code=201)
def create_promotion(body: PromotionIn, ctx: ManageCtx) -> PromotionOut:
    return _one(ctx, service.create_promotion(ctx, body))


@router.put("/{promotion_id}")
def update_promotion(promotion_id: UUID, body: PromotionIn, ctx: ManageCtx) -> PromotionOut:
    return _one(ctx, service.update_promotion(ctx, promotion_id, body))


@router.post("/{promotion_id}/end")
def end_promotion(promotion_id: UUID, ctx: ManageCtx) -> PromotionOut:
    return _one(ctx, service.end_promotion(ctx, promotion_id))


@router.post("/{promotion_id}/cancel")
def cancel_promotion(promotion_id: UUID, ctx: ManageCtx) -> PromotionOut:
    return _one(ctx, service.cancel_promotion(ctx, promotion_id))
