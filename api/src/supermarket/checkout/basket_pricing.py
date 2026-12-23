"""A basket's lines priced with the promotions active at one moment.

Basket lines keep the price fixed when they were added (`amount_minor`); promotions are never
stored on them. Every basket response, and the completion, prices the live lines again at its
own moment through the pure engine, so a promotion that starts or ends while the basket is
open shows on the next response. Only lines priced from the price list (`price_source ==
"price"`) take item promotions; label and override lines still count toward, and share, a
basket threshold. Totals are the net amounts' totals, tax recomputed from each line's rate.

Dependency direction: checkout -> pricing. This module imports the promotion service; the
promotion service never imports checkout at module level.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from supermarket.catalogue.models import Product
from supermarket.checkout import rules
from supermarket.checkout.basket_models import BasketLine
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound
from supermarket.pricing.promotion_service import active_rules, category_ancestors
from supermarket.pricing.promotions import Application, Applied, PromoLine, price_basket
from supermarket.stores.models import Store


@dataclass(frozen=True)
class PricedLine:
    line: BasketLine
    discount_minor: int  # promotions only; the override or label difference is not in it
    net_minor: int
    applications: tuple[Application, ...]


@dataclass(frozen=True)
class PricedBasket:
    lines: list[PricedLine]  # the live lines, in the order given
    applied: list[Applied]  # application order
    totals: rules.Totals
    discount_minor: int


def _category_sets(ctx: Ctx, lines: list[BasketLine]) -> dict[UUID, frozenset[UUID]]:
    """product id -> its category with all ancestors (empty when it has none)."""
    product_ids = {ln.product_id for ln in lines}
    category_of = dict(
        ctx.session.execute(
            select(Product.id, Product.category_id).where(Product.id.in_(product_ids))
        ).all()
    )
    ancestors = category_ancestors(ctx.session, {c for c in category_of.values() if c})
    return {
        pid: ancestors.get(cid, frozenset()) if cid else frozenset()
        for pid, cid in category_of.items()
    }


def price_lines(
    ctx: Ctx, lines: list[BasketLine], *, at: datetime, is_member: bool
) -> PricedBasket:
    assert ctx.store_id is not None
    store = ctx.session.get(Store, ctx.store_id)
    if store is None:
        raise NotFound("Store not found")
    mode = rules.Rounding(get_checkout_settings(ctx.session, store.id).tax_rounding)
    live = [ln for ln in lines if ln.voided_at is None]
    promo_rules = active_rules(ctx.session, store.id, at) if live else []
    # Category sets are only needed when some rule targets a category (one query fewer).
    categories = _category_sets(ctx, live) if any(r.category_ids for r in promo_rules) else {}
    result = price_basket(
        [
            PromoLine(
                line_id=ln.id,
                position=ln.position,
                product_id=ln.product_id,
                category_ids=categories.get(ln.product_id, frozenset()),
                unit_type=ln.unit_type,  # type: ignore[arg-type]  # the column CHECK holds it
                quantity=ln.quantity,
                unit_price_minor=ln.unit_price_minor,
                amount_minor=ln.amount_minor,
                eligible=ln.price_source == "price",
            )
            for ln in live
        ],
        promo_rules,
        at=at,
        is_member=is_member,
        mode=mode,
    )
    priced = [
        PricedLine(ln, p.discount_minor, p.net_minor, p.applications)
        for ln, p in zip(live, result.lines, strict=True)
    ]
    totals = rules.basket_totals(
        [rules.TaxedLine(p.net_minor, p.line.tax_rate_bp) for p in priced],
        prices_include_tax=store.prices_include_tax,
        mode=mode,
    )
    return PricedBasket(priced, list(result.applied), totals, result.discount_minor)
