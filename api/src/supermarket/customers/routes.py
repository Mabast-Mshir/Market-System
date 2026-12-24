"""Back-office customer routes. Search is a POST (ruling R1): a phone number, e-mail or card
code never goes in a URL."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, StrictInt

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.customers import loyalty, service
from supermarket.customers.models import Customer, LoyaltyEntry
from supermarket.customers.service import CustomerIn, CustomerPatch
from supermarket.pricing.codes import mask_code

router = APIRouter(prefix="/api/customers", tags=["customers"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CUSTOMERS_VIEW), scope="function")]
ManageCtx = Annotated[Ctx, Depends(require(Permission.CUSTOMERS_MANAGE), scope="function")]


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str | None = None
    cursor: str | None = None


class DeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


class CustomerOut(BaseModel):
    """A customer as the back office sees it; the card code is masked. A deleted customer has
    `deleted: true` and every personal field null."""

    id: UUID
    name: str | None
    phone: str | None
    email: str | None
    card_code: str | None  # masked
    marketing_consent: bool
    email_receipts: bool
    created_at: datetime
    updated_at: datetime
    deleted: bool
    deleted_at: datetime | None
    created_store_id: UUID


class CustomerPageOut(BaseModel):
    items: list[CustomerOut]
    next_cursor: str | None


class HistoryItemOut(BaseModel):
    sale_id: UUID
    receipt_code: str
    occurred_at: datetime
    total_minor: int


class HistoryPageOut(BaseModel):
    items: list[HistoryItemOut]
    next_cursor: str | None


class ProfileOut(BaseModel):
    id: UUID
    name: str | None
    phone: str | None
    email: str | None
    card_code: str | None  # in full: the export is the customer's own data
    marketing_consent: bool
    email_receipts: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    created_store_id: UUID


class ExportSaleOut(BaseModel):
    sale_id: UUID
    store_id: UUID
    receipt_code: str
    occurred_at: datetime
    total_minor: int


class SalesSummaryOut(BaseModel):
    count: int
    total_minor: int


class PointsEntryOut(BaseModel):
    id: UUID
    kind: str
    points: int  # signed: what the entry added to the balance
    balance_after: int
    sale_id: UUID | None
    return_id: UUID | None
    reason: str | None
    created_at: datetime


class PointsAdjustedOut(PointsEntryOut):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


class PointsPageOut(BaseModel):
    balance: int
    entries: list[PointsEntryOut]  # newest first
    next_cursor: str | None


class AdjustBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID
    points: StrictInt
    reason: str


class StoredValueAccountOut(BaseModel):
    id: UUID
    kind: str
    code_masked: str
    status: str
    balance_minor: int
    activated_at: datetime | None
    expires_at: datetime | None


class ExportEmailOut(BaseModel):
    id: UUID
    to_address: str
    subject: str
    status: str
    sale_id: UUID | None
    created_at: datetime
    sent_at: datetime | None
    body_text: str


class ExportOut(BaseModel):
    profile: ProfileOut
    sales: list[ExportSaleOut]
    sales_summary: SalesSummaryOut
    points_ledger: list[PointsEntryOut]  # oldest first
    stored_value_accounts: list[StoredValueAccountOut]
    emails: list[ExportEmailOut]  # oldest first


def customer_out(c: Customer) -> CustomerOut:
    return CustomerOut(
        id=c.id,
        name=c.name,
        phone=c.phone,
        email=c.email,
        card_code=mask_code(c.card_code) if c.card_code else None,
        marketing_consent=c.marketing_consent,
        email_receipts=c.email_receipts,
        created_at=c.created_at,
        updated_at=c.updated_at,
        deleted=c.deleted_at is not None,
        deleted_at=c.deleted_at,
        created_store_id=c.created_store_id,
    )


@router.post("/search", response_model=CustomerPageOut)
def search(body: SearchBody, ctx: ViewCtx) -> CustomerPageOut:
    page = service.search_customers(ctx, body.q, body.cursor)
    return CustomerPageOut(
        items=[customer_out(c) for c in page.items], next_cursor=page.next_cursor
    )


@router.post("", status_code=201, response_model=CustomerOut)
def create(body: CustomerIn, ctx: ManageCtx) -> CustomerOut:
    return customer_out(service.create_customer(ctx, body))


@router.get("/{customer_id}", response_model=CustomerOut)
def get(customer_id: UUID, ctx: ViewCtx) -> CustomerOut:
    return customer_out(service.get_customer(ctx.session, customer_id))


@router.get("/{customer_id}/history", response_model=HistoryPageOut)
def history(customer_id: UUID, ctx: ViewCtx, cursor: str | None = None) -> HistoryPageOut:
    page = service.customer_history(ctx, customer_id, cursor)
    return HistoryPageOut(
        items=[HistoryItemOut(**vars(i)) for i in page.items], next_cursor=page.next_cursor
    )


@router.put("/{customer_id}", response_model=CustomerOut)
def update(customer_id: UUID, body: CustomerPatch, ctx: ManageCtx) -> CustomerOut:
    return customer_out(service.update_customer(ctx, customer_id, body))


@router.post("/{customer_id}/export", response_model=ExportOut)
def export(customer_id: UUID, ctx: ManageCtx) -> ExportOut:
    return ExportOut.model_validate(service.export_customer(ctx, customer_id))


@router.post("/{customer_id}/delete", response_model=CustomerOut)
def delete(customer_id: UUID, body: DeleteBody, ctx: ManageCtx) -> CustomerOut:
    return customer_out(service.delete_customer(ctx, customer_id, body.reason))


def _entry_out(e: LoyaltyEntry) -> PointsEntryOut:
    return PointsEntryOut(
        id=e.id,
        kind=e.kind,
        points=e.points,
        balance_after=e.balance_after,
        sale_id=e.sale_id,
        return_id=e.return_id,
        reason=e.reason,
        created_at=e.created_at,
    )


@router.get("/{customer_id}/points", response_model=PointsPageOut)
def points(customer_id: UUID, ctx: ViewCtx, cursor: str | None = None) -> PointsPageOut:
    page = loyalty.points_page(ctx, customer_id, cursor)
    return PointsPageOut(
        balance=page.balance,
        entries=[_entry_out(e) for e in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("/{customer_id}/points/adjust", response_model=PointsAdjustedOut, status_code=201)
def adjust_points(
    customer_id: UUID, body: AdjustBody, ctx: ManageCtx, response: Response
) -> PointsAdjustedOut:
    """201 when written, 200 when the key replays a stored adjustment."""
    entry, created = loyalty.adjust_points(
        ctx, customer_id, body.points, body.reason, body.idempotency_key
    )
    if not created:
        response.status_code = 200
    return PointsAdjustedOut(
        **dict(_entry_out(entry)), replayed_at=None if created else entry.created_at
    )
