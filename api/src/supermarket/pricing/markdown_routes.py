from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.checkout.settings_service import get_checkout_settings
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
    batch_id: UUID | None
    reason: str
    label_count: int
    created_by: UUID
    created_at: datetime
    cancelled_at: datetime | None
    cancelled_by: UUID | None
    sold: int
    voided: int
    unsold: int


class MarkdownMadeOut(MarkdownOut):
    # When it was first made, if this request was a repeat and made nothing new.
    replayed_at: datetime | None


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


class PrintOut(BaseModel):
    """The print data, with the store's sticker size: who may print need not read the settings."""

    label_size: str
    labels: list[PrintLabelOut]


class CancelOut(BaseModel):
    voided: int


def markdown_out(md: Markdown, counts: Counts, use_by: date | None) -> MarkdownOut:
    keys = {"idempotency_key", "request_hash"}
    data = {c.key: getattr(md, c.key) for c in Markdown.__table__.columns if c.key not in keys}
    data["use_by"] = use_by  # of its batch as it is now, if it was made from one
    return MarkdownOut(**data, sold=counts.sold, voided=counts.voided, unsold=counts.unsold)


@router.post("", status_code=201)
def create_markdown(body: MarkdownIn, ctx: CreateCtx) -> MarkdownMadeOut:
    """A request sent again with the same key answers the stickers made the first time."""
    md, created = service.create_markdown(ctx, body)
    use_by = service.use_by_now(ctx.session, [md])[md.id]
    out = markdown_out(md, service.counts_of(ctx.session, md.id), use_by)
    return MarkdownMadeOut(**dict(out), replayed_at=None if created else md.created_at)


@router.get("")
def list_markdowns(ctx: CreateCtx, cursor: str | None = None) -> MarkdownPageOut:
    page = service.list_markdowns(ctx, cursor)
    return MarkdownPageOut(
        items=[
            markdown_out(m, page.counts.get(m.id, Counts()), page.use_by[m.id]) for m in page.items
        ],
        next_cursor=page.next_cursor,
    )


@router.post("/{markdown_id}/labels")
def print_labels(markdown_id: UUID, ctx: CreateCtx) -> PrintOut:
    labels = [PrintLabelOut(**row) for row in service.labels_for_print(ctx, markdown_id)]
    assert ctx.store_id is not None  # labels_for_print refuses a request without a store
    settings = get_checkout_settings(ctx.session, ctx.store_id)
    return PrintOut(label_size=settings.markdown_label_size, labels=labels)


@router.post("/{markdown_id}/cancel")
def cancel_markdown(markdown_id: UUID, ctx: CreateCtx) -> CancelOut:
    return CancelOut(voided=service.cancel_markdown(ctx, markdown_id))
