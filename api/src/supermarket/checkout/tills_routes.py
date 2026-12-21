from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.checkout import tills_service as service
from supermarket.checkout.tills_models import Till
from supermarket.core.context import Ctx
from supermarket.core.db import SessionDep
from supermarket.core.errors import NotFound
from supermarket.stores.models import Store

router = APIRouter(tags=["tills"])

TILL_COOKIE = "sm_till"
TEN_YEARS = 10 * 365 * 24 * 3600

ManageCtx = Annotated[Ctx, Depends(require(Permission.TILLS_MANAGE), scope="function")]


class TillOut(BaseModel):
    id: UUID
    code: str
    name: str
    is_active: bool
    has_device: bool
    device_registered_at: datetime | None


class TillCreate(BaseModel):
    code: str
    name: str


class TillPatch(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class DeviceTill(BaseModel):
    id: UUID
    code: str
    name: str


class DeviceStore(BaseModel):
    id: UUID
    name: str
    currency_code: str
    currency_exponent: int
    default_locale: str


class DeviceOut(BaseModel):
    till: DeviceTill
    store: DeviceStore


def till_out(t: Till) -> TillOut:
    return TillOut(
        id=t.id,
        code=t.code,
        name=t.name,
        is_active=t.is_active,
        has_device=t.device_token_hash is not None,
        device_registered_at=t.device_registered_at,
    )


@router.get("/api/tills")
def list_tills(ctx: ManageCtx) -> list[TillOut]:
    return [till_out(t) for t in service.list_tills(ctx)]


@router.post("/api/tills", status_code=201)
def create_till(body: TillCreate, ctx: ManageCtx) -> TillOut:
    return till_out(service.create_till(ctx, code=body.code, name=body.name))


@router.patch("/api/tills/{till_id}")
def patch_till(till_id: UUID, body: TillPatch, ctx: ManageCtx) -> TillOut:
    return till_out(service.update_till(ctx, till_id, name=body.name, is_active=body.is_active))


@router.post("/api/tills/{till_id}/register-device")
def register_device(till_id: UUID, request: Request, ctx: ManageCtx) -> JSONResponse:
    token = service.register_device(ctx, till_id)
    till = service.get_till(ctx, till_id)
    response = JSONResponse(content=till_out(till).model_dump(mode="json"))
    response.set_cookie(
        TILL_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=request.app.state.settings.cookie_secure,
        path="/api",
        max_age=TEN_YEARS,
    )
    return response


@router.get("/api/till/device")
def till_device(request: Request, session: SessionDep) -> DeviceOut:
    till = service.till_for_device(session, request.cookies.get(TILL_COOKIE))
    if till is None:
        raise NotFound("Not a till", code="not_a_till")
    store = session.get(Store, till.store_id)
    assert store is not None
    return DeviceOut(
        till=DeviceTill(id=till.id, code=till.code, name=till.name),
        store=DeviceStore(
            id=store.id,
            name=store.name,
            currency_code=store.currency_code,
            currency_exponent=store.currency_exponent,
            default_locale=store.default_locale,
        ),
    )
