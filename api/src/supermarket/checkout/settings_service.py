import re
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.checkout.rules import Rounding
from supermarket.checkout.scale import parse_layouts
from supermarket.checkout.settings_models import CheckoutSettings
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR

_TENDER_CODE = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
_TENDER_KINDS = ("cash", "recorded", "points", "gift_card", "store_credit")
# When a refund may go to a store credit note: never, only without a receipt, or always.
STORE_CREDIT_REFUNDS = ("off", "no_receipt", "always")
HEADER_KEYS = ("legal_name", "address", "tax_id", "phone", "footer")
HEADER_MAX = 200
_INT_MAX = 2**31 - 1
_MARKDOWN_PREFIX = re.compile(r"2[0-9]", re.ASCII)
MARKDOWN_LABEL_SIZES = ("58x40", "50x30", "40x30")
# A4 sheets, columns x rows: 70x37, 70x42.4, 99.1x38.1 and 48.5x25.4 mm labels.
SHELF_LABEL_SHEETS = ("a4_3x8", "a4_3x7", "a4_2x7", "a4_4x10")


class TenderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    kind: str
    label: dict[str, str]
    requires_reference: bool = False


class CheckoutSettingsPatch(BaseModel):
    """Only the fields that are sent change; `refund_limit_minor: null` clears the limit."""

    model_config = ConfigDict(extra="forbid")

    tax_rounding: str | None = None
    cash_rounding_minor: int | None = None
    denominations: list[int] | None = None
    tenders: list[TenderIn] | None = None
    refund_limit_minor: int | None = None
    price_override_max_bp: int | None = None
    blind_close: bool | None = None
    till_idle_lock_minutes: int | None = None
    receipt_header: dict[str, str] | None = None
    scale_layouts: list[dict[str, Any]] | None = None
    markdown_prefix: str | None = None
    markdown_max_bp: int | None = None
    markdown_label_size: str | None = None
    shelf_label_sheet: str | None = None
    loyalty_enabled: bool | None = None
    earn_points: int | None = None
    earn_per_minor: int | None = None
    redeem_points: int | None = None
    redeem_value_minor: int | None = None
    min_redeem_points: int | None = None
    points_expiry_months: int | None = None
    gift_card_min_load_minor: int | None = None
    gift_card_max_balance_minor: int | None = None
    gift_card_reload: bool | None = None
    gift_card_expiry_months: int | None = None
    store_credit_refunds: str | None = None
    store_credit_expiry_months: int | None = None
    receipt_email_enabled: bool | None = None
    reorder_sales_days: int | None = None
    reorder_cover_days: int | None = None
    expiry_alert_days: int | None = None


# Loyalty field ranges (the migration's CHECKs say the same).
LOYALTY_RANGES = {
    "earn_points": (1, 1000),
    "earn_per_minor": (1, MAX_AMOUNT_MINOR),
    "redeem_points": (1, 1_000_000),
    "redeem_value_minor": (1, MAX_AMOUNT_MINOR),
    "min_redeem_points": (0, 1_000_000),
}
POINTS_EXPIRY_MAX = 120
GIFT_CARD_EXPIRY_MAX = 120
STORE_CREDIT_EXPIRY_MAX = 120
# How many days of sales give the rate, and how many days an order should last (as the CHECKs).
REORDER_RANGES = {"reorder_sales_days": (7, 90), "reorder_cover_days": (1, 60)}
EXPIRY_ALERT_MAX = 60

_FIELDS = tuple(CheckoutSettingsPatch.model_fields)


def _bad(code: str, message: str) -> ValidationFailed:
    return ValidationFailed(message, code=code)


def snapshot(row: CheckoutSettings) -> dict[str, Any]:
    return {f: getattr(row, f) for f in _FIELDS}


def get_checkout_settings(session: Session, store_id: UUID) -> CheckoutSettings:
    row = session.get(CheckoutSettings, store_id)
    if row is None:
        raise NotFound("Checkout settings not found")
    return row


def _validate_tenders(tenders: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    cash = []
    for t in tenders:
        if not _TENDER_CODE.match(t["code"]):
            raise _bad("tender_code_invalid", f"Invalid tender code: {t['code']}")
        if t["code"] in seen:
            raise _bad("tender_code_duplicate", f"Duplicate tender code: {t['code']}")
        seen.add(t["code"])
        if t["kind"] not in _TENDER_KINDS:
            raise _bad("tender_kind_invalid", f"Invalid tender kind: {t['kind']}")
        if t["kind"] == "cash":
            cash.append(t)
    if len(cash) != 1 or cash[0]["code"] != "cash":
        raise _bad("tender_cash_invalid", "Exactly one tender must be kind cash, with code cash")
    points = [t for t in tenders if t["kind"] == "points" or t["code"] == "points"]
    # The points tender's reference is written by the server ("N pts"), never asked for.
    if len(points) > 1 or any(
        t["kind"] != "points" or t["code"] != "points" or t.get("requires_reference")
        for t in points
    ):
        raise _bad(
            "tender_points_invalid",
            "At most one tender may be kind points, with code points and no reference",
        )
    # Like points: a gift card or store credit tender's reference is the masked code, never
    # asked for.
    _one_tender(tenders, "gift_card", code="tender_gift_card_invalid")
    _one_tender(tenders, "store_credit", code="tender_store_credit_invalid")


def _one_tender(tenders: list[dict[str, Any]], kind: str, *, code: str) -> None:
    """At most one tender of `kind`, with code `kind` and no reference."""
    same = [t for t in tenders if t["kind"] == kind or t["code"] == kind]
    if len(same) > 1 or any(
        t["kind"] != kind or t["code"] != kind or t.get("requires_reference") for t in same
    ):
        raise _bad(
            code, f"At most one tender may be kind {kind}, with code {kind} and no reference"
        )


def _validate(values: dict[str, Any]) -> None:
    if "tax_rounding" in values and values["tax_rounding"] not in {r.value for r in Rounding}:
        raise _bad("tax_rounding_invalid", "tax_rounding must be half_up or half_even")
    if "cash_rounding_minor" in values and not 1 <= values["cash_rounding_minor"] <= min(
        MAX_AMOUNT_MINOR, _INT_MAX
    ):
        raise _bad("cash_rounding_invalid", "cash_rounding_minor must be at least 1")
    if "denominations" in values:
        d = values["denominations"]
        if any(not 0 < x <= MAX_AMOUNT_MINOR for x in d) or len(set(d)) != len(d):
            raise _bad("denominations_invalid", "Denominations must be positive and unique")
    if "tenders" in values:
        _validate_tenders(values["tenders"])
    limit = values.get("refund_limit_minor")
    if limit is not None and not 0 <= limit <= MAX_AMOUNT_MINOR:
        raise _bad("refund_limit_invalid", "refund_limit_minor cannot be negative")
    if "price_override_max_bp" in values and not 0 <= values["price_override_max_bp"] <= 10000:
        raise _bad("price_override_invalid", "price_override_max_bp must be 0-10000")
    if "till_idle_lock_minutes" in values and not 1 <= values["till_idle_lock_minutes"] <= 240:
        raise _bad("idle_lock_invalid", "till_idle_lock_minutes must be 1-240")
    if "receipt_header" in values:
        header = values["receipt_header"]
        if set(header) - set(HEADER_KEYS) or any(len(v) > HEADER_MAX for v in header.values()):
            raise _bad("receipt_header_invalid", "Invalid receipt header")
    if "scale_layouts" in values:
        try:
            parse_layouts(values["scale_layouts"])
        except ValueError as exc:
            raise _bad(str(exc), f"Invalid scale layouts: {exc}") from exc
    if "markdown_prefix" in values and not _MARKDOWN_PREFIX.fullmatch(values["markdown_prefix"]):
        raise _bad("markdown_prefix_invalid", "markdown_prefix must be two digits, 20-29")
    if "markdown_max_bp" in values and not 0 <= values["markdown_max_bp"] <= 10000:
        raise _bad("markdown_max_invalid", "markdown_max_bp must be 0-10000")
    if (
        "markdown_label_size" in values
        and values["markdown_label_size"] not in MARKDOWN_LABEL_SIZES
    ):
        raise _bad("markdown_label_size_invalid", "markdown_label_size must be a known size")
    if "shelf_label_sheet" in values and values["shelf_label_sheet"] not in SHELF_LABEL_SHEETS:
        raise _bad("shelf_label_sheet_invalid", "shelf_label_sheet must be a known sheet")
    for field, (low, high) in LOYALTY_RANGES.items():
        if field in values and not low <= values[field] <= high:
            raise _bad("loyalty_rate_invalid", f"{field} must be {low}-{high}")
    if "points_expiry_months" in values and not (
        0 <= values["points_expiry_months"] <= POINTS_EXPIRY_MAX
    ):
        raise _bad("points_expiry_invalid", "points_expiry_months must be 0-120")
    for field in ("gift_card_min_load_minor", "gift_card_max_balance_minor"):
        if field in values and not 1 <= values[field] <= MAX_AMOUNT_MINOR:
            raise _bad("gift_card_limit_invalid", f"{field} must be 1-{MAX_AMOUNT_MINOR}")
    if "gift_card_expiry_months" in values and not (
        0 <= values["gift_card_expiry_months"] <= GIFT_CARD_EXPIRY_MAX
    ):
        raise _bad("gift_card_expiry_invalid", "gift_card_expiry_months must be 0-120")
    if "store_credit_refunds" in values and values["store_credit_refunds"] not in (
        STORE_CREDIT_REFUNDS
    ):
        raise _bad(
            "store_credit_refunds_invalid", "store_credit_refunds must be off, no_receipt or always"
        )
    if "store_credit_expiry_months" in values and not (
        0 <= values["store_credit_expiry_months"] <= STORE_CREDIT_EXPIRY_MAX
    ):
        raise _bad("store_credit_expiry_invalid", "store_credit_expiry_months must be 0-120")
    for field, (low, high) in REORDER_RANGES.items():
        if field in values and not low <= values[field] <= high:
            raise _bad("reorder_days_invalid", f"{field} must be {low}-{high}")
    if "expiry_alert_days" in values and not 0 <= values["expiry_alert_days"] <= EXPIRY_ALERT_MAX:
        raise _bad("expiry_alert_invalid", f"expiry_alert_days must be 0-{EXPIRY_ALERT_MAX}")


def _check_markdown_prefix(row: CheckoutSettings, values: dict[str, Any]) -> None:
    """Sticker codes and scale labels must never share a prefix, whichever side changes."""
    prefix = values.get("markdown_prefix", row.markdown_prefix)
    layouts = values.get("scale_layouts", row.scale_layouts)
    if any(layout["pattern"][:2] == prefix for layout in layouts):
        raise ValidationFailed(
            "The markdown sticker prefix is used by a scale layout",
            code="markdown_prefix_clash",
            details={"prefix": prefix},
        )


def update_checkout_settings(ctx: Ctx, patch: CheckoutSettingsPatch) -> CheckoutSettings:
    if ctx.store_id is None:
        raise NotFound("Checkout settings not found")
    row = get_checkout_settings(ctx.session, ctx.store_id)
    values = {f: getattr(patch, f) for f in patch.model_fields_set}
    # Non-nullable columns: an explicit null is a no-op.
    values = {k: v for k, v in values.items() if v is not None or k == "refund_limit_minor"}
    if "tenders" in values:
        values["tenders"] = [t.model_dump() for t in patch.tenders or []]
    _validate(values)
    _check_markdown_prefix(row, values)
    low = values.get("gift_card_min_load_minor", row.gift_card_min_load_minor)
    if low > values.get("gift_card_max_balance_minor", row.gift_card_max_balance_minor):
        raise _bad(
            "gift_card_limit_invalid",
            "gift_card_min_load_minor cannot be above gift_card_max_balance_minor",
        )
    before = snapshot(row)
    for field, value in values.items():
        setattr(row, field, value)
    row.updated_at = ctx.clock.now()
    ctx.session.flush()
    audit.record(
        ctx,
        action="settings.checkout.update",
        entity_type="checkout_settings",
        entity_id=row.store_id,
        before=before,
        after=snapshot(row),
    )
    return row
