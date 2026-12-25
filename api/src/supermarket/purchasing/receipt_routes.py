"""Goods-in. Costs, and whether one is known, are null without costs.view."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Product
from supermarket.core.context import Ctx
from supermarket.purchasing import corrections, receipts
from supermarket.purchasing.corrections import ReceiptCorrectionIn
from supermarket.purchasing.counted import counted_since
from supermarket.purchasing.receipt_models import (
    GoodsReceipt,
    GoodsReceiptCorrection,
    GoodsReceiptLine,
)
from supermarket.purchasing.receipts import GoodsReceiptLineIn, ReceiptSummary
from supermarket.stock.batches import tracks_expiry

router = APIRouter(prefix="/api/goods-in", tags=["goods in"])

ReceiveCtx = Annotated[Ctx, Depends(require(Permission.GOODS_IN_RECEIVE), scope="function")]
CorrectCtx = Annotated[Ctx, Depends(require(Permission.GOODS_IN_CORRECT), scope="function")]
Limit = Annotated[int, Query(ge=1, le=catalogue.MAX_PAGE)]
Status = Literal["draft", "posted", "cancelled"]


class GoodsReceiptStartBody(BaseModel):
    """Sent again, it changes nothing, the supplier's document included."""

    model_config = ConfigDict(extra="forbid")

    supplier_id: UUID
    order_id: UUID | None = None
    supplier_document: str | None = None


class GoodsReceiptDocumentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_document: str | None
    version: StrictInt  # the receipt's


class SeenLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    version: StrictInt


class GoodsReceiptPostBody(BaseModel):
    """All the lines the user looked at before finishing."""

    model_config = ConfigDict(extra="forbid")

    lines: list[SeenLine]


class ReceiptLineValuesOut(BaseModel):
    quantity: int
    pack_size: int
    pack_cost_minor: int | None  # null without costs.view, or unknown
    cost_missing: bool | None  # null without costs.view
    lot_code: str | None
    expiry_date: date | None
    batch_id: UUID | None


class CountedSinceOut(BaseModel):
    """The stock count that had counted the goods: the stock stayed as it was."""

    number: str


class ReceiptCorrectionOut(ReceiptLineValuesOut):
    """What a correction set the line to."""

    id: UUID
    reason: str
    corrected_by_id: UUID | None
    corrected_by_name: str | None
    corrected_at: datetime
    # false: the average cost could not be recalculated and was left alone; null: nothing to do
    average_replayed: bool | None
    counted_since: CountedSinceOut | None  # null: the correction changed the stock


class GoodsReceiptLineOut(BaseModel):
    """The line as it was posted; `effective` is what is true now, after its corrections."""

    id: UUID
    version: int  # to be sent with the next edit
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    track_expiry: bool
    not_ordered: bool  # an extra: the receipt has an order, without this product
    quantity: int  # base units, into stock
    damaged_quantity: int  # base units, never into stock
    pack_size: int  # base units: what the cost is for
    pack_cost_minor: int | None  # null without costs.view, or unknown
    cost_source: Literal["order", "supplier", "typed"] | None  # null without costs.view
    cost_missing: bool | None  # null without costs.view
    lot_code: str | None
    expiry_date: date | None
    batch_id: UUID | None
    effective: ReceiptLineValuesOut
    corrections: list[ReceiptCorrectionOut]  # oldest first


class GoodsReceiptSummaryOut(BaseModel):
    id: UUID
    number: str | None  # given at posting
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    order_id: UUID | None
    order_number: str | None
    supplier_document: str | None
    version: int  # changes with the supplier's document, not with the lines
    status: Status
    created_by_id: UUID | None
    created_by_name: str | None
    created_at: datetime
    updated_by_id: UUID | None  # who worked on it last
    updated_by_name: str | None
    updated_at: datetime
    posted_at: datetime | None
    cancelled_at: datetime | None
    line_count: int


class GoodsReceiptOut(GoodsReceiptSummaryOut):
    lines: list[GoodsReceiptLineOut]


class GoodsReceiptPage(BaseModel):
    items: list[GoodsReceiptSummaryOut]
    next_cursor: str | None


class DifferenceOut(BaseModel):
    """In base units. `short` is what the order still misses in good goods."""

    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    not_ordered: bool
    ordered: int
    received_before: int
    received_now: int
    damaged: int
    short: int
    over: int


class DifferencesOut(BaseModel):
    items: list[DifferenceOut]


class GoodsReceiptPostedOut(BaseModel):
    receipt: GoodsReceiptOut
    differences: list[DifferenceOut]


class GoodsReceiptCorrectedOut(GoodsReceiptPostedOut):
    """`replayed_at`: when the correction was made, if this request was a repeat and made none."""

    replayed_at: datetime | None = None


def _summary_values(s: ReceiptSummary) -> dict[str, Any]:
    r = s.receipt
    return {
        "id": r.id,
        "number": r.number,
        "supplier_id": s.supplier.id,
        "supplier_code": s.supplier.code,
        "supplier_name": s.supplier.name,
        "order_id": r.order_id,
        "order_number": s.order_number,
        "supplier_document": r.supplier_document,
        "version": r.version,
        "status": r.status,
        "created_by_id": r.created_by,
        "created_by_name": s.created_by_name,
        "created_at": r.created_at,
        "updated_by_id": r.updated_by,
        "updated_by_name": s.updated_by_name,
        "updated_at": r.updated_at,
        "posted_at": r.posted_at,
        "cancelled_at": r.cancelled_at,
        "line_count": s.line_count,
    }


def _values_out(
    row: corrections.LineValues | GoodsReceiptCorrection, costs: bool
) -> dict[str, Any]:
    return {
        "quantity": row.quantity,
        "pack_size": row.pack_size,
        "pack_cost_minor": row.pack_cost_minor if costs else None,
        "cost_missing": row.pack_cost_minor is None if costs else None,
        "lot_code": row.lot_code,
        "expiry_date": row.expiry_date,
        "batch_id": row.batch_id,
    }


def _corrections_out(
    rows: list[corrections.CorrectionRow], costs: bool, counted: dict[UUID, str]
) -> list[ReceiptCorrectionOut]:
    return [
        ReceiptCorrectionOut(
            **_values_out(row.correction, costs),
            id=row.correction.id,
            reason=row.correction.reason,
            corrected_by_id=row.correction.corrected_by,
            corrected_by_name=row.corrected_by_name,
            corrected_at=row.correction.corrected_at,
            average_replayed=row.correction.average_replayed,
            counted_since=(
                CountedSinceOut(number=counted[row.correction.id])
                if row.correction.id in counted
                else None
            ),
        )
        for row in rows
    ]


def _lines_out(
    ctx: Ctx, receipt: GoodsReceipt, lines: list[GoodsReceiptLine]
) -> list[GoodsReceiptLineOut]:
    costs = Permission.COSTS_VIEW in ctx.permissions
    tracked = tracks_expiry(ctx.session, {ln.product_id for ln in lines})
    corrected = corrections.corrections_of(ctx.session, receipt)
    made = [row.correction.id for rows in corrected.values() for row in rows]
    counted = {doc: number for (doc, _), number in counted_since(ctx.session, made).items()}
    return [
        GoodsReceiptLineOut(
            id=ln.id,
            version=ln.version,
            product_id=ln.product_id,
            sku=ln.product.sku,
            name=ln.product.name,
            unit_type=ln.product.unit_type,
            track_expiry=tracked[ln.product_id],
            not_ordered=receipt.order_id is not None and ln.order_line_id is None,
            quantity=ln.quantity,
            damaged_quantity=ln.damaged_quantity,
            pack_size=ln.pack_size,
            pack_cost_minor=ln.pack_cost_minor if costs else None,
            cost_source=ln.cost_source if costs else None,
            cost_missing=ln.pack_cost_minor is None if costs else None,
            lot_code=ln.lot_code,
            expiry_date=ln.expiry_date,
            batch_id=ln.batch_id,
            effective=ReceiptLineValuesOut(
                **_values_out(corrections.values_now(ln, corrected.get(ln.id, [])), costs)
            ),
            corrections=_corrections_out(corrected.get(ln.id, []), costs, counted),
        )
        for ln in lines
    ]


@contextmanager
def _showing_the_line(ctx: Ctx) -> Iterator[None]:
    try:
        yield
    except (receipts.LineChanged, corrections.LineCorrected) as exc:
        (line,) = _lines_out(ctx, exc.receipt, [exc.line])
        exc.details = {"line": line.model_dump(mode="json")}
        raise


def _receipt_out(ctx: Ctx, receipt: GoodsReceipt) -> GoodsReceiptOut:
    summary = receipts.summary_of(ctx, receipt)
    lines = receipts.lines_of(ctx.session, receipt.id)
    return GoodsReceiptOut(**_summary_values(summary), lines=_lines_out(ctx, receipt, lines))


def _posted_out(ctx: Ctx, receipt: GoodsReceipt) -> GoodsReceiptPostedOut:
    found = corrections.differences_now(ctx, receipt.id)
    return GoodsReceiptPostedOut(
        receipt=_receipt_out(ctx, receipt), differences=_differences_out(ctx.session, found)
    )


def _differences_out(session: Session, found: list[dict[str, Any]]) -> list[DifferenceOut]:
    ids = [UUID(d["product_id"]) for d in found]
    products = {str(p.id): p for p in session.scalars(select(Product).where(Product.id.in_(ids)))}
    return [
        DifferenceOut(
            **d,
            sku=products[d["product_id"]].sku,
            name=products[d["product_id"]].name,
            unit_type=products[d["product_id"]].unit_type,
        )
        for d in found
    ]


@router.get("")
def list_receipts(
    ctx: ReceiveCtx,
    status: Status | None = None,
    supplier_id: UUID | None = None,
    order_id: UUID | None = None,
    cursor: str | None = None,
    limit: Limit = receipts.PAGE_SIZE,
) -> GoodsReceiptPage:
    """Drafts first, then newest first."""
    items, next_cursor = receipts.list_receipts(
        ctx,
        status=status,
        supplier_id=supplier_id,
        order_id=order_id,
        cursor=cursor,
        limit=limit,
    )
    return GoodsReceiptPage(
        items=[GoodsReceiptSummaryOut(**_summary_values(s)) for s in items], next_cursor=next_cursor
    )


@router.put("/{receipt_id}")
def start_receipt(
    receipt_id: UUID, body: GoodsReceiptStartBody, ctx: ReceiveCtx
) -> GoodsReceiptOut:
    """Start a delivery under an id the client chose; sent again, it answers the same one."""
    receipt = receipts.start_receipt(
        ctx,
        receipt_id,
        body.supplier_id,
        body.order_id,
        supplier_document=body.supplier_document,
    )
    return _receipt_out(ctx, receipt)


@router.put("/{receipt_id}/document")
def set_document(
    receipt_id: UUID, body: GoodsReceiptDocumentBody, ctx: ReceiveCtx
) -> GoodsReceiptOut:
    receipt = receipts.set_document(ctx, receipt_id, body.supplier_document, body.version)
    return _receipt_out(ctx, receipt)


@router.get("/{receipt_id}")
def get_receipt(receipt_id: UUID, ctx: ReceiveCtx) -> GoodsReceiptOut:
    return _receipt_out(ctx, receipts.get_receipt(ctx, receipt_id))


@router.put("/{receipt_id}/lines/{line_id}")
def put_line(
    receipt_id: UUID, line_id: UUID, body: GoodsReceiptLineIn, ctx: ReceiveCtx
) -> GoodsReceiptLineOut:
    """Add or replace the line with this id, which the client chose. 409 line_changed holds the
    line as it is now in `details.line`."""
    with _showing_the_line(ctx):
        receipt, line = receipts.put_line(ctx, receipt_id, line_id, body)
    return _lines_out(ctx, receipt, [line])[0]


@router.delete("/{receipt_id}/lines/{line_id}", status_code=204)
def delete_line(receipt_id: UUID, line_id: UUID, version: int, ctx: ReceiveCtx) -> None:
    """`version` is the line's, as the caller last saw it."""
    with _showing_the_line(ctx):
        receipts.delete_line(ctx, receipt_id, line_id, version)


@router.get("/{receipt_id}/differences")
def get_differences(receipt_id: UUID, ctx: ReceiveCtx) -> DifferencesOut:
    found = corrections.differences_now(ctx, receipt_id)
    return DifferencesOut(items=_differences_out(ctx.session, found))


@router.post("/{receipt_id}/post")
def post_receipt(
    receipt_id: UUID, body: GoodsReceiptPostBody, ctx: ReceiveCtx
) -> GoodsReceiptPostedOut:
    """409 receipt_lines_changed if the lines are not those of the body. Sent again after it was
    posted, it answers the same whatever the body says."""
    seen = {ln.id: ln.version for ln in body.lines}
    return _posted_out(ctx, receipts.post_receipt(ctx, receipt_id, seen))


@router.post("/{receipt_id}/lines/{line_id}/correct")
def correct_line(
    receipt_id: UUID, line_id: UUID, body: ReceiptCorrectionIn, ctx: CorrectCtx
) -> GoodsReceiptCorrectedOut:
    """Set a line of a posted delivery to what really came; 0 if it never did. It cannot add a
    product: receive that as another delivery, without an order. 409 line_corrected holds the
    line as it is now in `details.line`."""
    with _showing_the_line(ctx):
        correction, created = corrections.correct_line(ctx, receipt_id, line_id, body)
    posted = _posted_out(ctx, receipts.get_receipt(ctx, receipt_id))
    return GoodsReceiptCorrectedOut(
        **dict(posted), replayed_at=None if created else correction.corrected_at
    )


@router.post("/{receipt_id}/cancel")
def cancel_receipt(receipt_id: UUID, ctx: ReceiveCtx) -> GoodsReceiptOut:
    return _receipt_out(ctx, receipts.cancel_receipt(ctx, receipt_id))
