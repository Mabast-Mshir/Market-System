"""Shelf labels: what each one says, a hash of that, and which are out of date.

A label is out of date when the hash of what it would say at a moment differs from the hash
last recorded as printed for the store (or nothing was ever recorded). The default moment is
the start of the next business day, so labels printed in the evening show the morning's prices.
"""

import base64
import binascii
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import CHAR, ForeignKey, exists, false, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from supermarket.audit import service as audit
from supermarket.catalogue.models import Category, Product
from supermarket.catalogue.service import barcodes_for_display
from supermarket.checkout.rules import business_day, business_day_end
from supermarket.core.context import Ctx
from supermarket.core.db import Base
from supermarket.core.errors import ValidationFailed
from supermarket.pricing.models import Price
from supermarket.pricing.promotion_service import (
    SummaryOut,
    active_rules,
    category_ancestors,
    summary_of,
)
from supermarket.pricing.promotions import PromoLine, PromoRule, applies_to_unit, targets
from supermarket.pricing.service import current_prices, in_force
from supermarket.stores.service import get_store

ITEMS_MAX = 500
PAGE_SIZE = 50
CHUNK = 500  # products examined at a time while looking for out-of-date labels
_NIL = UUID(int=0)


class ShelfLabelPrint(Base):
    __tablename__ = "shelf_label_prints"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    content_hash: Mapped[str] = mapped_column(CHAR(64))
    printed_at: Mapped[datetime]
    printed_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))


class LabelPromotion(BaseModel):
    summary: SummaryOut
    ends_at: datetime


class LabelContent(BaseModel):
    product_id: UUID
    sku: str
    name: str
    unit_type: Literal["each", "weight"]
    price_minor: int | None  # null: no price at that moment, so there is no label to print
    unit_price_text_kind: Literal["per_kg", "each"]
    barcode: str | None
    promotion: LabelPromotion | None
    member_price_minor: int | None
    content_hash: str


class PrintedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class LabelPage:
    items: list[LabelContent]
    next_cursor: str | None


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def default_at(session: Session, store_id: UUID, now: datetime) -> datetime:
    """The next business-day start after `now`."""
    store = get_store(session, store_id)
    day = business_day(now, store.timezone, store.business_day_cutoff)
    return business_day_end(day, store.timezone, store.business_day_cutoff)


# ---- content --------------------------------------------------------------------------------


def content_hash(fields: dict) -> str:
    """SHA-256 of the canonical JSON of a label's fields (datetimes already ISO UTC strings)."""
    canonical = json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _products_by_id(session: Session, product_ids: Sequence[UUID]) -> list[Product]:
    """The products in the order asked for, each once; unknown ids are refused."""
    ids = list(dict.fromkeys(product_ids))
    found = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids)))}
    unknown = [str(i) for i in ids if i not in found]
    if unknown:
        raise ValidationFailed(
            "Some products do not exist",
            code="product_unknown",
            details={"product_ids": unknown},
        )
    return [found[i] for i in ids]


def _is_deal(rule: PromoRule, price_minor: int | None) -> bool:
    """A label must not advertise a fixed price that is not below the shelf price."""
    if rule.kind != "fixed_price":
        return True
    return (
        price_minor is not None and rule.price_minor is not None and rule.price_minor < price_minor
    )


def _label(
    product: Product,
    *,
    locale: str,
    price_minor: int | None,
    categories: frozenset[UUID],
    rules: Sequence[PromoRule],
) -> LabelContent:
    """`rules` are the ones active at the moment, in the engine's application order."""
    # Targeting looks only at the product and its categories; the money fields are not used.
    line = PromoLine(
        line_id=product.id,
        position=1,
        product_id=product.id,
        category_ids=categories,
        unit_type=product.unit_type,  # type: ignore[arg-type]
        quantity=1,
        unit_price_minor=0,
        amount_minor=0,
        eligible=True,
    )
    applicable = [
        r
        for r in rules
        if r.kind != "basket_threshold"
        and applies_to_unit(r.kind, line.unit_type)
        and targets(r, line)
        and _is_deal(r, price_minor)
    ]
    shown = next((r for r in applicable if not r.members_only), None)
    member_prices = [
        r.price_minor
        for r in applicable
        if r.members_only and r.kind == "fixed_price" and r.price_minor is not None
    ]
    label = LabelContent(
        product_id=product.id,
        sku=product.sku,
        name=product.name.get(locale) or next((product.name[k] for k in sorted(product.name)), ""),
        unit_type=line.unit_type,
        price_minor=price_minor,
        unit_price_text_kind="per_kg" if line.unit_type == "weight" else "each",
        barcode=next(iter(barcodes_for_display(product)), None),
        promotion=None
        if shown is None
        else LabelPromotion(summary=summary_of(shown), ends_at=shown.ends_at.astimezone(UTC)),
        member_price_minor=min(member_prices, default=None),
        content_hash="",
    )
    label.content_hash = content_hash(label.model_dump(mode="json", exclude={"content_hash"}))
    return label


def _rules_at(session: Session, store_id: UUID, at: datetime) -> list[PromoRule]:
    # active_rules also returns rules starting within a day; a label shows only those in force.
    return sorted(
        (r for r in active_rules(session, store_id, at) if r.starts_at <= at < r.ends_at),
        key=lambda r: (-r.priority, r.id),
    )


def _contents(
    session: Session,
    store_id: UUID,
    products: Sequence[Product],
    at: datetime,
    *,
    locale: str,
    rules: Sequence[PromoRule],
) -> list[LabelContent]:
    prices = current_prices(session, store_id, [p.id for p in products], at)
    ancestors = category_ancestors(
        session, [p.category_id for p in products if p.category_id is not None]
    )
    return [
        _label(
            p,
            locale=locale,
            price_minor=prices[p.id].amount_minor if p.id in prices else None,
            categories=ancestors.get(p.category_id, frozenset()),
            rules=rules,
        )
        for p in products
    ]


def label_content(
    session: Session, store_id: UUID, product_ids: Sequence[UUID], at: datetime
) -> list[LabelContent]:
    """What each product's label says at `at`, in the order asked for."""
    return _contents(
        session,
        store_id,
        _products_by_id(session, product_ids),
        at,
        locale=get_store(session, store_id).default_locale,
        rules=_rules_at(session, store_id, at),
    )


# ---- out of date ----------------------------------------------------------------------------

type _Key = tuple[bool, str, UUID, str, UUID]


def _encode_cursor(key: _Key) -> str:
    uncategorised, category, category_id, sku, product_id = key
    raw = json.dumps([uncategorised, category, str(category_id), sku, str(product_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> _Key:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not (isinstance(data, list) and len(data) == 5):
            raise invalid
        uncategorised, *texts = data
        if not (isinstance(uncategorised, bool) and all(isinstance(t, str) for t in texts)):
            raise invalid
        category, category_id, sku, product_id = texts
        if "\x00" in category + sku:
            raise invalid
        (category + sku).encode()  # a lone surrogate cannot be sent to the database
        return uncategorised, category, UUID(category_id), sku, UUID(product_id)
    except (binascii.Error, ValueError) as exc:  # includes JSON and Unicode decode errors
        raise invalid from exc


def _subtree(session: Session, category_id: UUID) -> list[UUID]:
    """The category and everything under it."""
    ids = session.scalars(select(Category.id)).all()
    return [c for c, chain in category_ancestors(session, ids).items() if category_id in chain]


def out_of_date(
    ctx: Ctx, *, at: datetime, category_id: UUID | None = None, cursor: str | None = None
) -> LabelPage:
    """Active products with a price at `at` whose label differs from the one last printed.

    Ordered by the name of the product's own category, then SKU; products without a category
    come last. `category_id` includes its subcategories.
    """
    session, store_id = ctx.session, _store_id(ctx)
    locale = get_store(session, store_id).default_locale
    rules = _rules_at(session, store_id, at)
    order = (
        Product.category_id.is_(None),
        func.lower(func.coalesce(Category.name[locale].astext, "")),
        func.coalesce(Product.category_id, _NIL),
        func.lower(Product.sku),
        Product.id,
    )
    walk = (
        select(Product, *order[:-1])
        .outerjoin(Category, Category.id == Product.category_id)
        .where(
            Product.status == "active",
            exists().where(Price.product_id == Product.id, *in_force(store_id, at)),
        )
        .order_by(*order)
    )
    if category_id is not None:
        subtree = _subtree(session, category_id)
        walk = walk.where(Product.category_id.in_(subtree) if subtree else false())
    if cursor:
        walk = walk.where(tuple_(*order) > tuple_(*_decode_cursor(cursor)))

    items: list[LabelContent] = []
    # One sorted query, streamed in chunks, so a long walk does not sort the catalogue again.
    with session.execute(walk.execution_options(yield_per=CHUNK)) as result:
        for rows in result.partitions():
            products = [row[0] for row in rows]
            printed = dict(
                session.execute(
                    select(ShelfLabelPrint.product_id, ShelfLabelPrint.content_hash).where(
                        ShelfLabelPrint.store_id == store_id,
                        ShelfLabelPrint.product_id.in_([p.id for p in products]),
                    )
                ).all()
            )
            contents = _contents(session, store_id, products, at, locale=locale, rules=rules)
            for i, (row, label) in enumerate(zip(rows, contents, strict=True)):
                if printed.get(label.product_id) == label.content_hash:
                    continue
                items.append(label)
                if len(items) == PAGE_SIZE:
                    more = i + 1 < len(rows) or len(rows) == CHUNK
                    after = (*row[1:], row[0].id)
                    return LabelPage(items, _encode_cursor(after) if more else None)
    return LabelPage(items, None)


# ---- printed --------------------------------------------------------------------------------


def record_printed(ctx: Ctx, items: Sequence[PrintedIn]) -> int:
    """Remember what was printed; returns how many products were recorded."""
    store_id = _store_id(ctx)
    hashes = {item.product_id: item.content_hash for item in items}  # the last entry wins
    _products_by_id(ctx.session, list(hashes))
    now = ctx.clock.now()
    stmt = insert(ShelfLabelPrint).values(
        [
            {
                "store_id": store_id,
                "product_id": product_id,
                "content_hash": digest,
                "printed_at": now,
                "printed_by": ctx.actor.user_id,
            }
            # sorted: concurrent prints lock the rows in the same order
            for product_id, digest in sorted(hashes.items())
        ]
    )
    ctx.session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ShelfLabelPrint.store_id, ShelfLabelPrint.product_id],
            set_={
                "content_hash": stmt.excluded.content_hash,
                "printed_at": stmt.excluded.printed_at,
                "printed_by": stmt.excluded.printed_by,
            },
        )
    )
    audit.record(
        ctx,
        action="shelf_labels.printed",
        entity_type="shelf_labels",
        entity_id=store_id,
        after={"count": len(hashes)},
    )
    return len(hashes)
