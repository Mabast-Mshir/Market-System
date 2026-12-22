from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.pricing import markdown_service as service
from supermarket.pricing.markdown_models import Markdown
from supermarket.pricing.markdown_service import Counts, MarkdownIn

router = APIRouter(prefix="/api/markdowns", tags=["markdowns"])

CreateCtx = Annotated[Ctx, Depends(require(Permission.MARKDOWNS_CREATE), scope="function")]


class MarkdownOut(BaseModel):
    """A markdown with its sticker counts. Sticker codes are never listed."""

    id: UUID
    product_id: UUID
    unit_type: str
    quantity_grams: int | None
    shelf_price_minor: int
    original_minor: int
    price_minor: int
    use_by: date | None
    reason: str
    label_count: int
    created_by: UUID
    created_at: datetime
    cancelled_at: datetime | None
    cancelled_by: UUID | None
    sold: int
    voided: int
    unsold: int


class MarkdownPageOut(BaseModel):
    items: list[MarkdownOut]
    next_cursor: str | None


class PrintLabelOut(BaseModel):
    code: str
    name: dict[str, Any]
    original_minor: int
    price_minor: int
    use_by: date | None
    quantity_grams: int | None


class CancelOut(BaseModel):
    voided: int


def markdown_out(md: Markdown, counts: Counts) -> MarkdownOut:
    data = {c.key: getattr(md, c.key) for c in Markdown.__table__.columns}
    return MarkdownOut(**data, sold=counts.sold, voided=counts.voided, unsold=counts.unsold)


@router.post("", status_code=201)
def create_markdown(body: MarkdownIn, ctx: CreateCtx) -> MarkdownOut:
    md = service.create_markdown(ctx, body)
    return markdown_out(md, service.counts_of(ctx.session, md.id))


@router.get("")
def list_markdowns(ctx: CreateCtx, cursor: str | None = None) -> MarkdownPageOut:
    page = service.list_markdowns(ctx, cursor)
    return MarkdownPageOut(
        items=[markdown_out(m, page.counts.get(m.id, Counts())) for m in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("/{markdown_id}/labels")
def print_labels(markdown_id: UUID, ctx: CreateCtx) -> list[PrintLabelOut]:
    return [PrintLabelOut(**row) for row in service.labels_for_print(ctx, markdown_id)]


@router.post("/{markdown_id}/cancel")
def cancel_markdown(markdown_id: UUID, ctx: CreateCtx) -> CancelOut:
    return CancelOut(voided=service.cancel_markdown(ctx, markdown_id))
