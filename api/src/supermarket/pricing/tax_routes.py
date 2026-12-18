from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.pricing import tax_service

router = APIRouter(prefix="/api", tags=["tax"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
ManageCtx = Annotated[Ctx, Depends(require(Permission.TAX_MANAGE), scope="function")]


class CreateTaxClassBody(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    rate_percent: str


class ScheduleRateBody(BaseModel):
    rate_percent: str
    effective_from: AwareDatetime | None = None


@router.get("/tax-classes")
def list_tax_classes(ctx: ViewCtx) -> list[dict]:
    return tax_service.list_tax_classes(ctx.session, ctx.clock.now())


@router.post("/tax-classes", status_code=201)
def create_tax_class(body: CreateTaxClassBody, ctx: ManageCtx) -> dict:
    tc = tax_service.create_tax_class(
        ctx, code=body.code, name=body.name, rate_percent=body.rate_percent
    )
    return {"code": tc.code, "name": tc.name}


@router.post("/tax-classes/{code}/rates", status_code=201)
def schedule_rate(code: str, body: ScheduleRateBody, ctx: ManageCtx) -> dict:
    rate = tax_service.schedule_rate(
        ctx, code, rate_percent=body.rate_percent, effective_from=body.effective_from
    )
    return {"rate_bp": rate.rate_bp, "effective_from": rate.effective_from}
