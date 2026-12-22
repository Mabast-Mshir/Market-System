from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from supermarket.auth import service
from supermarket.auth.permissions import TILL_SESSION_PERMISSIONS, Permission
from supermarket.core.clock import Clock, get_clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import SessionDep
from supermarket.core.errors import NotAuthenticated, PermissionDenied

COOKIE_NAME = "sm_session"
TILL_COOKIE = "sm_till"  # the registered till device (see checkout/tills_routes.py)
# Sent by the web client's background polls (ops banner): they must not keep a session alive.
BACKGROUND_POLL_HEADER = "X-Background-Poll"


def current_ctx(
    request: Request, session: SessionDep, clock: Annotated[Clock, Depends(get_clock)]
) -> Ctx:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise NotAuthenticated("Authentication required")
    settings = request.app.state.settings
    user, found = service.authenticate_session(session, clock, settings, token)
    till_id = None
    if found.till_id is not None:
        # A till session only works on the till's own registered device, while it is active.
        # Checked before the session slides, so a refused request keeps the session idle.
        from supermarket.checkout.tills_service import till_for_device

        till = till_for_device(session, request.cookies.get(TILL_COOKIE))
        if till is None or till.id != found.till_id:
            raise NotAuthenticated("Authentication required")
        till_id = till.id
    if request.headers.get(BACKGROUND_POLL_HEADER) != "1":
        service.touch_session(session, clock, found)
    permissions = service.permissions_for_role(session, user.role_code)
    if till_id is not None:
        permissions &= {str(p) for p in TILL_SESSION_PERMISSIONS}
    return Ctx(
        session=session,
        clock=clock,
        actor=Actor(user.id, user.username, "till" if till_id else "backoffice"),
        store_id=user.store_id,
        permissions=permissions,
        till_id=till_id,
        settings=settings,
    )


CtxDep = Annotated[Ctx, Depends(current_ctx, scope="function")]


def require(*perms: Permission) -> Callable[..., Ctx]:
    def dependency(ctx: CtxDep) -> Ctx:
        missing = [str(p) for p in perms if p not in ctx.permissions]
        if missing:
            raise PermissionDenied("Permission denied", details={"missing": missing})
        return ctx

    return dependency


def require_any(*perms: Permission) -> Callable[..., Ctx]:
    def dependency(ctx: CtxDep) -> Ctx:
        if not any(p in ctx.permissions for p in perms):
            raise PermissionDenied(
                "Permission denied", details={"missing_any_of": [str(p) for p in perms]}
            )
        return ctx

    return dependency


def require_till(*perms: Permission) -> Callable[..., Ctx]:
    """Like `require`, but the request must come from a till session (a till ctx)."""
    inner = require(*perms)

    def dependency(ctx: Annotated[Ctx, Depends(inner, scope="function")]) -> Ctx:
        if ctx.till_id is None:
            raise PermissionDenied("This needs a till session", code="till_required")
        return ctx

    return dependency
