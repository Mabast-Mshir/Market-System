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


@router.get(
    "/z",
    response_model=ZReport,
    description=(
        "Z report for a business day, one till or the whole store. Cash and shifts follow "
        "shifts.business_day; sales, refunds and tenders follow their own business_day, so a "
        "shift running past the cut-off can differ between the two: such shifts have "
        "spans_cutoff true and are counted in shifts_spanning_cutoff."
    ),
)
def get_z_report(ctx: ReportCtx, business_day: date, till_id: UUID | None = None) -> ZReport:
    assert ctx.store_id is not None
    return z_report(ctx.session, ctx.store_id, business_day, till_id, now=ctx.clock.now())
