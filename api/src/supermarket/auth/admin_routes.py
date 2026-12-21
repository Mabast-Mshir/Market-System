from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from supermarket.auth import service
from supermarket.auth.deps import current_ctx, require
from supermarket.auth.models import User
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.errors import PermissionDenied

router = APIRouter(prefix="/api", tags=["administration"])

UsersCtx = Annotated[Ctx, Depends(require(Permission.USERS_MANAGE), scope="function")]


def _users_or_roles(ctx: Annotated[Ctx, Depends(current_ctx, scope="function")]) -> Ctx:
    if not ({Permission.USERS_MANAGE, Permission.ROLES_MANAGE} & ctx.permissions):
        raise PermissionDenied(
            "Permission denied",
            details={"missing": [str(Permission.USERS_MANAGE), str(Permission.ROLES_MANAGE)]},
        )
    return ctx


RolesOrUsersCtx = Annotated[Ctx, Depends(_users_or_roles, scope="function")]
RolesCtx = Annotated[Ctx, Depends(require(Permission.ROLES_MANAGE), scope="function")]


class CreateUserBody(BaseModel):
    username: str
    display_name: str
    password: str
    role_code: str


class UpdateUserBody(BaseModel):
    display_name: str | None = None
    role_code: str | None = None
    is_active: bool | None = None
    unlock: Literal[True] | None = None


class PasswordBody(BaseModel):
    new_password: str


class PinBody(BaseModel):
    pin: str


class PermissionsBody(BaseModel):
    permissions: list[str]


def _user_out(ctx: Ctx, user: User) -> dict:
    return {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role_code,
        "is_active": user.is_active,
        "locked": service.is_locked(user, ctx.clock.now()),
    }


@router.get("/users")
def list_users(ctx: UsersCtx) -> list[dict]:
    return [_user_out(ctx, u) for u in service.list_users(ctx)]


@router.post("/users", status_code=201)
def create_user(body: CreateUserBody, ctx: UsersCtx) -> dict:
    user = service.create_user(
        ctx,
        username=body.username,
        display_name=body.display_name,
        password=body.password,
        role_code=body.role_code,
    )
    return _user_out(ctx, user)


@router.patch("/users/{user_id}")
def update_user(user_id: UUID, body: UpdateUserBody, ctx: UsersCtx) -> dict:
    user = service.update_user(
        ctx,
        user_id,
        display_name=body.display_name,
        role_code=body.role_code,
        is_active=body.is_active,
        unlock=bool(body.unlock),
    )
    return _user_out(ctx, user)


@router.post("/users/{user_id}/password", status_code=204)
def reset_password(user_id: UUID, body: PasswordBody, ctx: UsersCtx) -> Response:
    service.reset_password(ctx, user_id, new_password=body.new_password)
    return Response(status_code=204)


@router.put("/users/{user_id}/pin", status_code=204)
def set_pin(user_id: UUID, body: PinBody, ctx: UsersCtx) -> Response:
    service.set_pin(ctx, user_id, body.pin)
    return Response(status_code=204)


@router.get("/roles")
def list_roles(ctx: RolesOrUsersCtx) -> list[dict]:
    return [
        {"code": role.code, "name": role.name, "permissions": permissions}
        for role, permissions in service.list_roles(ctx.session)
    ]


@router.put("/roles/{code}/permissions")
def set_permissions(code: str, body: PermissionsBody, ctx: RolesCtx) -> dict:
    permissions = service.set_role_permissions(ctx, code, body.permissions)
    return {"code": code, "permissions": permissions}


@router.get("/permissions")
def list_permissions(ctx: RolesCtx) -> list[str]:
    return sorted(str(p) for p in Permission)
