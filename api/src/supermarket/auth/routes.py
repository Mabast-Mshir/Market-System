from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from supermarket.auth import service
from supermarket.auth.deps import COOKIE_NAME, CtxDep
from supermarket.auth.models import User
from supermarket.checkout.tills_models import Till
from supermarket.core.clock import Clock, get_clock
from supermarket.core.db import SessionDep
from supermarket.core.error_handlers import error_body
from supermarket.stores.models import Store

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


def me_body(session, user: User, permissions: frozenset[str], till=None) -> dict:
    store = session.get(Store, user.store_id)
    return {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role_code,
        "permissions": sorted(permissions),
        "store": {
            "id": str(store.id),
            "code": store.code,
            "name": store.name,
            "currency_code": store.currency_code,
            "currency_exponent": store.currency_exponent,
            "default_locale": store.default_locale,
            "prices_include_tax": store.prices_include_tax,
            "timezone": store.timezone,
        },
        "till": {"id": str(till.id), "code": till.code, "name": till.name} if till else None,
    }


def set_session_cookie(response: Response, token: str, settings) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
        path="/api",
    )


@router.post("/login")
def login(
    body: LoginBody,
    request: Request,
    session: SessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
) -> JSONResponse:
    settings = request.app.state.settings
    result = service.login(session, clock, settings, username=body.username, password=body.password)
    if not result.ok or result.user is None or result.token is None:
        # Returned, not raised: the session must commit the failure counters.
        return JSONResponse(
            status_code=401,
            content=error_body("invalid_credentials", "Invalid username or password", None),
        )
    permissions = service.permissions_for_role(session, result.user.role_code)
    response = JSONResponse(content=me_body(session, result.user, permissions))
    set_session_cookie(response, result.token, settings)
    return response


@router.post("/logout", status_code=204)
def logout(request: Request, session: SessionDep, clock: Annotated[Clock, Depends(get_clock)]):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        service.revoke_session(session, clock, token)
    response = Response(status_code=204)
    response.delete_cookie(COOKIE_NAME, path="/api")
    return response


@router.get("/me")
def me(ctx: CtxDep) -> dict:
    user = ctx.session.get(User, ctx.actor.user_id)
    till = ctx.session.get(Till, ctx.till_id) if ctx.till_id else None
    return me_body(ctx.session, user, ctx.permissions, till)
