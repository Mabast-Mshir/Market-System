"""What to reorder: rebuilt every night and on request, turned into a draft order by a manager.

A store's suggestions are rebuilt as a whole by one statement: every active product with levels
whose stock, with what is on order, is at or below its reorder level. Each row keeps the figures
it was worked out from. A product without a preferred supplier (chosen, and active) has its
figures but no packs. A draft order is not on order yet: until it is sent, a rebuild suggests its
products again. Such a product stays listed and names the drafts that hold it, as they are when
the list is read.

Everything that writes a store's suggestions first takes the store's suggestion lock (advisory),
before any lock of an order: two rebuilds, or a rebuild and an order, follow one another.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    and_,
    case,
    cast,
    delete,
    func,
    insert,
    literal,
    select,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Mapped, Session, mapped_column

from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Product
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.db import Base
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.purchasing import orders
from supermarket.purchasing.order_models import PurchaseOrder
from supermarket.purchasing.reorder_rules import PACKS_MAX
from supermarket.stock import daily_sales
from supermarket.stock.daily_sales import last_closed_day
from supermarket.stock.models import DailySalesDay, ProductDailySales, StockBalance
from supermarket.stores.service import get_store
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct

logger = logging.getLogger(__name__)

PAGE_SIZE = 50


class PurchaseSuggestion(Base):
    """Quantities are in base units, as they were at `suggested_at`."""

    __tablename__ = "purchase_suggestions"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    # These four are NULL together: no preferred supplier.
    supplier_id: Mapped[UUID | None] = mapped_column(ForeignKey("suppliers.id"))
    pack_size: Mapped[int | None]
    packs: Mapped[int | None]
    lead_time_days: Mapped[int | None]
    capped: Mapped[bool]  # more packs are needed than an order line holds
    balance: Mapped[int] = mapped_column(BigInteger)
    on_order: Mapped[int] = mapped_column(BigInteger)
    min_level: Mapped[int] = mapped_column(BigInteger)
    reorder_level: Mapped[int] = mapped_column(BigInteger)
    sold: Mapped[int] = mapped_column(BigInteger)  # net of returns, in `sales_days` days
    sales_days: Mapped[int]  # the days that were summed up; 0 in a shop that just opened
    cover_days: Mapped[int]
    suggested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SuggestionRefresh(Base):
    """When a store's suggestions were last rebuilt, also if nothing was found."""

    __tablename__ = "suggestion_refreshes"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SuggestedLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    packs: StrictInt


@dataclass(frozen=True)
class Refreshed:
    products: int
    without_supplier: int


@dataclass(frozen=True)
class SupplierGroup:
    supplier: Supplier | None
    products: int


@dataclass(frozen=True)
class SuggestedProduct:
    suggestion: PurchaseSuggestion
    product: Product
    drafts: list[orders.DraftLine]  # that hold it now, the newest first


def _lock(session: Session, store_id: UUID) -> None:
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"suggestions:{store_id}"},
    )


# ---- rebuilding -------------------------------------------------------------------------------


def _ceil_div(a, b):
    return func.div(a + b - 1, b)  # exact: whole numeric values, neither below 0


def refresh(session: Session, store_id: UUID, now: datetime) -> Refreshed:
    """Replace the store's suggestions with what its figures say now."""
    store = get_store(session, store_id)
    settings = get_checkout_settings(session, store_id)
    _lock(session, store_id)
    session.execute(delete(PurchaseSuggestion).where(PurchaseSuggestion.store_id == store_id))
    session.execute(
        upsert(SuggestionRefresh)
        .values(store_id=store_id, refreshed_at=now)
        .on_conflict_do_update(
            index_elements=[SuggestionRefresh.store_id], set_={"refreshed_at": now}
        )
    )

    last = last_closed_day(store, now)
    first = last - timedelta(days=settings.reorder_sales_days - 1)
    day, sale, level = DailySalesDay, ProductDailySales, ProductStockLevel
    days = (
        select(func.count().label("counted"))
        .where(day.store_id == store_id, day.business_day.between(first, last))
        .cte("days")
    )
    sales = (
        select(
            sale.product_id,
            func.sum(sale.quantity_sold - sale.quantity_returned).label("quantity"),
        )
        .where(sale.store_id == store_id, sale.business_day.between(first, last))
        .group_by(sale.product_id)
        .cte("sales")
    )
    coming = orders.still_to_come(store_id).cte("coming")
    offers = (
        select(
            SupplierProduct.product_id,
            SupplierProduct.supplier_id,
            SupplierProduct.pack_size,
            Supplier.lead_time_days,
        )
        .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
        .where(suppliers.PREFERRED)
        .cte("offers")
    )
    balance = func.coalesce(StockBalance.quantity, 0)
    on_order = func.coalesce(coming.c.quantity, 0)
    found = (
        select(
            level.product_id,
            offers.c.supplier_id,
            offers.c.pack_size,
            offers.c.lead_time_days,
            balance.label("balance"),
            on_order.label("on_order"),
            level.min_level,
            level.reorder_level,
            func.greatest(func.coalesce(sales.c.quantity, 0), 0).label("sold"),
            days.c.counted.label("sales_days"),
            literal(settings.reorder_cover_days).label("cover_days"),
        )
        .select_from(level)
        .join(days, literal(True))
        .join(Product, and_(Product.id == level.product_id, Product.status == "active"))
        .outerjoin(
            StockBalance,
            and_(StockBalance.store_id == store_id, StockBalance.product_id == level.product_id),
        )
        .outerjoin(coming, coming.c.product_id == level.product_id)
        .outerjoin(sales, sales.c.product_id == level.product_id)
        .outerjoin(offers, offers.c.product_id == level.product_id)
        .where(level.store_id == store_id, balance + on_order <= level.reorder_level)
        .cte("found")
    )
    # reorder_rules.packs_needed and suggest, for a product that is at or below its reorder level
    f = found.c
    expected = _ceil_div(f.sold * (f.lead_time_days + f.cover_days), func.greatest(f.sales_days, 1))
    target = func.greatest(f.min_level + expected, f.reorder_level + 1)
    units = target - f.balance - f.on_order  # at least 1
    needed = _ceil_div(units, f.pack_size)  # NULL without a supplier
    values = {
        "store_id": cast(store_id, PurchaseSuggestion.store_id.type),
        **{column.name: column for column in f},
        "packs": case((needed > PACKS_MAX, PACKS_MAX), else_=needed),
        "capped": func.coalesce(needed > PACKS_MAX, False),
        "suggested_at": literal(now, DateTime(timezone=True)),
    }
    written = (
        insert(PurchaseSuggestion)
        .from_select(list(values), select(*values.values()).order_by(f.product_id))
        .returning(PurchaseSuggestion.supplier_id)
        .cte("written")
    )
    products, supplied = session.execute(
        select(func.count(), func.count(written.c.supplier_id)).select_from(written)
    ).one()
    return Refreshed(products, products - supplied)


# ---- reading ----------------------------------------------------------------------------------


def _shown(store_id: UUID):
    """A product discontinued since the rebuild is left out at once."""
    return and_(
        PurchaseSuggestion.store_id == store_id,
        Product.id == PurchaseSuggestion.product_id,
        Product.status == "active",
    )


def refreshed_at(ctx: Ctx) -> datetime | None:
    return ctx.session.scalar(
        select(SuggestionRefresh.refreshed_at).where(SuggestionRefresh.store_id == store_of(ctx))
    )


def groups(ctx: Ctx) -> list[SupplierGroup]:
    """How much is suggested per supplier, by code; the products without one come last."""
    row = PurchaseSuggestion
    counted = (
        select(row.supplier_id, func.count().label("products"))
        .join(Product, _shown(store_of(ctx)))
        .group_by(row.supplier_id)
        .subquery()
    )
    found = ctx.session.execute(
        select(Supplier, counted.c.products)
        .select_from(counted)
        .outerjoin(Supplier, Supplier.id == counted.c.supplier_id)
        .order_by(Supplier.code.nulls_last())
    )
    return [SupplierGroup(*r) for r in found]


def list_products(
    ctx: Ctx, supplier_id: UUID | None, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[SuggestedProduct], str | None]:
    """What to order from one supplier, or (None) what has no supplier to order from; by SKU."""
    row = PurchaseSuggestion
    stmt = (
        select(row, Product)
        .join(Product, _shown(store_of(ctx)))
        .where(row.supplier_id.is_not_distinct_from(supplier_id))
    )
    if cursor:
        sku, last_id = catalogue._decode_cursor(cursor)
        stmt = stmt.where(tuple_(func.lower(Product.sku), Product.id) > tuple_(sku, last_id))
    found = ctx.session.execute(
        stmt.order_by(func.lower(Product.sku), Product.id)
        .limit(limit + 1)
        .execution_options(populate_existing=True)  # a rebuild replaces rows under their keys
    )
    rows = [(suggestion, product) for suggestion, product in found]
    page = rows[:limit]
    drafts = orders.on_drafts(ctx.session, store_of(ctx), [product.id for _, product in page])
    items = [
        SuggestedProduct(suggestion, product, drafts.get(product.id, []))
        for suggestion, product in page
    ]
    return items, catalogue._encode_cursor(page[-1][1]) if len(rows) > limit else None


def store_of(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return ctx.store_id


def refresh_now(ctx: Ctx) -> Refreshed:
    """As the job at night: first the days whose sales are not summed up yet, each committed by
    itself, then the suggestions, also if a day failed."""
    store_id, now, filled = store_of(ctx), ctx.clock.now(), daily_sales.Filled()
    daily_sales.fill_store(ctx.session, store_id, str(store_id), now, filled)
    for failure in filled.failures:
        logger.error("daily sales: %s", " ".join(failure.values()))
    return refresh(ctx.session, store_id, now)


# ---- ordering ---------------------------------------------------------------------------------


Offered = dict[UUID, tuple[UUID | None, int | None]]  # per product: supplier, pack size


def _suggested(ctx: Ctx, store_id: UUID, product_ids: Sequence[UUID]) -> Offered:
    """What was suggested for these products; every one of them must still be."""
    row = PurchaseSuggestion
    suggested = {
        product_id: (supplier, pack_size)
        for product_id, supplier, pack_size in ctx.session.execute(
            select(row.product_id, row.supplier_id, row.pack_size).where(
                row.store_id == store_id, row.product_id.in_(product_ids)
            )
        )
    }
    gone = [str(p) for p in product_ids if p not in suggested]
    if gone:
        raise Conflict(
            "A product is no longer suggested: it may be on an order already",
            code="suggestion_gone",
            details={"product_ids": gone},
        )
    return suggested


def _preferred_now(ctx: Ctx, supplier_id: UUID, product_ids: Sequence[UUID]) -> Offered:
    """What the supplier sells of these products, where it is the preferred one."""
    offer = SupplierProduct
    return {
        product_id: (supplier_id, pack_size)
        for product_id, pack_size in ctx.session.execute(
            select(offer.product_id, offer.pack_size)
            .join(Supplier, Supplier.id == offer.supplier_id)
            .where(
                offer.supplier_id == supplier_id,
                offer.product_id.in_(product_ids),
                suppliers.PREFERRED,
            )
        )
    }


def _refuse_changes(suggested: Offered, current: Offered) -> None:
    changed = [str(p) for p in suggested if suggested[p] != current.get(p)]
    if changed:
        raise Conflict(
            "The supplier or the pack size of a product changed: refresh the suggestions",
            code="suggestion_outdated",
            details={"product_ids": changed},
        )


def order_suggested(
    ctx: Ctx, supplier_id: UUID, lines: Sequence[SuggestedLineIn], idempotency_key: UUID
) -> tuple[PurchaseOrder, bool]:
    """A draft order of the chosen lines, which are then no longer suggested, and whether this
    request made it: sent again with the same key, it returns the first one, and False."""
    store_id = store_of(ctx)
    wanted = [orders.OrderLineIn(product_id=ln.product_id, packs=ln.packs) for ln in lines]
    product_ids = [ln.product_id for ln in lines]
    _lock(ctx.session, store_id)  # a twin waits here, and then finds the key used
    if orders.key_used(ctx.session, idempotency_key):
        return orders.create_order(ctx, supplier_id, wanted, idempotency_key)
    if not lines:
        raise ValidationFailed("The order has no lines", code="order_empty")
    suggested = _suggested(ctx, store_id, product_ids)
    _refuse_changes(suggested, _preferred_now(ctx, supplier_id, product_ids))
    order, created = orders.create_order(ctx, supplier_id, wanted, idempotency_key)
    # An edit may have come in between: the order must be of what was suggested. The refusal
    # undoes it with the caller's transaction.
    ordered = {ln.product_id: (order.supplier_id, ln.pack_size) for ln in order.lines}
    _refuse_changes(suggested, ordered)
    _refuse_changes(suggested, _preferred_now(ctx, supplier_id, product_ids))
    ctx.session.execute(
        delete(PurchaseSuggestion).where(
            PurchaseSuggestion.store_id == store_id,
            PurchaseSuggestion.product_id.in_(product_ids),
        )
    )
    return order, created
