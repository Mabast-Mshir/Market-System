"""Supervisor approval at the till: a holder of the permission vouches with their PIN."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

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

    It never commits or rolls back the caller's session: a failed attempt is recorded in its
    own short-lived session, so the counter survives the request's rollback. The PIN is never
    logged, audited or echoed. A successful approval does not reset the approver's failure counter;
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
    max_failures, lockout_minutes = _lockout(ctx)
    # A separate short-lived session on the same engine: the failed attempt (and any lock) is
    # committed on its own, and the caller's transaction is never committed, rolled back or
    # have its locks released.
    with Session(ctx.session.get_bind()) as own:
        approver = own.execute(
            select(User).where(User.username == approval.username.strip().lower()).with_for_update()
        ).scalar_one_or_none()
        # One Argon2 verify whether or not the approver exists or has a PIN.
        pin_ok = auth.verify_or_dummy(approver.pin_hash if approver else None, approval.pin)
        approver_id: UUID | None = None
        if approver is not None and approver.id != ctx.actor.user_id:
            allowed = auth.register_attempt(
                own,
                ctx.clock,
                max_failures=max_failures,
                lockout_minutes=lockout_minutes,
                user=approver,
                secret_ok=pin_ok,
                reset_on_success=False,
            )
            if (
                allowed
                and approver.store_id == ctx.store_id
                and str(permission) in auth.permissions_for_role(own, approver.role_code)
            ):
                approver_id = approver.id
        own.commit()  # only writes something when a counter changed
    if approver_id is None:
        raise _invalid()
    return approver_id
