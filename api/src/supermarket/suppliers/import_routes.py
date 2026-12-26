"""Import and export of supplier products and stock levels (suppliers/supply_csv.py)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.db import get_session
from supermarket.core.errors import ValidationFailed
from supermarket.core.upload_limit import read_limited
from supermarket.stores.service import get_store
from supermarket.suppliers import supply_csv as service
from supermarket.suppliers.supply_csv import SupplyCheck, SupplyImportResult

router = APIRouter(prefix="/api/supply", tags=["suppliers"])

UPLOAD_PATHS = ("/api/supply/import/check", "/api/supply/import/apply")
ManageCtx = Annotated[Ctx, Depends(require(Permission.SUPPLIERS_MANAGE), scope="function")]
# The request's own session closes when the route returns, before the body is sent; this one
# stays open until the last part of the export has gone out. It only reads.
StreamSession = Annotated[Session, Depends(get_session, scope="request")]


def _data(request: Request, file: UploadFile) -> bytes:
    return read_limited(file, request.app.state.settings.max_upload_mb * 1024 * 1024)


@router.post("/import/check", response_model=SupplyCheck)
def check_supply(request: Request, file: UploadFile, ctx: ManageCtx) -> SupplyCheck:
    return service.check_supply(ctx, _data(request, file))


@router.post("/import/apply", response_model=SupplyImportResult)
def apply_supply(
    request: Request,
    file: UploadFile,
    batch_id: Annotated[UUID, Form()],
    expected_rows: Annotated[int, Form()],
    ctx: ManageCtx,
) -> SupplyImportResult:
    return service.apply_supply(
        ctx,
        _data(request, file),
        batch_id=batch_id,
        expected_rows=expected_rows,
        filename=file.filename or "",
    )


@router.get("/export", response_class=StreamingResponse)
def export_supply(ctx: ManageCtx, session: StreamSession) -> StreamingResponse:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    # plain values: an object of ctx.session is of no use once that session has committed
    exponent = get_store(ctx.session, ctx.store_id).currency_exponent
    return StreamingResponse(
        service.export_supply(
            session,
            store_id=ctx.store_id,
            currency_exponent=exponent,
            columns=service.export_columns(ctx),
        ),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="supply.csv"'},
    )
