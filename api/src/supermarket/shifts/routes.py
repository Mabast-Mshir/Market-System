from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from supermarket.auth.deps import require, require_till
from supermarket.auth.permissions import Permission
from supermarket.checkout.approval import ApprovalIn
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.shifts import service
from supermarket.shifts.models import Shift

router = APIRouter(prefix="/api/shifts", tags=["shifts"])

TillCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]
# shifts.force_close is never a till-session permission, so a PIN session is refused here.
ForceCloseCtx = Annotated[Ctx, Depends(require(Permission.SHIFTS_FORCE_CLOSE), scope="function")]


class OpenShiftBody(BaseModel):
    opening_float_minor: int | None = None
    counts: dict[int, int] | None = None


class CloseShiftBody(BaseModel):
    """Exactly one of: a count per denomination, or the counted total (no denominations)."""

    counts: dict[int, int] | None = None
    counted_minor: int | None = None


class ForceCloseBody(BaseModel):
    """A blind count: exactly one of counts or counted_minor, and why the shift was left open."""

    counts: dict[int, int] | None = None
    counted_minor: int | None = None
    reason: str


class OpenShiftOut(BaseModel):
    """An open shift as a supervisor sees it before a force close: no expected cash (blind)."""

    id: UUID
    till_id: UUID
    till_code: str
    user_id: UUID
    cashier: str
    business_day: date
    opened_at: datetime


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
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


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
def cash_movement(body: CashMovementBody, ctx: TillCtx) -> CashMovementOut:
    movement, created = service.record_cash_movement(
        ctx,
        idempotency_key=body.idempotency_key,
        kind=body.kind,
        amount_minor=body.amount_minor,
        reason=body.reason,
        approval=body.approval,
    )
    out = CashMovementOut.model_validate(movement, from_attributes=True)
    return out.model_copy(update={"replayed_at": None if created else movement.created_at})


@router.post("/current/close", response_model=ShiftOut)
def close(body: CloseShiftBody, ctx: TillCtx) -> ShiftOut:
    return shift_out(
        ctx, service.close_shift(ctx, counts=body.counts, counted_minor=body.counted_minor)
    )


@router.get("/open", response_model=list[OpenShiftOut])
def open_shifts(ctx: ForceCloseCtx) -> list[OpenShiftOut]:
    return [
        OpenShiftOut(
            id=shift.id,
            till_id=shift.till_id,
            till_code=code,
            user_id=shift.user_id,
            cashier=name,
            business_day=shift.business_day,
            opened_at=shift.opened_at,
        )
        for shift, code, name in service.list_open_shifts(ctx)
    ]


@router.post("/{shift_id}/force-close", response_model=ShiftOut)
def force_close(shift_id: UUID, body: ForceCloseBody, ctx: ForceCloseCtx) -> ShiftOut:
    shift = service.force_close_shift(
        ctx, shift_id, counts=body.counts, counted_minor=body.counted_minor, reason=body.reason
    )
    return shift_out(ctx, shift)
