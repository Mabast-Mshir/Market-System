"""Shifts, the cash drawer ledger and cash movements."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.checkout import rules
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.checkout.basket_models import Basket, till_has_open_basket
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.shifts.models import CashMovement, DrawerEntry, Shift
from supermarket.stores.models import Store

MOVEMENT_KINDS = ("paid_in", "paid_out", "pickup")
REASON_MAX = 200
MOVEMENT_KEY_CONSTRAINT = "cash_movements_idempotency_key_key"


def _till(ctx: Ctx) -> UUID:
    if ctx.till_id is None:
        raise PermissionDenied("This needs a till session", code="till_required")
    return ctx.till_id


def _user(ctx: Ctx) -> UUID:
    if ctx.actor.user_id is None:
        raise PermissionDenied("This needs a signed-in user", code="till_required")
    return ctx.actor.user_id


def _counts_total(ctx: Ctx, counts: dict[int, int]) -> int:
    assert ctx.store_id is not None
    denominations = list(get_checkout_settings(ctx.session, ctx.store_id).denominations)
    if not denominations:
        raise Conflict("No denominations are configured", code="denominations_not_configured")
    try:
        total = rules.count_total(counts, denominations)
    except ValueError as exc:
        raise ValidationFailed(str(exc), code=str(exc)) from exc
    if total > MAX_AMOUNT_MINOR:
        raise ValidationFailed("Amount too large", code="amount_invalid")
    return total


def _till_has_open_basket(session: Session, till_id: UUID) -> bool:
    """True when the till has an open basket with at least one live line."""
    return till_has_open_basket(session, till_id)


def current_shift(ctx: Ctx) -> Shift | None:
    """The open shift of this till."""
    return ctx.session.execute(
        select(Shift).where(Shift.till_id == _till(ctx), Shift.closed_at.is_(None))
    ).scalar_one_or_none()


def require_own_shift(ctx: Ctx, *, lock: bool = False) -> Shift:
    """The open shift of this till, if it is the caller's.

    Anything that writes drawer entries (sales, refunds, cash movements, close) must pass
    lock=True: that takes the shift row FOR UPDATE (refreshed) and re-checks it is still open,
    so a close cannot run between the check and the write.
    """
    shift = current_shift(ctx)
    if shift is None:
        raise Conflict("No shift is open on this till", code="no_shift")
    if shift.user_id != ctx.actor.user_id:
        raise Conflict("The open shift belongs to another user", code="shift_not_yours")
    if not lock:
        return shift
    locked = ctx.session.execute(
        select(Shift)
        .where(Shift.id == shift.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if locked.closed_at is not None:
        raise Conflict("No shift is open on this till", code="no_shift")
    return locked


def add_drawer_entry(
    ctx: Ctx,
    shift: Shift,
    *,
    kind: str,
    amount_minor: int,
    reference: tuple[str, UUID] | None = None,
) -> None:
    """Append a signed drawer row. The caller must hold the shift lock
    (`require_own_shift(ctx, lock=True)`); a closed shift is refused with 409 no_shift."""
    if shift.closed_at is not None:
        raise Conflict("No shift is open on this till", code="no_shift")
    ctx.session.add(
        DrawerEntry(
            shift_id=shift.id,
            kind=kind,
            amount_minor=amount_minor,
            reference_type=reference[0] if reference else None,
            reference_id=reference[1] if reference else None,
            created_at=ctx.clock.now(),
        )
    )
    ctx.session.flush()


def expected_cash(session: Session, shift_id: UUID) -> int:
    total = session.execute(
        select(func.coalesce(func.sum(DrawerEntry.amount_minor), 0)).where(
            DrawerEntry.shift_id == shift_id
        )
    ).scalar_one()
    return int(total)


def _snapshot(shift: Shift) -> dict[str, Any]:
    return {
        "till_id": str(shift.till_id),
        "user_id": str(shift.user_id),
        "business_day": shift.business_day.isoformat(),
        "opening_float_minor": shift.opening_float_minor,
        "closed_at": shift.closed_at.isoformat() if shift.closed_at else None,
        "counted_minor": shift.counted_minor,
        "expected_minor": shift.expected_minor,
        "variance_minor": shift.variance_minor,
    }


def open_shift(
    ctx: Ctx, *, opening_float_minor: int | None, counts: dict[int, int] | None
) -> Shift:
    till_id, user_id = _till(ctx), _user(ctx)
    if (opening_float_minor is None) == (counts is None):
        raise ValidationFailed(
            "Give either opening_float_minor or counts", code="float_input_invalid"
        )
    if counts is not None:
        amount = _counts_total(ctx, counts)
    else:
        assert opening_float_minor is not None
        amount = opening_float_minor
        if not 0 <= amount <= MAX_AMOUNT_MINOR:
            raise ValidationFailed("Invalid opening float", code="amount_invalid")
    session = ctx.session
    taken = session.execute(
        select(Shift.id).where(
            Shift.closed_at.is_(None), (Shift.till_id == till_id) | (Shift.user_id == user_id)
        )
    ).first()
    if taken is not None:
        raise Conflict("A shift is already open", code="shift_open")
    store = session.get(Store, ctx.store_id)
    if store is None:
        raise NotFound("Store not found")
    now = ctx.clock.now()
    shift = Shift(
        store_id=store.id,
        till_id=till_id,
        user_id=user_id,
        business_day=rules.business_day(now, store.timezone, store.business_day_cutoff),
        opened_at=now,
        opening_float_minor=amount,
        opening_counts={str(k): v for k, v in counts.items()} if counts is not None else None,
    )
    try:
        with session.begin_nested():  # a concurrent open trips the partial unique indexes
            session.add(shift)
            session.flush()
    except IntegrityError:
        raise Conflict("A shift is already open", code="shift_open") from None
    add_drawer_entry(ctx, shift, kind="float", amount_minor=amount)
    audit.record(
        ctx, action="shift.open", entity_type="shift", entity_id=shift.id, after=_snapshot(shift)
    )
    return shift


def _movement_by_key(ctx: Ctx, key: UUID) -> CashMovement | None:
    return ctx.session.execute(
        select(CashMovement)
        .where(CashMovement.idempotency_key == key)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _movement_replay(
    ctx: Ctx, found: CashMovement, *, kind: str, amount_minor: int, reason: str
) -> CashMovement:
    """The stored movement for a retry of the same request; any other use of the key is 409."""
    till_id = ctx.session.scalar(select(Shift.till_id).where(Shift.id == found.shift_id))
    same = till_id == ctx.till_id and (found.kind, found.amount_minor, found.reason) == (
        kind,
        amount_minor,
        reason,
    )
    if not same:
        raise Conflict(
            "This idempotency key was used for another cash movement",
            code="idempotency_conflict",
        )
    return found


def record_cash_movement(
    ctx: Ctx,
    *,
    idempotency_key: UUID,
    kind: str,
    amount_minor: int,
    reason: str,
    approval: ApprovalIn | None,
) -> tuple[CashMovement, bool]:
    """The movement, and whether this request recorded it (False: a retry of one recorded)."""
    if kind not in MOVEMENT_KINDS:
        raise ValidationFailed("Invalid cash movement kind", code="movement_kind_invalid")
    if not 0 < amount_minor <= MAX_AMOUNT_MINOR:
        raise ValidationFailed("Invalid amount", code="amount_invalid")
    reason = reason.strip()
    if not 1 <= len(reason) <= REASON_MAX:
        raise ValidationFailed("A reason of 1-200 characters is required", code="reason_invalid")
    refuse_card_text(reason)
    same = {"kind": kind, "amount_minor": amount_minor, "reason": reason}
    # A late retry gets the stored row even after the shift closed: look before any lock.
    early = _movement_by_key(ctx, idempotency_key)
    if early is not None:
        return _movement_replay(ctx, early, **same), False
    # Before any lock of ours: the approval check locks the approver's row in its own session.
    approved_by = authorize(ctx, Permission.TILL_CASH_MOVEMENT, approval)
    shift = require_own_shift(ctx, lock=True)
    existing = _movement_by_key(ctx, idempotency_key)  # under the shift lock: same till raced
    if existing is not None:
        return _movement_replay(ctx, existing, **same), False
    movement = CashMovement(
        shift_id=shift.id,
        idempotency_key=idempotency_key,
        kind=kind,
        amount_minor=amount_minor,
        reason=reason,
        created_by=_user(ctx),
        approved_by=approved_by,
        created_at=ctx.clock.now(),
    )
    try:
        with ctx.session.begin_nested():  # a key raced in from another till trips the unique key
            ctx.session.add(movement)
            ctx.session.flush()
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        found = _movement_by_key(ctx, idempotency_key)
        if constraint != MOVEMENT_KEY_CONSTRAINT or found is None:
            raise
        return _movement_replay(ctx, found, **same), False
    add_drawer_entry(
        ctx,
        shift,
        kind=kind,
        amount_minor=amount_minor if kind == "paid_in" else -amount_minor,
        reference=("cash_movement", movement.id),
    )
    audit.record(
        ctx,
        action=f"cash.{kind}",
        entity_type="cash_movement",
        entity_id=movement.id,
        after={"shift_id": str(shift.id), "kind": kind, "amount_minor": amount_minor},
        reason=reason,
        approved_by=approved_by,
    )
    return movement, True


def close_shift(
    ctx: Ctx, *, counts: dict[int, int] | None, counted_minor: int | None = None
) -> Shift:
    if (counts is None) == (counted_minor is None):
        raise ValidationFailed("Give either counts or counted_minor", code="count_input_invalid")
    if counted_minor is not None and not 0 <= counted_minor <= MAX_AMOUNT_MINOR:
        raise ValidationFailed("Invalid counted amount", code="amount_invalid")
    shift = require_own_shift(ctx, lock=True)
    if _till_has_open_basket(ctx.session, shift.till_id):
        raise Conflict("The till has an open basket", code="basket_open")
    counted = _counts_total(ctx, counts) if counts is not None else counted_minor
    assert counted is not None
    expected = expected_cash(ctx.session, shift.id)  # after the lock: no movement can slip in
    before = _snapshot(shift)
    shift.closed_at = ctx.clock.now()
    shift.closed_by = _user(ctx)
    shift.closing_counts = {str(k): v for k, v in counts.items()} if counts is not None else None
    shift.counted_minor = counted
    shift.expected_minor = expected
    shift.variance_minor = counted - expected
    ctx.session.flush()
    audit.record(
        ctx,
        action="shift.close",
        entity_type="shift",
        entity_id=shift.id,
        before=before,
        after=_snapshot(shift),
    )
    return shift


def _live_basket(ctx: Ctx, shift: Shift) -> bool:
    """An open basket on the till with a live line, or a basket suspended during this shift by
    its cashier that has not expired: either way somebody means to finish it."""
    if _till_has_open_basket(ctx.session, shift.till_id):
        return True
    return bool(
        ctx.session.scalar(
            select(Basket.id)
            .where(
                Basket.store_id == shift.store_id,
                Basket.status == "suspended",
                Basket.suspended_by == shift.user_id,
                Basket.suspended_at >= shift.opened_at,
                Basket.expires_at > ctx.clock.now(),
            )
            .limit(1)
        )
    )


def list_open_shifts(ctx: Ctx) -> list[tuple[Shift, str, str]]:
    """The store's open shifts with till code and cashier name, oldest first."""
    from supermarket.auth.models import User
    from supermarket.checkout.tills_models import Till

    rows = ctx.session.execute(
        select(Shift, Till.code, User.display_name)
        .join(Till, Till.id == Shift.till_id)
        .join(User, User.id == Shift.user_id)
        .where(Shift.store_id == ctx.store_id, Shift.closed_at.is_(None))
        .order_by(Shift.opened_at, Shift.id)
    ).all()
    return [(shift, code, name) for shift, code, name in rows]


def force_close_shift(
    ctx: Ctx,
    shift_id: UUID,
    *,
    counts: dict[int, int] | None,
    counted_minor: int | None,
    reason: str,
) -> Shift:
    """A supervisor closes a shift its cashier left open (ruling F-3), from a blind count.

    Lock order (ruling L1): the permission is checked by the route before anything here (there
    is no approval to authorize: the actor holds shifts.force_close), then the shift row FOR
    UPDATE; baskets are only read.
    """
    if (counts is None) == (counted_minor is None):
        raise ValidationFailed("Give either counts or counted_minor", code="count_input_invalid")
    if counted_minor is not None and not 0 <= counted_minor <= MAX_AMOUNT_MINOR:
        raise ValidationFailed("Invalid counted amount", code="amount_invalid")
    reason = reason.strip()
    if not 1 <= len(reason) <= REASON_MAX:
        raise ValidationFailed("A reason of 1-200 characters is required", code="reason_required")
    refuse_card_text(reason)
    shift = ctx.session.execute(
        select(Shift)
        .where(Shift.id == shift_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if shift is None or shift.store_id != ctx.store_id:
        raise NotFound("Shift not found")
    if shift.closed_at is not None:
        raise Conflict("The shift is already closed", code="shift_closed")
    if _live_basket(ctx, shift):
        raise Conflict("The till has a basket in progress", code="shift_has_basket")
    counted = _counts_total(ctx, counts) if counts is not None else counted_minor
    assert counted is not None
    expected = expected_cash(ctx.session, shift.id)  # after the lock: nothing can slip in
    before = _snapshot(shift)
    shift.closed_at = ctx.clock.now()
    shift.closed_by = _user(ctx)
    shift.closing_counts = {str(k): v for k, v in counts.items()} if counts is not None else None
    shift.counted_minor = counted
    shift.expected_minor = expected
    shift.variance_minor = counted - expected
    ctx.session.flush()
    audit.record(
        ctx,
        action="shift.force_close",
        entity_type="shift",
        entity_id=shift.id,
        before=before,
        after=_snapshot(shift) | {"closed_by": str(shift.closed_by)},
        reason=reason,
    )
    return shift
