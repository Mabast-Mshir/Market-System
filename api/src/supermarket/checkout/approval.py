"""Supervisor approval at the till: a holder of the permission vouches with their PIN."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select

from supermarket.auth import service as auth
from supermarket.auth.models import User
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.errors import PermissionDenied
from supermarket.core.settings import Settings


class ApprovalIn(BaseModel):
    """A supervisor's credentials; reused by every guarded request body."""

    username: str
    pin: str


def _invalid() -> PermissionDenied:
    return PermissionDenied("The approval was refused", code="approval_invalid")


def _lockout(ctx: Ctx) -> tuple[int, int]:
    if ctx.settings is not None:
        return ctx.settings.login_max_failures, ctx.settings.login_lockout_minutes
    fields = Settings.model_fields
    return fields["login_max_failures"].default, fields["login_lockout_minutes"].default


def authorize(ctx: Ctx, permission: Permission, approval: ApprovalIn | None) -> UUID | None:
    """None when the actor holds `permission`; otherwise the approving supervisor's id.

    Call it before any other write in the request: a refused approval commits the failed-PIN
    counter (the request itself is then rolled back by the raise). The PIN is never logged,
    audited or echoed. A successful approval does not reset the approver's failure counter;
    only their own login does.
    """
    if ctx.till_id is None:
        raise PermissionDenied("This needs a till session", code="till_required")
    if permission in ctx.permissions:
        return None
    if approval is None:
        raise PermissionDenied(
            "Supervisor approval is required",
            code="approval_required",
            details={"permission": str(permission)},
        )
    session = ctx.session
    approver = session.execute(
        select(User).where(User.username == approval.username.strip().lower()).with_for_update()
    ).scalar_one_or_none()
    # One Argon2 verify whether or not the approver exists or has a PIN.
    pin_ok = auth.verify_or_dummy(approver.pin_hash if approver else None, approval.pin)
    allowed = False
    if approver is not None and approver.id != ctx.actor.user_id:
        max_failures, lockout_minutes = _lockout(ctx)
        allowed = auth.register_attempt(
            session,
            ctx.clock,
            max_failures=max_failures,
            lockout_minutes=lockout_minutes,
            user=approver,
            secret_ok=pin_ok,
            reset_on_success=False,
        )
        allowed = (
            allowed
            and approver.store_id == ctx.store_id
            and str(permission) in auth.permissions_for_role(session, approver.role_code)
        )
    if not allowed:
        session.commit()  # keep the failure counter: the raise below rolls the request back
        raise _invalid()
    return approver.id
