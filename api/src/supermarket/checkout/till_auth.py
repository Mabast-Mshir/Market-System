"""Till PIN login."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth import service as auth
from supermarket.auth.deps import TILL_COOKIE
from supermarket.auth.models import User
from supermarket.auth.permissions import TILL_SESSION_PERMISSIONS, Permission
from supermarket.auth.routes import MeOut, me_body, set_session_cookie
from supermarket.checkout.tills_models import Till
from supermarket.checkout.tills_service import till_for_device
from supermarket.core.clock import Clock, get_clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import SessionDep
from supermarket.core.error_handlers import error_body
from supermarket.core.errors import PermissionDenied
from supermarket.core.settings import Settings

router = APIRouter(prefix="/api/till", tags=["till"])


class PinLoginBody(BaseModel):
    username: str
    pin: str


def till_login(
    session: Session,
    clock: Clock,
    settings: Settings,
    *,
    device_token: str | None,
    username: str,
    pin: str,
) -> tuple[auth.LoginResult, Till]:
    """PIN sign-in on a registered till. Bad credentials return ok=False (the caller must
    commit the counters); the same lockout counters as password login apply."""
    till = till_for_device(session, device_token)
    if till is None:
        raise PermissionDenied("This device is not a registered till", code="not_a_till")
    user = session.execute(
        select(User).where(User.username == username.strip().lower()).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        pin_ok = auth.verify_or_dummy(None, pin)
    else:
        pin_ok = auth.verify_or_dummy(user.pin_hash, pin)  # no PIN: dummy verify, like wrong
    if user is None or not auth.register_attempt(
        session,
        clock,
        max_failures=settings.login_max_failures,
        lockout_minutes=settings.login_lockout_minutes,
        user=user,
        secret_ok=pin_ok,
        reset_on_success=False,
    ):
        return auth.LoginResult(ok=False), till
    if user.store_id != till.store_id or (
        str(Permission.TILL_SELL) not in auth.permissions_for_role(session, user.role_code)
    ):
        # Answered exactly like a wrong PIN, so the till does not confirm that the PIN was
        # right; the real reason is kept in the audit log for whoever looks into it. It also
        # counts toward the lockout exactly like a wrong PIN, or the lockout itself would tell
        # a right guess from a wrong one.
        auth.register_attempt(
            session,
            clock,
            max_failures=settings.login_max_failures,
            lockout_minutes=settings.login_lockout_minutes,
            user=user,
            secret_ok=False,
            reset_on_success=False,
        )
        audit.record(
            Ctx(
                session=session,
                clock=clock,
                actor=Actor(user.id, user.username, "till"),
                store_id=till.store_id,
                till_id=till.id,
            ),
            action="auth.till_login_refused",
            entity_type="user",
            entity_id=user.id,
            reason="till_not_allowed",
        )
        return auth.LoginResult(ok=False), till
    user.failed_login_count = 0
    user.locked_until = None
    token = auth.new_session(session, clock, settings, user, till_id=till.id)
    return auth.LoginResult(ok=True, token=token, user=user), till


@router.post("/login", response_model=MeOut)
def login(
    body: PinLoginBody,
    request: Request,
    response: Response,
    session: SessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
) -> MeOut | JSONResponse:
    settings = request.app.state.settings
    result, till = till_login(
        session,
        clock,
        settings,
        device_token=request.cookies.get(TILL_COOKIE),
        username=body.username,
        pin=body.pin,
    )
    if not result.ok or result.user is None or result.token is None:
        # Returned, not raised: the session must commit the failure counters.
        return JSONResponse(
            status_code=401,
            content=error_body("invalid_credentials", "Invalid username or PIN", None),
        )
    # What this session can do: the role's permissions narrowed to a till session's (M5).
    allowed = {str(p) for p in TILL_SESSION_PERMISSIONS}
    permissions = auth.permissions_for_role(session, result.user.role_code) & allowed
    set_session_cookie(response, result.token, settings)
    return me_body(session, result.user, permissions, till)
