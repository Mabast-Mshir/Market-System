from dataclasses import fields
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from pydantic.dataclasses import dataclass
from sqlalchemy import func, select

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.auth.deps import require_any, require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.sale_service import get_sale
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, PermissionDenied, ValidationFailed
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
# A replay hands the slip out again and printing it opens the drawer, so every replay is
# audited and the Z report counts it as a drawer opening (never a silent second opening).
NO_SALE_REPLAY_ACTION = "drawer.no_sale_replay"


@dataclass
class NoSaleSlip(ReceiptDoc):
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


class NoSaleBody(BaseModel):
    idempotency_key: UUID
    reason: str
    approval: ApprovalIn | None = None


class ReceiptPrintBody(BaseModel):
    """A till asks to print a receipt; a copy needs `approval` unless the actor holds no-sale."""

    approval: ApprovalIn | None = None


PRINT_ACTIONS = ("receipt.print", "receipt.reprint")


def _printed(ctx: Ctx, entity_type: str, entity_id: UUID) -> bool:
    """Has a till printed this receipt already? Sales and returns are insert-only, so the
    audit rows of the prints are the record (the entity index finds them)."""
    return (
        ctx.session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.entity_type == entity_type,
                AuditLog.entity_id == str(entity_id),
                AuditLog.action.in_(PRINT_ACTIONS),
            )
            .limit(1)
        )
        is not None
    )


def _receipt_print(
    ctx: Ctx, entity_type: str, entity_id: UUID, receipt_code: str, approval: ApprovalIn | None
) -> bool:
    """Decide whether this print is the original or a copy (ruling F-2) and audit it.

    The client never decides. Back office: always a copy (receipt.view), no drawer, no
    approval. At a till: the first print is the original; any later one opens the drawer
    again, so it is approved exactly like a no-sale, needs the actor's own open shift, and is
    audited as receipt.reprint (the Z report counts them). Returns is_copy.
    """
    after = {"receipt_code": receipt_code}
    if ctx.till_id is None:
        audit.record(
            ctx, action="receipt.view", entity_type=entity_type, entity_id=entity_id, after=after
        )
        return True
    seen = _printed(ctx, entity_type, entity_id)
    approved_by = None
    if seen:
        # Ruling L1: authorize first, in its own session, before any lock of ours.
        approved_by = authorize(ctx, Permission.TILL_NO_SALE, approval)
        require_own_shift(ctx)
    # One print decision at a time per receipt: two first prints must not both be originals.
    ctx.session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"receipt-print:{entity_type}:{entity_id}", 0)
            )
        )
    )
    if not _printed(ctx, entity_type, entity_id):
        audit.record(
            ctx, action="receipt.print", entity_type=entity_type, entity_id=entity_id, after=after
        )
        return False
    if not seen:
        # Another request printed the original between our look and the lock. We did not
        # authorize (that must come before any lock), so ask for the approval now unless the
        # actor holds the permission; the client retries with it.
        if Permission.TILL_NO_SALE not in ctx.permissions:
            raise PermissionDenied(
                "Supervisor approval is required",
                code="approval_required",
                details={"permission": str(Permission.TILL_NO_SALE)},
            )
        require_own_shift(ctx)
    audit.record(
        ctx,
        action="receipt.reprint",
        entity_type=entity_type,
        entity_id=entity_id,
        after=after,
        approved_by=approved_by,
    )
    return True


def _sale_doc(ctx: Ctx, sale_id: UUID, approval: ApprovalIn | None) -> ReceiptDoc:
    sale = get_sale(ctx, sale_id)  # store-scoped: another store's sale is a 404
    is_copy = _receipt_print(ctx, "sale", sale.id, sale.receipt_code, approval)
    return active_module().sale_receipt(ctx.session, sale.id, copy=is_copy)


def _return_doc(ctx: Ctx, return_id: UUID, approval: ApprovalIn | None) -> ReceiptDoc:
    ret = get_return(ctx, return_id)  # store-scoped: another store's return is a 404
    is_copy = _receipt_print(ctx, "return", ret.id, ret.receipt_code, approval)
    # A credit note's full code is printed only by a till: the original, or a reprint, which
    # _receipt_print approved like a no-sale. The back office sees it masked.
    return active_module().return_receipt(
        ctx.session, ret.id, copy=is_copy, reveal_code=ctx.till_id is not None
    )


# `copy` is accepted for old clients and ignored: the server decides (ruling F-2).
@router.get("/sales/{sale_id}/receipt", response_model=ReceiptDoc)
def sale_receipt(sale_id: UUID, ctx: ReadCtx, copy: bool = False) -> ReceiptDoc:
    return _sale_doc(ctx, sale_id, None)


@router.post("/sales/{sale_id}/receipt", response_model=ReceiptDoc)
def print_sale_receipt(
    sale_id: UUID, body: ReceiptPrintBody, ctx: TillCtx, copy: bool = False
) -> ReceiptDoc:
    return _sale_doc(ctx, sale_id, body.approval)


@router.get("/returns/{return_id}/receipt", response_model=ReceiptDoc)
def return_receipt(return_id: UUID, ctx: ReadCtx, copy: bool = False) -> ReceiptDoc:
    return _return_doc(ctx, return_id, None)


@router.post("/returns/{return_id}/receipt", response_model=ReceiptDoc)
def print_return_receipt(
    return_id: UUID, body: ReceiptPrintBody, ctx: TillCtx, copy: bool = False
) -> ReceiptDoc:
    return _return_doc(ctx, return_id, body.approval)


@router.post("/till/no-sale", response_model=NoSaleSlip)
def no_sale(body: NoSaleBody, ctx: TillCtx) -> NoSaleSlip:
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
    return _no_sale_slip(ctx, reason)


def _no_sale_slip(ctx: Ctx, reason: str, replayed_at: datetime | None = None) -> NoSaleSlip:
    doc = active_module().no_sale_slip(ctx, reason, at=replayed_at)
    return NoSaleSlip(
        **{f.name: getattr(doc, f.name) for f in fields(doc)}, replayed_at=replayed_at
    )


def _no_sale_by_key(ctx: Ctx, key: str) -> AuditLog | None:
    return ctx.session.execute(
        select(AuditLog).where(
            AuditLog.entity_type == "no_sale",
            AuditLog.entity_id == key,
            AuditLog.action == NO_SALE_ACTION,
        )
    ).scalar_one_or_none()


def _no_sale_replay(ctx: Ctx, row: AuditLog, reason: str) -> NoSaleSlip:
    if (row.store_id, row.till_id, row.reason) != (ctx.store_id, ctx.till_id, reason):
        raise Conflict(
            "This idempotency key was used for another no-sale", code="idempotency_conflict"
        )
    audit.record(
        ctx,
        action=NO_SALE_REPLAY_ACTION,
        entity_type="no_sale_replay",
        entity_id=row.entity_id,
        after={"till_id": str(ctx.till_id), "first_at": row.occurred_at.isoformat()},
        reason=reason,
    )
    return _no_sale_slip(ctx, reason, row.occurred_at)
