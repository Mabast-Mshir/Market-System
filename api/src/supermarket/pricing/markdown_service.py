"""Markdown stickers: a reduced-to-clear price for some items of a product, printed as
EAN-13 stickers that each sell once.

A sticker code is the store's `markdown_prefix` (20-29), a 10-digit serial from the
`markdown_label_serial` sequence and the GTIN check digit. Codes never appear in lists or
audit rows: only the print data carries them.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import func, select, text, tuple_
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.barcodes import gtin_check_digit
from supermarket.catalogue.models import Product
from supermarket.checkout import rules
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from supermarket.core.money import InvalidAmount, parse_amount
from supermarket.pricing.codes import code_forms, code_in_use
from supermarket.pricing.markdown_models import Markdown, MarkdownLabel
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.pricing.service import current_prices
from supermarket.stores.service import get_store

LABELS_MAX = 200
REASON_MAX = 200
WEIGHT_MAX_G = 100_000
PAGE_SIZE = 50


class MarkdownIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    price: str  # typed with the store's decimals
    quantity_grams: StrictInt | None = None  # required for a weight product
    use_by: date | None = None
    reason: str
    label_count: StrictInt


@dataclass(frozen=True)
class Counts:
    sold: int = 0
    voided: int = 0
    unsold: int = 0


@dataclass(frozen=True)
class MarkdownPage:
    items: list[Markdown]
    counts: dict[UUID, Counts]
    next_cursor: str | None


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def _user(ctx: Ctx) -> UUID:
    assert ctx.actor.user_id is not None  # require(...) guarantees a signed-in user
    return ctx.actor.user_id


def _reason(raw: str) -> str:
    cleaned = raw.strip()
    if not 1 <= len(cleaned) <= REASON_MAX:
        raise ValidationFailed(
            f"A reason of 1 to {REASON_MAX} characters is required", code="reason_invalid"
        )
    refuse_card_text(cleaned)
    return cleaned


def _quantity(product: Product, grams: int | None) -> int | None:
    if product.unit_type == "weight":
        if grams is None or not 1 <= grams <= WEIGHT_MAX_G:
            raise ValidationFailed(
                f"A weighed product needs its weight, 1 to {WEIGHT_MAX_G} g",
                code="weight_required",
                details={"max": WEIGHT_MAX_G},
            )
        return grams
    if grams is not None:
        raise ValidationFailed("A counted product takes no weight", code="quantity_invalid")
    return None


def _new_codes(session: Session, prefix: str, count: int) -> list[str]:
    """`count` fresh sticker codes. A serial whose code another kind already holds (a product
    barcode registered in the shop's range) is skipped."""
    found: list[str] = []
    while len(found) < count:
        serials = session.scalars(
            text("SELECT nextval('markdown_label_serial') FROM generate_series(1, :n)"),
            {"n": count - len(found)},
        ).all()
        for serial in serials:
            body = f"{prefix}{serial:010d}"
            code = body + str(gtin_check_digit(body))
            if code_in_use(session, code) is None:
                found.append(code)
    return found


def snapshot(md: Markdown) -> dict[str, Any]:
    return {
        "product_id": md.product_id,
        "unit_type": md.unit_type,
        "quantity_grams": md.quantity_grams,
        "shelf_price_minor": md.shelf_price_minor,
        "original_minor": md.original_minor,
        "price_minor": md.price_minor,
        "use_by": md.use_by.isoformat() if md.use_by else None,
        "label_count": md.label_count,
    }


def create_markdown(ctx: Ctx, body: MarkdownIn) -> Markdown:
    session = ctx.session
    store = get_store(session, _store_id(ctx))
    product = session.get(Product, body.product_id)
    if product is None:
        raise NotFound("Product not found")
    if not 1 <= body.label_count <= LABELS_MAX:
        raise ValidationFailed(
            f"Print 1 to {LABELS_MAX} stickers",
            code="label_count_invalid",
            details={"max": LABELS_MAX},
        )
    reason = _reason(body.reason)
    try:
        price = parse_amount(body.price, store.currency_exponent)
    except InvalidAmount as exc:
        raise ValidationFailed(
            "Amount must be a non-negative number with the currency's decimals",
            code="invalid_amount",
        ) from exc
    grams = _quantity(product, body.quantity_grams)
    now = ctx.clock.now()
    shelf = current_prices(session, store.id, [product.id], now).get(product.id)
    if shelf is None:
        raise Conflict(
            "The product has no price", code="no_price", details={"product_id": str(product.id)}
        )
    settings = get_checkout_settings(session, store.id)
    original = rules.line_amount(
        unit_type=product.unit_type,  # type: ignore[arg-type]
        quantity=grams or 1,
        unit_price_minor=shelf.amount_minor,
        mode=rules.Rounding(settings.tax_rounding),
    )
    if price >= original:
        raise ValidationFailed(
            "The markdown price must be lower than the shelf price",
            code="markdown_not_lower",
            details={"original_minor": original},
        )
    over = (original - price) * 10_000 > settings.markdown_max_bp * original
    if over and Permission.PRICES_EDIT not in ctx.permissions:
        raise PermissionDenied(
            "A reduction this large needs the prices.edit permission",
            code="markdown_over_limit",
            details={"max_bp": settings.markdown_max_bp},
        )
    if any(layout["pattern"][:2] == settings.markdown_prefix for layout in settings.scale_layouts):
        raise ValidationFailed(  # settings refuse this; guard rows written another way
            "The markdown sticker prefix is used by a scale layout",
            code="markdown_prefix_clash",
            details={"prefix": settings.markdown_prefix},
        )
    md = Markdown(
        store_id=store.id,
        product_id=product.id,
        unit_type=product.unit_type,
        quantity_grams=grams,
        shelf_price_minor=shelf.amount_minor,
        original_minor=original,
        price_minor=price,
        use_by=body.use_by,
        reason=reason,
        label_count=body.label_count,
        created_by=_user(ctx),
        created_at=now,
    )
    session.add(md)
    session.flush()
    for code in _new_codes(session, settings.markdown_prefix, body.label_count):
        session.add(MarkdownLabel(markdown_id=md.id, code=code))
    session.flush()
    audit.record(
        ctx,
        action="markdown.create",
        entity_type="markdown",
        entity_id=md.id,
        after=snapshot(md) | {"sku": product.sku},
        reason=reason,
    )
    return md


def get_markdown(session: Session, store_id: UUID, markdown_id: UUID) -> Markdown:
    md = session.get(Markdown, markdown_id)
    if md is None or md.store_id != store_id:
        raise NotFound("Markdown not found")
    return md


def cancel_markdown(ctx: Ctx, markdown_id: UUID) -> int:
    """Void the stickers not yet sold; returns how many. A sticker already in a basket is
    voided too: that basket's completion is refused (markdown_void)."""
    session = ctx.session
    store_id = _store_id(ctx)
    md = session.execute(
        select(Markdown)
        .where(Markdown.id == markdown_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if md is None or md.store_id != store_id:
        raise NotFound("Markdown not found")
    if md.cancelled_at is not None:
        raise Conflict("The markdown is already cancelled", code="already_cancelled")
    now = ctx.clock.now()
    # Lock order: the stickers in sorted id order, as a completing sale takes them.
    labels = session.scalars(
        select(MarkdownLabel)
        .where(MarkdownLabel.markdown_id == md.id)
        .order_by(MarkdownLabel.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    voided = 0
    for label in labels:
        if label.sold_sale_id is None and label.voided_at is None:
            label.voided_at = now
            voided += 1
    md.cancelled_at = now
    md.cancelled_by = _user(ctx)
    session.flush()
    audit.record(
        ctx,
        action="markdown.cancel",
        entity_type="markdown",
        entity_id=md.id,
        after={"voided": voided},
    )
    return voided


def find_label(session: Session, code: str) -> MarkdownLabel | None:
    """The sticker with this code (as scanned: 13 digits, or 14 with a leading zero)."""
    eans = [f for f in code_forms(code) if len(f) == 13 and f.isascii() and f.isdigit()]
    if not eans:
        return None
    return session.scalar(select(MarkdownLabel).where(MarkdownLabel.code.in_(eans)))


def _counts(session: Session, ids: list[UUID]) -> dict[UUID, Counts]:
    if not ids:
        return {}
    rows = session.execute(
        select(
            MarkdownLabel.markdown_id,
            func.count().filter(MarkdownLabel.sold_sale_id.is_not(None)),
            func.count().filter(MarkdownLabel.voided_at.is_not(None)),
            func.count().filter(
                MarkdownLabel.sold_sale_id.is_(None), MarkdownLabel.voided_at.is_(None)
            ),
        )
        .where(MarkdownLabel.markdown_id.in_(ids))
        .group_by(MarkdownLabel.markdown_id)
    ).all()
    return {mid: Counts(sold, voided, unsold) for mid, sold, voided, unsold in rows}


def counts_of(session: Session, markdown_id: UUID) -> Counts:
    return _counts(session, [markdown_id]).get(markdown_id, Counts())


def list_markdowns(ctx: Ctx, cursor: str | None, *, limit: int = PAGE_SIZE) -> MarkdownPage:
    """Newest first (`created_at` desc, `id` desc), with each markdown's sticker counts."""
    stmt = select(Markdown).where(Markdown.store_id == _store_id(ctx))
    if cursor:
        at, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(Markdown.created_at, Markdown.id) < tuple_(at, last_id))
    rows = list(
        ctx.session.scalars(
            stmt.order_by(Markdown.created_at.desc(), Markdown.id.desc()).limit(limit + 1)
        )
    )
    items = rows[:limit]
    more = len(rows) > limit
    return MarkdownPage(
        items,
        _counts(ctx.session, [m.id for m in items]),
        encode_time_cursor(items[-1].created_at, items[-1].id) if more else None,
    )


def labels_for_print(ctx: Ctx, markdown_id: UUID) -> list[dict[str, Any]]:
    """The print data of the stickers still to sell (neither sold nor voided)."""
    md = get_markdown(ctx.session, _store_id(ctx), markdown_id)
    product = ctx.session.get(Product, md.product_id)
    assert product is not None
    codes = ctx.session.scalars(
        select(MarkdownLabel.code)
        .where(
            MarkdownLabel.markdown_id == md.id,
            MarkdownLabel.sold_sale_id.is_(None),
            MarkdownLabel.voided_at.is_(None),
        )
        .order_by(MarkdownLabel.code)
    ).all()
    audit.record(
        ctx,
        action="markdown.print",
        entity_type="markdown",
        entity_id=md.id,
        after={"labels": len(codes)},
    )
    return [
        {
            "code": code,
            "name": dict(product.name),
            "original_minor": md.original_minor,
            "price_minor": md.price_minor,
            "use_by": md.use_by,
            "quantity_grams": md.quantity_grams,
        }
        for code in codes
    ]
