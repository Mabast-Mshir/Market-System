from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.reports.z_report import ZReport, z_report

router = APIRouter(prefix="/api/reports", tags=["reports"])

ReportCtx = Annotated[Ctx, Depends(require(Permission.REPORTS_VIEW), scope="function")]


@router.get("/z", response_model=ZReport)
def get_z_report(ctx: ReportCtx, business_day: date, till_id: UUID | None = None) -> ZReport:
    assert ctx.store_id is not None
    return z_report(ctx.session, ctx.store_id, business_day, till_id)
