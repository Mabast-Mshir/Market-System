"""What to reorder: rebuilt every night and on request, turned into a draft order by a manager.

A store's suggestions are rebuilt as a whole by one statement: every active product with levels
whose stock, with what is on order, is at or below its reorder level. Each row keeps the figures
it was worked out from. A product without a preferred supplier (chosen, and active) has its
figures but no packs. A draft order is not on order yet: until it is sent, a rebuild suggests its
products again.

Everything that writes a store's suggestions first takes the store's suggestion lock (advisory),
before any lock of an order: two rebuilds, or a rebuild and an order, follow one another.
"""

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
    cast,
    delete,
    func,
    insert,
    literal,
    select,
    text,
    tuple_,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from supermarket.catalogue import service as catalogue
from supermarket.catalogue.models import Product
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.db import Base
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.purchasing import orders
from supermarket.purchasing.order_models import PurchaseOrder
from supermarket.stock.daily_sales import last_closed_day
from supermarket.stock.models import DailySalesDay, ProductDailySales, StockBalance
from supermarket.stores.service import get_store
from supermarket.suppliers import service as suppliers
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct

PAGE_SIZE = 50


class PurchaseSuggestion(Base):
    """Quantities are in base units, as they were at `suggested_at`."""

    __tablename__ = "purchase_suggestions"

    store_id: Mapped[UUID] = mapped_column(ForeignKey("stores.id"), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(ForeignKey("products.id"), primary_key=True)
    # These four are NULL together: no preferred supplier.
    supplier_id: Mapped[UUID | None] = mapped_column(ForeignKey("suppliers.id"))
    pack_size: Mapped[int | None]
    packs: Mapped[int | None] = mapped_column(BigInteger)
    lead_time_days: Mapped[int | None]
    balance: Mapped[int] = mapped_column(BigInteger)
    on_order: Mapped[int] = mapped_column(BigInteger)
    min_level: Mapped[int] = mapped_column(BigInteger)
    reorder_level: Mapped[int] = mapped_column(BigInteger)
    sold: Mapped[int] = mapped_column(BigInteger)  # net of returns, in `sales_days` days
    sales_days: Mapped[int]  # the days that were summed up; 0 in a shop that just opened
    cover_days: Mapped[int]
    suggested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    suggested_at: datetime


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
    # reorder_rules.suggest, for a product that is at or below its reorder level
    f = found.c
    expected = _ceil_div(f.sold * (f.lead_time_days + f.cover_days), func.greatest(f.sales_days, 1))
    needed = func.greatest(f.min_level + expected - f.balance - f.on_order, 1)
    values = {
        "store_id": cast(store_id, PurchaseSuggestion.store_id.type),
        **{column.name: column for column in f},
        "packs": _ceil_div(needed, f.pack_size),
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


def groups(ctx: Ctx) -> list[SupplierGroup]:
    """How much is suggested per supplier, by code; the products without one come last."""
    row = PurchaseSuggestion
    counted = (
        select(
            row.supplier_id,
            func.count().label("products"),
            func.max(row.suggested_at).label("suggested_at"),
        )
        .join(Product, _shown(store_of(ctx)))
        .group_by(row.supplier_id)
        .subquery()
    )
    found = ctx.session.execute(
        select(Supplier, counted.c.products, counted.c.suggested_at)
        .select_from(counted)
        .outerjoin(Supplier, Supplier.id == counted.c.supplier_id)
        .order_by(Supplier.code.nulls_last())
    )
    return [SupplierGroup(*r) for r in found]


def list_products(
    ctx: Ctx, supplier_id: UUID | None, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[tuple[PurchaseSuggestion, Product]], str | None]:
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
    items = rows[:limit]
    return items, catalogue._encode_cursor(items[-1][1]) if len(rows) > limit else None


# ---- ordering ---------------------------------------------------------------------------------


def store_of(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return ctx.store_id


def _check_current(
    ctx: Ctx, store_id: UUID, supplier_id: UUID, product_ids: Sequence[UUID]
) -> None:
    """Every product is still suggested, from this supplier and in packs of the size shown."""
    row, offer, session = PurchaseSuggestion, SupplierProduct, ctx.session
    suggested = {
        product_id: (supplier, pack_size)
        for product_id, supplier, pack_size in session.execute(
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
    current = {
        product_id: (supplier_id, pack_size)
        for product_id, pack_size in session.execute(
            select(offer.product_id, offer.pack_size)
            .join(Supplier, Supplier.id == offer.supplier_id)
            .where(
                offer.supplier_id == supplier_id,
                offer.product_id.in_(product_ids),
                suppliers.PREFERRED,
            )
        )
    }
    changed = [str(p) for p in product_ids if suggested[p] != current.get(p)]
    if changed:
        raise Conflict(
            "The supplier or the pack size of a product changed: refresh the suggestions",
            code="suggestion_outdated",
            details={"product_ids": changed},
        )


def order_suggested(
    ctx: Ctx, supplier_id: UUID, lines: Sequence[SuggestedLineIn], idempotency_key: UUID
) -> PurchaseOrder:
    """A draft order of the chosen lines, which are then no longer suggested. Sent again with
    the same key, it returns the order made the first time."""
    store_id = store_of(ctx)
    wanted = [orders.OrderLineIn(product_id=ln.product_id, packs=ln.packs) for ln in lines]
    product_ids = [ln.product_id for ln in lines]
    _lock(ctx.session, store_id)  # a twin waits here, and then finds the key used
    replayed = orders.key_used(ctx.session, idempotency_key)
    if not replayed:
        if not lines:
            raise ValidationFailed("The order has no lines", code="order_empty")
        _check_current(ctx, store_id, supplier_id, product_ids)
    order = orders.create_order(ctx, supplier_id, wanted, idempotency_key)
    if not replayed:
        ctx.session.execute(
            delete(PurchaseSuggestion).where(
                PurchaseSuggestion.store_id == store_id,
                PurchaseSuggestion.product_id.in_(product_ids),
            )
        )
    return order
