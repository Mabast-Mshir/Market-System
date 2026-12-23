from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request, UploadFile
from pydantic import AwareDatetime, BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.core.upload_limit import read_limited
from supermarket.pricing import price_lists as service
from supermarket.pricing.price_lists import PriceListCheck, PriceListResult, UpcomingPage

router = APIRouter(prefix="/api", tags=["price lists"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
EditCtx = Annotated[Ctx, Depends(require(Permission.PRICES_EDIT), scope="function")]


class CancelBatchOut(BaseModel):
    cancelled: int


def _data(request: Request, file: UploadFile) -> bytes:
    return read_limited(file, request.app.state.settings.max_upload_mb * 1024 * 1024)


@router.post("/price-lists/check", response_model=PriceListCheck)
def check_price_list(request: Request, file: UploadFile, ctx: EditCtx) -> PriceListCheck:
    return service.check_price_list(ctx, _data(request, file))


@router.post("/price-lists/apply", response_model=PriceListResult)
def apply_price_list(
    request: Request,
    file: UploadFile,
    batch_id: Annotated[UUID, Form()],
    expected_rows: Annotated[int, Form()],
    ctx: EditCtx,
) -> PriceListResult:
    return service.apply_price_list(
        ctx,
        _data(request, file),
        batch_id=batch_id,
        expected_rows=expected_rows,
        filename=file.filename or "",
    )


@router.post("/price-lists/{batch_id}/cancel")
def cancel_price_list(batch_id: UUID, ctx: EditCtx) -> CancelBatchOut:
    return CancelBatchOut(cancelled=service.cancel_batch(ctx, batch_id))


@router.get("/prices/upcoming", response_model=UpcomingPage)
def upcoming_prices(
    ctx: ViewCtx,
    from_: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: AwareDatetime | None = None,
    cursor: str | None = None,
) -> UpcomingPage:
    return service.upcoming_prices(ctx, from_=from_, to=to, cursor=cursor)
