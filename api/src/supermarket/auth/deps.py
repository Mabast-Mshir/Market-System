from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from supermarket.auth import service
from supermarket.auth.permissions import Permission
from supermarket.core.clock import Clock, get_clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import SessionDep
from supermarket.core.errors import NotAuthenticated, PermissionDenied

COOKIE_NAME = "sm_session"
# Sent by the web client's background polls (ops banner): they must not keep a session alive.
BACKGROUND_POLL_HEADER = "X-Background-Poll"


def current_ctx(
    request: Request, session: SessionDep, clock: Annotated[Clock, Depends(get_clock)]
) -> Ctx:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise NotAuthenticated("Authentication required")
    user = service.authenticate(
        session,
        clock,
        request.app.state.settings,
        token,
        touch=request.headers.get(BACKGROUND_POLL_HEADER) != "1",
    )
    return Ctx(
        session=session,
        clock=clock,
        actor=Actor(user.id, user.username, "backoffice"),
        store_id=user.store_id,
        permissions=service.permissions_for_role(session, user.role_code),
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
