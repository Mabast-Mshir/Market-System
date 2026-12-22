from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.auth.deps import require_any, require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.sale_service import get_sale
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.fiscal import ReceiptDoc, active_module
from supermarket.returns.service import get_return
from supermarket.shifts.service import require_own_shift

router = APIRouter(prefix="/api", tags=["receipts"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]
ReadCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.TILL_SELL, Permission.REPORTS_VIEW), scope="function"),
]
REASON_MAX = 200
NO_SALE_ACTION = "drawer.no_sale"


class NoSaleBody(BaseModel):
    idempotency_key: UUID
    reason: str
    approval: ApprovalIn | None = None


@router.get("/sales/{sale_id}/receipt", response_model=ReceiptDoc)
def sale_receipt(sale_id: UUID, ctx: ReadCtx, copy: bool = False) -> ReceiptDoc:
    sale = get_sale(ctx, sale_id)  # store-scoped: another store's sale is a 404
    doc = active_module().sale_receipt(ctx.session, sale.id, copy=copy)
    if copy:
        audit.record(
            ctx,
            action="receipt.reprint",
            entity_type="sale",
            entity_id=sale.id,
            after={"receipt_code": sale.receipt_code},
        )
    return doc


@router.get("/returns/{return_id}/receipt", response_model=ReceiptDoc)
def return_receipt(return_id: UUID, ctx: ReadCtx, copy: bool = False) -> ReceiptDoc:
    ret = get_return(ctx, return_id)  # store-scoped: another store's return is a 404
    doc = active_module().return_receipt(ctx.session, ret.id, copy=copy)
    if copy:
        audit.record(
            ctx,
            action="receipt.reprint",
            entity_type="return",
            entity_id=ret.id,
            after={"receipt_code": ret.receipt_code},
        )
    return doc


@router.post("/till/no-sale", response_model=ReceiptDoc)
def no_sale(body: NoSaleBody, ctx: TillCtx) -> ReceiptDoc:
    reason = body.reason.strip()
    if not 1 <= len(reason) <= REASON_MAX:
        raise ValidationFailed("A reason of 1-200 characters is required", code="reason_required")
    refuse_card_text(reason)
    key = str(body.idempotency_key)
    # A no-sale writes no row of its own: its audit row, keyed by the idempotency key, is the
    # record. A retry finds it and gets the same slip back; the drawer is not logged twice.
    early = _no_sale_by_key(ctx, key)
    if early is not None:
        return _no_sale_replay(ctx, early, reason)
    # Before any lock: the approval check uses its own session.
    approved_by = authorize(ctx, Permission.TILL_NO_SALE, body.approval)
    require_own_shift(ctx)  # no money moves, so no shift lock and no drawer entry
    assert ctx.till_id is not None
    # Two retries racing with one key: serialise on the key, then look again.
    ctx.session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"no-sale:{key}", 0)))
    )
    raced = _no_sale_by_key(ctx, key)
    if raced is not None:
        return _no_sale_replay(ctx, raced, reason)
    audit.record(
        ctx,
        action=NO_SALE_ACTION,
        entity_type="no_sale",
        entity_id=key,
        after={"till_id": str(ctx.till_id)},
        reason=reason,
        approved_by=approved_by,
    )
    return active_module().no_sale_slip(ctx, reason)


def _no_sale_by_key(ctx: Ctx, key: str) -> AuditLog | None:
    return ctx.session.execute(
        select(AuditLog).where(
            AuditLog.entity_type == "no_sale",
            AuditLog.entity_id == key,
            AuditLog.action == NO_SALE_ACTION,
        )
    ).scalar_one_or_none()


def _no_sale_replay(ctx: Ctx, row: AuditLog, reason: str) -> ReceiptDoc:
    if (row.store_id, row.till_id, row.reason) != (ctx.store_id, ctx.till_id, reason):
        raise Conflict(
            "This idempotency key was used for another no-sale", code="idempotency_conflict"
        )
    return active_module().no_sale_slip(ctx, reason, at=row.occurred_at)
