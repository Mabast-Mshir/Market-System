"""Promotions: storage, back-office changes, the rules a basket is priced with, and a preview.

The engine (`pricing.promotions`) knows nothing of stores or cancellation: `active_rules` hands
it only promotions that are not cancelled and whose store set holds the store. An ended-early
promotion keeps `ends_at = the moment it was ended`, so the engine needs no other flag.
"""

import base64
import binascii
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import Select, select, tuple_
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.catalogue.models import Category, Product
from supermarket.catalogue.service import _clean_names, _default_locale, lock_product_keys
from supermarket.checkout import rules
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing.promotion_models import Promotion, PromotionStore, PromotionTarget
from supermarket.pricing.promotions import Kind, PromoLine, PromoRule, price_basket, validate_rule
from supermarket.pricing.service import PAST_TOLERANCE, current_prices
from supermarket.pricing.tax_service import current_rate_bp
from supermarket.stores.models import Store

NAME_MAX = 60
PRIORITY_MAX = 1000
X_MAX = 9_999  # a bundle can never be larger than the most units one basket line holds
TARGETS_MAX = 500
PREVIEW_LINES_MAX = 200
PAGE_SIZE = 50
LOOKAHEAD = timedelta(hours=24)
_NIL = UUID(int=0)

Status = Literal["upcoming", "active", "ended", "cancelled"]

VALUE_FIELDS = ("x", "y", "percent_bp", "amount_minor", "price_minor", "min_spend_minor")
# R10: a value field that does not belong to the kind is refused, never silently ignored.
_KIND_FIELDS: dict[str, frozenset[str]] = {
    "percent_off": frozenset({"percent_bp"}),
    "amount_off": frozenset({"amount_minor"}),
    "fixed_price": frozenset({"price_minor"}),
    "x_for_price": frozenset({"x", "price_minor"}),
    "buy_x_get_y": frozenset({"x", "y", "percent_bp"}),
    "basket_threshold": frozenset({"min_spend_minor", "amount_minor", "percent_bp"}),
}


class PromotionIn(BaseModel):
    """A promotion as the back office sends it; PUT replaces every field. Money is in minor
    units. `starts_at` omitted means now."""

    model_config = ConfigDict(extra="forbid")

    name: dict[str, str]
    kind: Kind
    priority: StrictInt = 0
    stackable: StrictBool = False
    members_only: StrictBool = False
    starts_at: datetime | None = None
    ends_at: datetime
    x: StrictInt | None = None
    y: StrictInt | None = None
    percent_bp: StrictInt | None = None
    amount_minor: StrictInt | None = None
    price_minor: StrictInt | None = None
    min_spend_minor: StrictInt | None = None
    product_ids: list[UUID] = Field(default_factory=list, max_length=TARGETS_MAX)
    category_ids: list[UUID] = Field(default_factory=list, max_length=TARGETS_MAX)


class PreviewLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    quantity: StrictInt


class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[PreviewLineIn] = Field(min_length=1, max_length=PREVIEW_LINES_MAX)
    at: datetime | None = None
    is_member: StrictBool = False


class SummaryOut(BaseModel):
    """The values the web needs to describe the promotion ("3 for 5.00", "10% off")."""

    kind: Kind
    x: int | None
    y: int | None
    percent_bp: int | None
    amount_minor: int | None
    price_minor: int | None
    min_spend_minor: int | None


def summary_of(p: Promotion | PromoRule) -> SummaryOut:
    values = {field: getattr(p, field) for field in VALUE_FIELDS}
    return SummaryOut(kind=p.kind, **values)  # type: ignore[arg-type]


class ApplicationOut(BaseModel):
    promotion_id: UUID
    discount_minor: int


class PreviewLineOut(BaseModel):
    position: int
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    quantity: int
    unit_price_minor: int
    amount_minor: int
    discount_minor: int
    net_minor: int
    tax_rate_bp: int
    applications: list[ApplicationOut]


class AppliedOut(BaseModel):
    promotion_id: UUID
    kind: Kind
    name: dict[str, str]
    saving_minor: int
    line_positions: list[int]


class TaxBandOut(BaseModel):
    rate_bp: int
    amount_minor: int
    tax_minor: int


class PreviewOut(BaseModel):
    at: datetime
    is_member: bool
    lines: list[PreviewLineOut]
    applied: list[AppliedOut]
    subtotal_minor: int  # before promotions
    discount_minor: int
    amount_minor: int  # after promotions
    tax_minor: int
    total_minor: int
    tax_bands: list[TaxBandOut]


@dataclass
class Page[T]:
    items: list[T]
    next_cursor: str | None


@dataclass(frozen=True)
class TargetRow:
    product_id: UUID | None
    category_id: UUID | None
    sku: str | None
    name: dict[str, str]


# ---- helpers ------------------------------------------------------------------------------


def _store_id(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return ctx.store_id


def _aware(value: datetime | None, field: str) -> datetime | None:
    if value is not None and value.utcoffset() is None:
        raise ValidationFailed(
            "Dates and times need a time zone", code="datetime_invalid", details={"field": field}
        )
    return value


def status_at(p: Promotion, now: datetime) -> Status:
    if p.cancelled_at is not None:
        return "cancelled"
    if p.starts_at > now:
        return "upcoming"
    if now < p.ends_at:
        return "active"
    return "ended"


def _clean_promotion_names(ctx: Ctx, names: dict[str, str]) -> dict[str, str]:
    cleaned = _clean_names(names, _default_locale(ctx))
    for locale, text in cleaned.items():
        refuse_card_text(text)
        if len(text) > NAME_MAX:
            raise ValidationFailed(
                f"A promotion name is at most {NAME_MAX} characters",
                code="name_too_long",
                details={"locale": locale, "max": NAME_MAX},
            )
    return cleaned


def _unique(ids: Iterable[UUID]) -> list[UUID]:
    return list(dict.fromkeys(ids))


@dataclass(frozen=True)
class _Checked:
    name: dict[str, str]
    starts_at: datetime
    ends_at: datetime
    product_ids: list[UUID]
    category_ids: list[UUID]


def _check(ctx: Ctx, body: PromotionIn, now: datetime) -> _Checked:
    """Validate a create or update body. Order: name, fields that do not belong to the kind,
    priority, dates, then the engine's rule checks, then the targets exist."""
    name = _clean_promotion_names(ctx, body.name)
    allowed = _KIND_FIELDS[body.kind]
    for field in VALUE_FIELDS:
        if getattr(body, field) is not None and field not in allowed:
            raise ValidationFailed(
                f"{field} does not apply to a {body.kind} promotion",
                code="field_not_allowed",
                details={"field": field},
            )
    if body.kind == "basket_threshold" and None not in (body.amount_minor, body.percent_bp):
        raise ValidationFailed(
            "Give either an amount or a percentage off, not both", code="value_conflict"
        )
    if not 0 <= body.priority <= PRIORITY_MAX:
        raise ValidationFailed(
            f"Priority must be 0 to {PRIORITY_MAX}",
            code="priority_invalid",
            details={"max": PRIORITY_MAX},
        )
    _aware(body.starts_at, "starts_at")
    _aware(body.ends_at, "ends_at")
    starts_at = now if body.starts_at is None else body.starts_at
    if starts_at < now - PAST_TOLERANCE:
        raise ValidationFailed("The start is in the past", code="starts_in_past")
    product_ids = _unique(body.product_ids)
    category_ids = _unique(body.category_ids)
    try:
        validate_rule(_rule_of(body, starts_at, product_ids, category_ids))
    except ValueError as exc:
        raise ValidationFailed("The promotion is not valid", code=str(exc)) from exc
    for value in (body.x, body.y):
        if value is not None and value > X_MAX:
            raise ValidationFailed(
                f"Quantities must be at most {X_MAX}", code="x_invalid", details={"max": X_MAX}
            )
    _check_targets(ctx.session, product_ids, category_ids)
    return _Checked(name, starts_at, body.ends_at, product_ids, category_ids)


def _rule_of(
    body: PromotionIn, starts_at: datetime, product_ids: list[UUID], category_ids: list[UUID]
) -> PromoRule:
    return PromoRule(
        id=_NIL,
        kind=body.kind,
        priority=body.priority,
        stackable=body.stackable,
        members_only=body.members_only,
        starts_at=starts_at,
        ends_at=body.ends_at,
        x=body.x,
        y=body.y,
        percent_bp=body.percent_bp,
        amount_minor=body.amount_minor,
        price_minor=body.price_minor,
        min_spend_minor=body.min_spend_minor,
        product_ids=frozenset(product_ids),
        category_ids=frozenset(category_ids),
        name=body.name,
    )


def _check_targets(session: Session, product_ids: list[UUID], category_ids: list[UUID]) -> None:
    found_products = (
        set(session.scalars(select(Product.id).where(Product.id.in_(product_ids))))
        if product_ids
        else set()
    )
    found_categories = (
        set(session.scalars(select(Category.id).where(Category.id.in_(category_ids))))
        if category_ids
        else set()
    )
    missing_products = [str(i) for i in product_ids if i not in found_products]
    missing_categories = [str(i) for i in category_ids if i not in found_categories]
    if missing_products or missing_categories:
        raise ValidationFailed(
            "Some products or categories do not exist",
            code="target_unknown",
            details={"product_ids": missing_products, "category_ids": missing_categories},
        )


def _apply(p: Promotion, body: PromotionIn, checked: _Checked) -> None:
    p.name = checked.name
    p.kind = body.kind
    p.priority = body.priority
    p.stackable = body.stackable
    p.members_only = body.members_only
    p.starts_at = checked.starts_at
    p.ends_at = checked.ends_at
    for field in VALUE_FIELDS:
        setattr(p, field, getattr(body, field))


def _write_targets(session: Session, promotion_id: UUID, checked: _Checked) -> None:
    lock_product_keys(session, checked.product_ids)
    session.add_all(
        [PromotionTarget(promotion_id=promotion_id, product_id=i) for i in checked.product_ids]
        + [PromotionTarget(promotion_id=promotion_id, category_id=i) for i in checked.category_ids]
    )


def _target_ids(session: Session, promotion_id: UUID) -> tuple[list[UUID], list[UUID]]:
    rows = session.execute(
        select(PromotionTarget.product_id, PromotionTarget.category_id)
        .where(PromotionTarget.promotion_id == promotion_id)
        .order_by(PromotionTarget.id)
    ).all()
    return (
        [r.product_id for r in rows if r.product_id is not None],
        [r.category_id for r in rows if r.category_id is not None],
    )


def _snapshot(session: Session, p: Promotion) -> dict:
    product_ids, category_ids = _target_ids(session, p.id)
    store_ids = session.scalars(
        select(PromotionStore.store_id)
        .where(PromotionStore.promotion_id == p.id)
        .order_by(PromotionStore.store_id)
    ).all()
    return {
        "name": dict(p.name),
        "kind": p.kind,
        "priority": p.priority,
        "stackable": p.stackable,
        "members_only": p.members_only,
        "starts_at": p.starts_at,
        "ends_at": p.ends_at,
        **{field: getattr(p, field) for field in VALUE_FIELDS},
        "cancelled_at": p.cancelled_at,
        "ended_early_at": p.ended_early_at,
        "product_ids": product_ids,
        "category_ids": category_ids,
        "store_ids": list(store_ids),
    }


def _in_store(stmt: Select, store_id: UUID) -> Select:
    return stmt.join(
        PromotionStore,
        (PromotionStore.promotion_id == Promotion.id) & (PromotionStore.store_id == store_id),
    )


def get_promotion(session: Session, store_id: UUID, promotion_id: UUID) -> Promotion:
    p = session.scalar(_in_store(select(Promotion), store_id).where(Promotion.id == promotion_id))
    if p is None:
        raise NotFound("Promotion not found")
    return p


def _locked(ctx: Ctx, promotion_id: UUID) -> Promotion:
    p = ctx.session.scalar(
        _in_store(select(Promotion), _store_id(ctx))
        .where(Promotion.id == promotion_id)
        .with_for_update(of=Promotion)
        .execution_options(populate_existing=True)
    )
    if p is None:
        raise NotFound("Promotion not found")
    return p


# ---- back-office changes --------------------------------------------------------------------


def create_promotion(ctx: Ctx, body: PromotionIn) -> Promotion:
    store_id = _store_id(ctx)
    now = ctx.clock.now()
    checked = _check(ctx, body, now)
    p = Promotion(created_by=ctx.actor.user_id, created_at=now, updated_at=now)
    _apply(p, body, checked)
    ctx.session.add(p)
    ctx.session.flush()
    _write_targets(ctx.session, p.id, checked)
    ctx.session.add(PromotionStore(promotion_id=p.id, store_id=store_id))
    ctx.session.flush()
    audit.record(
        ctx,
        action="promotion.create",
        entity_type="promotion",
        entity_id=p.id,
        after=_snapshot(ctx.session, p),
    )
    return p


def _refuse_if_cancelled(p: Promotion) -> None:
    if p.cancelled_at is not None:
        raise Conflict("The promotion is cancelled", code="promotion_cancelled")


def update_promotion(ctx: Ctx, promotion_id: UUID, body: PromotionIn) -> Promotion:
    p = _locked(ctx, promotion_id)
    now = ctx.clock.now()
    _refuse_if_cancelled(p)
    if p.starts_at <= now:
        raise Conflict("The promotion has started; end it early instead", code="promotion_started")
    checked = _check(ctx, body, now)
    before = _snapshot(ctx.session, p)
    _apply(p, body, checked)
    p.updated_at = now
    ctx.session.execute(
        PromotionTarget.__table__.delete().where(PromotionTarget.promotion_id == p.id)
    )
    _write_targets(ctx.session, p.id, checked)
    ctx.session.flush()
    audit.record(
        ctx,
        action="promotion.update",
        entity_type="promotion",
        entity_id=p.id,
        before=before,
        after=_snapshot(ctx.session, p),
    )
    return p


def end_promotion(ctx: Ctx, promotion_id: UUID) -> Promotion:
    """End a running promotion now. One that starts at this very moment cannot be ended
    (its end would equal its start) but can still be cancelled."""
    p = _locked(ctx, promotion_id)
    now = ctx.clock.now()
    if p.cancelled_at is not None or not p.starts_at < now < p.ends_at:
        raise Conflict("The promotion is not running", code="promotion_not_active")
    before = _snapshot(ctx.session, p)
    p.ends_at = now
    p.ended_early_at = now
    p.updated_at = now
    ctx.session.flush()
    audit.record(
        ctx,
        action="promotion.end",
        entity_type="promotion",
        entity_id=p.id,
        before=before,
        after=_snapshot(ctx.session, p),
    )
    return p


def cancel_promotion(ctx: Ctx, promotion_id: UUID) -> Promotion:
    """Cancel a promotion that has not started (one starting at this very moment included)."""
    p = _locked(ctx, promotion_id)
    now = ctx.clock.now()
    _refuse_if_cancelled(p)
    if p.starts_at < now:
        raise Conflict("The promotion has started; end it early instead", code="promotion_started")
    before = _snapshot(ctx.session, p)
    p.cancelled_at = now
    p.cancelled_by = ctx.actor.user_id
    p.updated_at = now
    ctx.session.flush()
    audit.record(
        ctx,
        action="promotion.cancel",
        entity_type="promotion",
        entity_id=p.id,
        before=before,
        after=_snapshot(ctx.session, p),
    )
    return p


# ---- reads ----------------------------------------------------------------------------------


def encode_time_cursor(at: datetime, row_id: UUID) -> str:
    raw = json.dumps([at.isoformat(), str(row_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_time_cursor(cursor: str) -> tuple[datetime, UUID]:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not (isinstance(data, list) and len(data) == 2):
            raise invalid
        raw_time, raw_id = data
        if not (isinstance(raw_time, str) and isinstance(raw_id, str)):
            raise invalid
        at = datetime.fromisoformat(raw_time)
        if at.tzinfo is None:
            raise invalid
        return at, UUID(raw_id)
    except (binascii.Error, ValueError, OverflowError) as exc:
        raise invalid from exc


def list_promotions(
    session: Session,
    store_id: UUID,
    *,
    status: Status | None,
    after: str | None,
    now: datetime,
    limit: int = PAGE_SIZE,
) -> Page[Promotion]:
    """Newest start first (`starts_at` desc, `id` desc), filtered by status at `now`."""
    stmt = _in_store(select(Promotion), store_id)
    live = Promotion.cancelled_at.is_(None)
    match status:
        case "cancelled":
            stmt = stmt.where(Promotion.cancelled_at.is_not(None))
        case "upcoming":
            stmt = stmt.where(live, Promotion.starts_at > now)
        case "active":
            stmt = stmt.where(live, Promotion.starts_at <= now, Promotion.ends_at > now)
        case "ended":
            stmt = stmt.where(live, Promotion.ends_at <= now)
    if after:
        starts_at, last_id = decode_time_cursor(after)
        stmt = stmt.where(tuple_(Promotion.starts_at, Promotion.id) < tuple_(starts_at, last_id))
    rows = list(
        session.scalars(
            stmt.order_by(Promotion.starts_at.desc(), Promotion.id.desc()).limit(limit + 1)
        )
    )
    more = len(rows) > limit
    items = rows[:limit]
    return Page(items, encode_time_cursor(items[-1].starts_at, items[-1].id) if more else None)


def targets_of(session: Session, promotion_ids: Sequence[UUID]) -> dict[UUID, list[TargetRow]]:
    """Every promotion's targets with display names, in one query: products, then categories."""
    out: dict[UUID, list[TargetRow]] = {i: [] for i in promotion_ids}
    if not promotion_ids:
        return out
    rows = session.execute(
        select(
            PromotionTarget.promotion_id,
            PromotionTarget.product_id,
            PromotionTarget.category_id,
            Product.sku,
            Product.name,
            Category.name,
        )
        .outerjoin(Product, Product.id == PromotionTarget.product_id)
        .outerjoin(Category, Category.id == PromotionTarget.category_id)
        .where(PromotionTarget.promotion_id.in_(list(promotion_ids)))
        .order_by(
            PromotionTarget.promotion_id,
            PromotionTarget.category_id.is_not(None),
            PromotionTarget.id,
        )
    ).all()
    for promotion_id, product_id, category_id, sku, product_name, category_name in rows:
        out[promotion_id].append(
            TargetRow(product_id, category_id, sku, product_name or category_name or {})
        )
    return out


# ---- the rules a basket is priced with --------------------------------------------------------


def active_rules(session: Session, store_id: UUID, at: datetime) -> list[PromoRule]:
    """Rules active at `at` plus those starting within the next 24 h, so a basket priced near a
    start needs no second load; the engine filters by moment itself. Two queries."""
    promotions = list(
        session.scalars(
            _in_store(select(Promotion), store_id)
            .where(
                Promotion.cancelled_at.is_(None),
                Promotion.starts_at <= at + LOOKAHEAD,
                Promotion.ends_at > at,
            )
            .order_by(Promotion.id)
        )
    )
    if not promotions:
        return []
    products: dict[UUID, set[UUID]] = {p.id: set() for p in promotions}
    categories: dict[UUID, set[UUID]] = {p.id: set() for p in promotions}
    for promotion_id, product_id, category_id in session.execute(
        select(
            PromotionTarget.promotion_id, PromotionTarget.product_id, PromotionTarget.category_id
        ).where(PromotionTarget.promotion_id.in_(list(products)))
    ):
        if product_id is not None:
            products[promotion_id].add(product_id)
        if category_id is not None:
            categories[promotion_id].add(category_id)
    return [
        PromoRule(
            id=p.id,
            kind=p.kind,  # type: ignore[arg-type]  # the column CHECK holds it to Kind
            priority=p.priority,
            stackable=p.stackable,
            members_only=p.members_only,
            starts_at=p.starts_at,
            ends_at=p.ends_at,
            x=p.x,
            y=p.y,
            percent_bp=p.percent_bp,
            amount_minor=p.amount_minor,
            price_minor=p.price_minor,
            min_spend_minor=p.min_spend_minor,
            product_ids=frozenset(products[p.id]),
            category_ids=frozenset(categories[p.id]),
            name=dict(p.name),
        )
        for p in promotions
    ]


def category_ancestors(
    session: Session, category_ids: Iterable[UUID]
) -> dict[UUID, frozenset[UUID]]:
    """Each known category with itself and all its ancestors; loads the whole tree once.
    Unknown ids are left out."""
    wanted = set(category_ids)
    if not wanted:
        return {}
    parent = {cid: pid for cid, pid in session.execute(select(Category.id, Category.parent_id))}
    out: dict[UUID, frozenset[UUID]] = {}
    for cid in wanted:
        if cid not in parent:
            continue
        chain: set[UUID] = set()
        node: UUID | None = cid
        while node is not None and node not in chain:  # `in chain` guards a corrupt cycle
            chain.add(node)
            node = parent.get(node)
        out[cid] = frozenset(chain)
    return out


# ---- preview --------------------------------------------------------------------------------


def preview(ctx: Ctx, body: PreviewIn) -> PreviewOut:
    """Price some lines at current prices through the engine. Nothing is written."""
    # Imported here: the basket module will import this one to price baskets.
    from supermarket.checkout.basket_service import MAX_EACH, MAX_WEIGHT_G

    session = ctx.session
    store = session.get(Store, _store_id(ctx))
    if store is None:
        raise NotFound("Store not found")
    at = _aware(body.at, "at") or ctx.clock.now()
    ids = _unique(line.product_id for line in body.lines)
    products = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids)))}
    for pid in ids:
        if pid not in products:
            raise NotFound("Product not found", details={"product_id": str(pid)})
    prices = current_prices(session, store.id, ids, at)
    rates: dict[UUID, int] = {}
    for pid in ids:
        if pid not in prices:
            raise Conflict(
                "The product has no price", code="no_price", details={"product_id": str(pid)}
            )
        rate = current_rate_bp(session, products[pid].tax_class_id, at)
        if rate is None:
            raise Conflict(
                "The product has no tax rate",
                code="no_tax_rate",
                details={"product_id": str(pid)},
            )
        rates[pid] = rate
    ancestors = category_ancestors(
        session, [p.category_id for p in products.values() if p.category_id is not None]
    )
    mode = rules.Rounding(get_checkout_settings(session, store.id).tax_rounding)
    lines: list[PromoLine] = []
    for position, line in enumerate(body.lines, start=1):
        product = products[line.product_id]
        top = MAX_EACH if product.unit_type == "each" else MAX_WEIGHT_G
        if not 1 <= line.quantity <= top:
            raise ValidationFailed(
                f"Quantity must be 1 to {top}",
                code="quantity_invalid",
                details={"max": top, "position": position},
            )
        unit_price = prices[product.id].amount_minor
        amount = rules.line_amount(
            unit_type=product.unit_type,  # type: ignore[arg-type]
            quantity=line.quantity,
            unit_price_minor=unit_price,
            mode=mode,
        )
        if amount > MAX_AMOUNT_MINOR:
            raise ValidationFailed("Amount out of range", code="amount_invalid")
        lines.append(
            PromoLine(
                line_id=UUID(int=position),
                position=position,
                product_id=product.id,
                category_ids=ancestors.get(product.category_id, frozenset())
                if product.category_id is not None
                else frozenset(),
                unit_type=product.unit_type,  # type: ignore[arg-type]
                quantity=line.quantity,
                unit_price_minor=unit_price,
                amount_minor=amount,
                eligible=True,
            )
        )
    result = price_basket(
        lines, active_rules(session, store.id, at), at=at, is_member=body.is_member, mode=mode
    )
    totals = rules.basket_totals(
        [
            rules.TaxedLine(priced.net_minor, rates[line.product_id])
            for line, priced in zip(lines, result.lines, strict=True)
        ],
        prices_include_tax=store.prices_include_tax,
        mode=mode,
    )
    position_of = {line.line_id: line.position for line in lines}
    return PreviewOut(
        at=at,
        is_member=body.is_member,
        lines=[
            PreviewLineOut(
                position=line.position,
                product_id=line.product_id,
                sku=products[line.product_id].sku,
                name=dict(products[line.product_id].name),
                unit_type=line.unit_type,
                quantity=line.quantity,
                unit_price_minor=line.unit_price_minor,
                amount_minor=line.amount_minor,
                discount_minor=priced.discount_minor,
                net_minor=priced.net_minor,
                tax_rate_bp=rates[line.product_id],
                applications=[
                    ApplicationOut(promotion_id=a.promotion_id, discount_minor=a.discount_minor)
                    for a in priced.applications
                ],
            )
            for line, priced in zip(lines, result.lines, strict=True)
        ],
        applied=[
            AppliedOut(
                promotion_id=a.promotion_id,
                kind=a.kind,
                name=dict(a.name),
                saving_minor=a.saving_minor,
                line_positions=[position_of[i] for i in a.line_ids],
            )
            for a in result.applied
        ],
        subtotal_minor=sum(line.amount_minor for line in lines),
        discount_minor=result.discount_minor,
        amount_minor=totals.amount_minor,
        tax_minor=totals.tax_minor,
        total_minor=totals.total_minor,
        tax_bands=[
            TaxBandOut(rate_bp=b.rate_bp, amount_minor=b.amount_minor, tax_minor=b.tax_minor)
            for b in totals.bands
        ],
    )
