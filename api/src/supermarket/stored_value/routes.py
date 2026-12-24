"""Gift card routes: batches, lookup, block and adjust, and the money-owed report. A card's
code only ever travels in a POST body, never in a URL; answers show it masked."""

import csv
import io
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, StrictInt

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.core.upload_limit import read_limited
from supermarket.stored_value import service
from supermarket.stored_value.models import GiftCardBatch, StoredValueAccount
from supermarket.stored_value.reports import LiabilityReport, liability_report

router = APIRouter(prefix="/api", tags=["gift cards"])

ManageCtx = Annotated[Ctx, Depends(require(Permission.GIFT_CARDS_MANAGE), scope="function")]
LookupCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.TILL_SELL, Permission.GIFT_CARDS_MANAGE), scope="function"),
]
ReportCtx = Annotated[Ctx, Depends(require(Permission.REPORTS_VIEW), scope="function")]
UPLOAD_PATH = "/api/gift-cards/batches/upload"  # the upload size limit middleware's path


class BatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    codes: list[str]


class BatchOut(BaseModel):
    id: UUID
    name: str
    card_count: int
    created_at: datetime


class CardLookupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str


class CardOut(BaseModel):
    id: UUID
    kind: str
    status: str
    balance_minor: int
    expires_at: datetime | None
    code_masked: str


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


class CardAdjustBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID
    amount_minor: StrictInt
    reason: str


class EntryOut(BaseModel):
    id: UUID
    account_id: UUID
    kind: str
    amount_minor: int
    balance_after: int
    reason: str | None
    created_at: datetime


class AdjustedOut(EntryOut):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


class EntryPageOut(BaseModel):
    entries: list[EntryOut]
    next_cursor: str | None


def batch_out(batch: GiftCardBatch) -> BatchOut:
    return BatchOut.model_validate(batch, from_attributes=True)


def card_out(account: StoredValueAccount) -> CardOut:
    return CardOut(
        id=account.id,
        kind=account.kind,
        status=account.status,
        balance_minor=account.balance_minor,
        expires_at=account.expires_at,
        code_masked=service.mask_code(account.code),
    )


def _codes_from_upload(data: bytes) -> list[str]:
    """One code per line (the first column of a CSV); blank lines and a `code` header row
    are skipped."""
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationFailed("The file must be UTF-8 text", code="file_invalid") from exc
    codes = [row[0].strip() for row in csv.reader(io.StringIO(content)) if row and row[0].strip()]
    if codes and codes[0].lower() == "code":
        codes = codes[1:]
    return codes


@router.post("/gift-cards/batches", response_model=BatchOut, status_code=201)
def register(body: BatchBody, ctx: ManageCtx) -> BatchOut:
    return batch_out(service.register_batch(ctx, body.name, body.codes))


@router.post("/gift-cards/batches/upload", response_model=BatchOut, status_code=201)
def register_upload(
    request: Request, file: UploadFile, name: Annotated[str, Form()], ctx: ManageCtx
) -> BatchOut:
    data = read_limited(file, request.app.state.settings.max_upload_mb * 1024 * 1024)
    return batch_out(service.register_batch(ctx, name, _codes_from_upload(data)))


@router.post("/stored-value/lookup", response_model=CardOut)
def lookup(body: CardLookupBody, ctx: LookupCtx) -> CardOut:
    return card_out(service.lookup(ctx, body.code))


@router.get("/gift-cards/{account_id}/entries", response_model=EntryPageOut)
def entries(account_id: UUID, ctx: ManageCtx, cursor: str | None = None) -> EntryPageOut:
    """The card's history, newest first. The card is named by its id, never by its code."""
    rows, next_cursor = service.entries_page(ctx, account_id, cursor)
    return EntryPageOut(
        entries=[EntryOut.model_validate(e, from_attributes=True) for e in rows],
        next_cursor=next_cursor,
    )


@router.post("/gift-cards/{account_id}/block", response_model=CardOut)
def block(account_id: UUID, body: ReasonBody, ctx: ManageCtx) -> CardOut:
    return card_out(service.block_card(ctx, account_id, body.reason))


@router.post("/gift-cards/{account_id}/unblock", response_model=CardOut)
def unblock(account_id: UUID, body: ReasonBody, ctx: ManageCtx) -> CardOut:
    return card_out(service.unblock_card(ctx, account_id, body.reason))


@router.post("/gift-cards/{account_id}/adjust", response_model=AdjustedOut, status_code=201)
def adjust(
    account_id: UUID, body: CardAdjustBody, ctx: ManageCtx, response: Response
) -> AdjustedOut:
    entry, created = service.adjust_balance(
        ctx, account_id, body.amount_minor, body.reason, body.idempotency_key
    )
    if not created:
        response.status_code = 200
    out = AdjustedOut.model_validate(entry, from_attributes=True)
    return out.model_copy(update={"replayed_at": None if created else entry.created_at})


@router.get(
    "/reports/stored-value",
    response_model=LiabilityReport,
    tags=["reports"],
    description=(
        "Money owed to customers: gift card and store credit balances and points now, and "
        "what moved on the cards from business day `from` to `to` (default today). A "
        "liability, never sales."
    ),
)
def stored_value_report(
    ctx: ReportCtx,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> LiabilityReport:
    assert ctx.store_id is not None
    return liability_report(ctx.session, ctx.store_id, ctx.clock.now(), from_, to)
