from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.ops.jobs import JOB_SCHEDULE

router = APIRouter(prefix="/api/ops", tags=["ops"])

ManageCtx = Annotated[Ctx, Depends(require(Permission.SETTINGS_MANAGE), scope="function")]

# One pass over the log: per job, its latest run (time, outcome, detail), its last success,
# and whether the latest run that says so had an offsite target (a failure's detail may not).
_STATUS_SQL = text(
    """
    SELECT job,
           max(started_at) AS last_run_at,
           max(started_at) FILTER (WHERE ok) AS last_ok_at,
           (array_agg(ok ORDER BY started_at DESC, id DESC))[1] AS last_ok,
           (array_agg(detail ORDER BY started_at DESC, id DESC))[1] AS detail,
           (array_agg((detail->>'target_configured')::boolean ORDER BY started_at DESC, id DESC)
              FILTER (WHERE jsonb_typeof(detail->'target_configured') = 'boolean'))[1]
              AS target_configured
    FROM ops_job_runs
    WHERE job = ANY(:jobs)
    GROUP BY job
    """
)


class JobStatus(BaseModel):
    name: str
    last_run_at: datetime | None
    last_ok_at: datetime | None
    last_ok: bool | None
    stale: bool
    detail: dict[str, Any] | None


class StatusOut(BaseModel):
    jobs: list[JobStatus]


@router.get("/status", response_model=StatusOut)
def ops_status(ctx: ManageCtx) -> StatusOut:
    now = ctx.clock.now()
    runs = {
        row.job: row for row in ctx.session.execute(_STATUS_SQL, {"jobs": list(JOB_SCHEDULE)}).all()
    }
    statuses = []
    for name, spec in JOB_SCHEDULE.items():
        row = runs.get(name)
        last_ok_at = row.last_ok_at if row else None
        stale_after = spec.stale_after_given(bool(row and row.target_configured))
        statuses.append(
            JobStatus(
                name=name,
                last_run_at=row.last_run_at if row else None,
                last_ok_at=last_ok_at,
                last_ok=row.last_ok if row else None,
                stale=stale_after is not None
                and (last_ok_at is None or now - last_ok_at > stale_after),
                detail=row.detail if row else None,
            )
        )
    return StatusOut(jobs=statuses)
