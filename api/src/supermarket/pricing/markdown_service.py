"""Markdown stickers: a reduced-to-clear price for some items of a product, printed as
EAN-13 stickers that each sell once.

A sticker code is the store's `markdown_prefix` (20-29), a 10-digit serial from the
`markdown_label_serial` sequence and the GTIN check digit. Codes never appear in lists or
audit rows: only the print data carries them.

A markdown may be made from a batch: its stickers carry the batch's expiry date, also when
that is corrected later, and selling one draws that batch first. No more stickers than the
batch still holds, and none once it has expired.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import func, select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.barcodes import gtin_check_digit
from supermarket.catalogue.models import Product
from supermarket.catalogue.service import constraint_name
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
from supermarket.purchasing.counted import batches_now
from supermarket.stock.batches import batch_short, chosen_batch
from supermarket.stock.models import StockBatch
from supermarket.stock.service import lock_stock
from supermarket.stores.service import get_store

LABELS_MAX = 200
REASON_MAX = 200
WEIGHT_MAX_G = 100_000
PAGE_SIZE = 50
MARKDOWN_KEY = "markdowns_idempotency_key_key"


class MarkdownIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    price: str  # typed with the store's decimals
    quantity_grams: StrictInt | None = None  # required for a weight product
    use_by: date | None = None  # of the batch, if one is named
    batch_id: UUID | None = None
    reason: str
    label_count: StrictInt
    idempotency_key: UUID


@dataclass(frozen=True)
class Counts:
    sold: int = 0
    voided: int = 0
    unsold: int = 0


@dataclass(frozen=True)
class MarkdownPage:
    items: list[Markdown]
    counts: dict[UUID, Counts]
    use_by: dict[UUID, date | None]  # as of now (use_by_now)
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
        "batch_id": md.batch_id,
        "label_count": md.label_count,
    }


def _refuse_expired(ctx: Ctx, expiry_date: date) -> None:
    store = get_store(ctx.session, _store_id(ctx))
    if expiry_date < rules.business_day(ctx.clock.now(), store.timezone, store.business_day_cutoff):
        raise ValidationFailed(
            "The batch is past its expiry date",
            code="already_expired",
            details={"expiry_date": expiry_date.isoformat()},
        )


def use_by_now(session: Session, items: Sequence[Markdown]) -> dict[UUID, date | None]:
    """What the stickers of each markdown must say: the typed date, or for one made from a
    batch the date its goods have now. None if a correction took the date away."""
    kept_in = batches_now(session, {md.batch_id for md in items if md.batch_id is not None})
    batch_ids = {batch_id for batch_id in kept_in.values() if batch_id is not None}
    dates: dict[UUID | None, date] = {}
    if batch_ids:
        dates = {
            batch_id: expiry_date
            for batch_id, expiry_date in session.execute(
                select(StockBatch.id, StockBatch.expiry_date).where(StockBatch.id.in_(batch_ids))
            )
        }
    return {
        md.id: md.use_by if md.batch_id is None else dates.get(kept_in[md.batch_id]) for md in items
    }


def _use_by(ctx: Ctx, body: MarkdownIn) -> date | None:
    if body.batch_id is None:
        return body.use_by
    batch = chosen_batch(ctx.session, _store_id(ctx), body.product_id, body.batch_id)
    _refuse_expired(ctx, batch.expiry_date)
    if body.use_by not in (None, batch.expiry_date):
        raise ValidationFailed(
            "Stickers made from a batch carry its expiry date",
            code="use_by_of_batch",
            details={"expiry_date": batch.expiry_date.isoformat()},
        )
    return batch.expiry_date


def _check_batch_holds(ctx: Ctx, product_id: UUID, batch_id: UUID, wanted: int) -> None:
    """Refuse unless the batch holds `wanted` base units besides those already on stickers that
    can still sell. The caller has locked the product's stock until its commit: a second clerk
    waits and then counts these stickers too."""
    session, store_id = ctx.session, _store_id(ctx)
    batch = chosen_batch(session, store_id, product_id, batch_id)
    stickers = session.execute(
        select(Markdown.batch_id, func.sum(func.coalesce(Markdown.quantity_grams, 1)))
        .join(MarkdownLabel, MarkdownLabel.markdown_id == Markdown.id)
        .where(
            Markdown.store_id == store_id,
            Markdown.product_id == product_id,
            Markdown.batch_id.is_not(None),
            MarkdownLabel.sold_sale_id.is_(None),
            MarkdownLabel.voided_at.is_(None),
        )
        .group_by(Markdown.batch_id)
    ).all()
    kept_in = batches_now(session, {made_from for made_from, _ in stickers})
    on_stickers = sum(int(units) for made_from, units in stickers if kept_in[made_from] == batch_id)
    if on_stickers + wanted > batch.quantity_remaining:
        raise batch_short(batch, on_stickers=on_stickers)


def _made(ctx: Ctx, key: UUID, request_hash: str) -> Markdown | None:
    """The markdown a request with this key already made, if there is one."""
    found = ctx.session.scalar(
        select(Markdown)
        .where(Markdown.idempotency_key == key)
        .execution_options(populate_existing=True)
    )
    if found is not None and found.request_hash != request_hash:
        raise Conflict("This key was used for other stickers", code="idempotency_conflict")
    return found


def create_markdown(ctx: Ctx, body: MarkdownIn) -> tuple[Markdown, bool]:
    """Returns the markdown, and whether this request made it: one sent again with the same key
    gets the one made the first time, and False, whatever has changed since."""
    session = ctx.session
    sent = body.model_dump(mode="json", exclude={"idempotency_key"})
    # The store is part of it: a key of another store is another request.
    hashed = json.dumps([str(_store_id(ctx)), sent], sort_keys=True)
    request_hash = hashlib.sha256(hashed.encode()).hexdigest()
    key = body.idempotency_key
    if (early := _made(ctx, key, request_hash)) is not None:
        return early, False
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
    use_by = _use_by(ctx, body)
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
    codes = _new_codes(session, settings.markdown_prefix, body.label_count)
    if body.batch_id is not None:  # last: from here on the tills wait for the product
        lock_stock(ctx, [product.id])
        if (raced := _made(ctx, key, request_hash)) is not None:  # committed while we waited
            return raced, False
        _check_batch_holds(ctx, product.id, body.batch_id, body.label_count * (grams or 1))
    md = Markdown(
        store_id=store.id,
        product_id=product.id,
        unit_type=product.unit_type,
        quantity_grams=grams,
        shelf_price_minor=shelf.amount_minor,
        original_minor=original,
        price_minor=price,
        use_by=use_by,
        batch_id=body.batch_id,
        reason=reason,
        label_count=body.label_count,
        created_by=_user(ctx),
        created_at=now,
        idempotency_key=key,
        request_hash=request_hash,
    )
    try:
        with session.begin_nested():
            session.add(md)
    except IntegrityError as exc:
        # Without a batch nothing waits for the twin but the key itself.
        if constraint_name(exc) != MARKDOWN_KEY:
            raise
        twin = _made(ctx, key, request_hash)
        assert twin is not None  # it has just refused ours
        return twin, False
    for code in codes:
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
    return md, True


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
        use_by_now(ctx.session, items),
        encode_time_cursor(items[-1].created_at, items[-1].id) if more else None,
    )


def labels_for_print(ctx: Ctx, markdown_id: UUID) -> list[dict[str, Any]]:
    """The print data of the stickers still to sell (neither sold nor voided). Those of a batch
    that has expired since are refused."""
    md = get_markdown(ctx.session, _store_id(ctx), markdown_id)
    use_by = use_by_now(ctx.session, [md])[md.id]
    if md.batch_id is not None and use_by is not None:
        _refuse_expired(ctx, use_by)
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
            "use_by": use_by,
            "quantity_grams": md.quantity_grams,
        }
        for code in codes
    ]
