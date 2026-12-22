from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout.approval import ApprovalIn
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.shifts import service
from supermarket.shifts.models import CashMovement, Shift

router = APIRouter(prefix="/api/shifts", tags=["shifts"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]


class OpenShiftBody(BaseModel):
    opening_float_minor: int | None = None
    counts: dict[int, int] | None = None


class CloseShiftBody(BaseModel):
    """Exactly one of: a count per denomination, or the counted total (no denominations)."""

    counts: dict[int, int] | None = None
    counted_minor: int | None = None


class CashMovementBody(BaseModel):
    idempotency_key: UUID
    kind: Literal["paid_in", "paid_out", "pickup"]
    amount_minor: int
    reason: str
    approval: ApprovalIn | None = None


class ShiftOut(BaseModel):
    id: UUID
    till_id: UUID
    user_id: UUID
    business_day: date
    opened_at: datetime
    opening_float_minor: int
    closed_at: datetime | None
    expected_minor: int | None
    counted_minor: int | None
    variance_minor: int | None


class CashMovementOut(BaseModel):
    id: UUID
    shift_id: UUID
    kind: str
    amount_minor: int
    reason: str
    created_by: UUID
    approved_by: UUID | None
    created_at: datetime


def _may_see_expected(ctx: Ctx, session: Session) -> bool:
    assert ctx.store_id is not None
    blind = get_checkout_settings(session, ctx.store_id).blind_close
    return not blind or str(Permission.REPORTS_VIEW) in ctx.permissions


def shift_out(ctx: Ctx, shift: Shift) -> ShiftOut:
    closed = shift.closed_at is not None
    if closed:
        expected = shift.expected_minor  # the closing figures are shown to whoever closed
    elif _may_see_expected(ctx, ctx.session):
        expected = service.expected_cash(ctx.session, shift.id)
    else:
        expected = None
    return ShiftOut(
        id=shift.id,
        till_id=shift.till_id,
        user_id=shift.user_id,
        business_day=shift.business_day,
        opened_at=shift.opened_at,
        opening_float_minor=shift.opening_float_minor,
        closed_at=shift.closed_at,
        expected_minor=expected,
        counted_minor=shift.counted_minor,
        variance_minor=shift.variance_minor,
    )


@router.post("/open", response_model=ShiftOut)
def open_shift(body: OpenShiftBody, ctx: TillCtx) -> ShiftOut:
    shift = service.open_shift(
        ctx, opening_float_minor=body.opening_float_minor, counts=body.counts
    )
    return shift_out(ctx, shift)


@router.get("/current", response_model=ShiftOut | None)
def get_current(ctx: TillCtx) -> ShiftOut | None:
    shift = service.current_shift(ctx)
    return shift_out(ctx, shift) if shift else None


@router.post("/current/cash-movements", response_model=CashMovementOut)
def cash_movement(body: CashMovementBody, ctx: TillCtx) -> CashMovement:
    return service.record_cash_movement(
        ctx,
        idempotency_key=body.idempotency_key,
        kind=body.kind,
        amount_minor=body.amount_minor,
        reason=body.reason,
        approval=body.approval,
    )


@router.post("/current/close", response_model=ShiftOut)
def close(body: CloseShiftBody, ctx: TillCtx) -> ShiftOut:
    return shift_out(
        ctx, service.close_shift(ctx, counts=body.counts, counted_minor=body.counted_minor)
    )
