from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.checkout import settings_service as service
from supermarket.checkout.settings_models import CheckoutSettings
from supermarket.checkout.settings_service import CheckoutSettingsPatch, TenderIn
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound

router = APIRouter(prefix="/api/settings/checkout", tags=["settings"])

ReadCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.TILL_SELL, Permission.SETTINGS_MANAGE), scope="function"),
]
ManageCtx = Annotated[Ctx, Depends(require(Permission.SETTINGS_MANAGE), scope="function")]


class CheckoutSettingsOut(BaseModel):
    tax_rounding: str
    cash_rounding_minor: int
    denominations: list[int]
    tenders: list[TenderIn]
    refund_limit_minor: int | None
    price_override_max_bp: int
    blind_close: bool
    till_idle_lock_minutes: int
    receipt_header: dict[str, str]
    scale_layouts: list[dict[str, Any]]
    markdown_prefix: str
    markdown_max_bp: int
    markdown_label_size: str
    shelf_label_sheet: str
    loyalty_enabled: bool
    earn_points: int
    earn_per_minor: int
    redeem_points: int
    redeem_value_minor: int
    min_redeem_points: int
    points_expiry_months: int
    gift_card_min_load_minor: int
    gift_card_max_balance_minor: int
    gift_card_reload: bool
    gift_card_expiry_months: int
    store_credit_refunds: str
    store_credit_expiry_months: int
    receipt_email_enabled: bool
    reorder_sales_days: int
    reorder_cover_days: int
    expiry_alert_days: int


def settings_out(row: CheckoutSettings) -> CheckoutSettingsOut:
    return CheckoutSettingsOut.model_validate(service.snapshot(row))


@router.get("")
def get_settings(ctx: ReadCtx) -> CheckoutSettingsOut:
    if ctx.store_id is None:
        raise NotFound("Checkout settings not found")
    return settings_out(service.get_checkout_settings(ctx.session, ctx.store_id))


@router.put("")
def put_settings(body: CheckoutSettingsPatch, ctx: ManageCtx) -> CheckoutSettingsOut:
    return settings_out(service.update_checkout_settings(ctx, body))
