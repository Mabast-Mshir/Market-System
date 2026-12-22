"""Supervisor approval at the till: a holder of the permission vouches with their PIN."""

from uuid import UUID

from psycopg.errors import LockNotAvailable
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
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


def _required(permission: Permission) -> PermissionDenied:
    return PermissionDenied(
        "Supervisor approval is required",
        code="approval_required",
        details={"permission": str(permission)},
    )


def authorize(
    ctx: Ctx, permission: Permission, approval: ApprovalIn | None, *, escalate: bool = False
) -> UUID | None:
    """None when the actor holds `permission`; otherwise the approving supervisor's id.

    With `escalate`, an approver whose PIN is right but who lacks `permission` is answered
    approval_required (naming it), so the till can ask someone more senior; the caller uses it
    only where the same approval has already been checked for a lesser permission (refunds),
    so it reveals nothing new about the PIN. Otherwise any refusal is approval_invalid.

    It never commits or rolls back the caller's session: a failed attempt is recorded in its
    own short-lived session, so the counter survives the request's rollback. The PIN is never
    logged, audited or echoed. Callers must not hold a FOR UPDATE / FOR NO KEY UPDATE lock on
    the approver's users row (the attempt would time out and be refused after 2 s); plain
    inserts referencing the approver are fine. A successful approval does not reset the
    approver's failure counter; only their own login does.
    """
    if ctx.till_id is None:
        raise PermissionDenied("This needs a till session", code="till_required")
    if permission in ctx.permissions:
        return None
    if approval is None:
        raise _required(permission)
    max_failures, lockout_minutes = _lockout(ctx)
    username = approval.username.strip().lower()
    # A separate short-lived session on the same engine: the failed attempt (and any lock) is
    # committed on its own; the caller's transaction is never committed, rolled back or
    # have its locks released.
    with Session(ctx.session.get_bind()) as own:
        # Resolve the approver WITHOUT locking, so a refusal that changes nothing takes no lock.
        found = own.execute(
            select(User.id, User.pin_hash).where(User.username == username)
        ).one_or_none()
        # One Argon2 verify whether or not the approver exists or has a PIN.
        pin_ok = auth.verify_or_dummy(found.pin_hash if found else None, approval.pin)
        if found is None or found.id == ctx.actor.user_id:
            raise _invalid()  # unknown approver, or approving oneself: nothing to count
        try:
            # FOR NO KEY UPDATE does not conflict with the FOR KEY SHARE the caller's own
            # inserts take on this row (FKs to users); the timeout bounds any other conflict.
            own.execute(text("SET LOCAL lock_timeout = '2s'"))
            approver = own.execute(
                select(User)
                .where(User.id == found.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            ).scalar_one()
            allowed = auth.register_attempt(
                own,
                ctx.clock,
                max_failures=max_failures,
                lockout_minutes=lockout_minutes,
                user=approver,
                secret_ok=pin_ok,
                reset_on_success=False,
            )
            valid = allowed and approver.store_id == ctx.store_id
            holds = valid and str(permission) in auth.permissions_for_role(own, approver.role_code)
            approver_id = approver.id if holds else None
            own.commit()  # only writes something when a counter changed
        except OperationalError as exc:
            if not isinstance(exc.orig, LockNotAvailable):
                raise
            # The approver's row is locked by someone else (possibly the caller itself). The
            # attempt cannot be counted, which is acceptable: refuse rather than hang.
            own.rollback()
            raise _invalid() from None
    if approver_id is None:
        raise _required(permission) if escalate and valid else _invalid()
    return approver_id
