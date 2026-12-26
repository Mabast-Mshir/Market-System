"""Stock counts. Counting is blind: what the system expects, differences and values are only in
the answers of the routes that need stock_counts.post; elsewhere the fields that would hint at
them are null without it. Costs and values are null without costs.view."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.catalogue.service import MAX_PAGE
from supermarket.checkout.rules import divide_round
from supermarket.core.context import Ctx
from supermarket.stock import counts
from supermarket.stock.costing import MICRO
from supermarket.stock.count_models import StockCount
from supermarket.stock.counts import CountSummary, EntryRow, ReviewLine, Scope, UncountedProduct

router = APIRouter(prefix="/api/stock-counts", tags=["stock counts"])

ReadCtx = Annotated[
    Ctx,
    Depends(
        require_any(Permission.STOCK_COUNTS_COUNT, Permission.STOCK_COUNTS_POST), scope="function"
    ),
]
CountCtx = Annotated[Ctx, Depends(require(Permission.STOCK_COUNTS_COUNT), scope="function")]
PostCtx = Annotated[Ctx, Depends(require(Permission.STOCK_COUNTS_POST), scope="function")]
Limit = Annotated[int, Query(ge=1, le=MAX_PAGE)]
Status = Literal["open", "review", "posting", "posted", "cancelled"]
Area = Literal["shelf", "stockroom"]
UnitType = Literal["each", "weight"]


class StockCountBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope
    category_id: UUID | None = None  # with scope category: it and those below it


class CountEntryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    area: Area
    quantity: StrictInt  # base units: pieces, or grams for weighed goods
    # The entries of the product in this area that it replaces: every one the client knows of, as
    # in RecountBody. Left out: it is added to them.
    replaces: Annotated[list[UUID], Field(max_length=1000)] | None = None
    # Earlier entries of the product in this area that the phone has no answer for yet: this one
    # was counted after them, however long each request travels.
    after: Annotated[list[UUID], Field(max_length=1000)] = []
    # How long ago it was counted, for one that had to wait: it is judged by the stock of then.
    # Not part of what makes a request the same one.
    age_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0


class RecountBody(BaseModel):
    """`entry_ids`: every entry of the product the client knows of, also those it has sent
    without an answer yet."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    entry_ids: Annotated[list[UUID], Field(max_length=1000)]


class CountVersionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: StrictInt  # the count's, as it was reviewed


class SendBackBody(CountVersionBody):
    product_ids: Annotated[list[UUID], Field(min_length=1, max_length=1000)]


class CountProgressOut(BaseModel):
    """Of the products that differ, or whose records changed since they were counted."""

    done: int  # failed ones included
    total: int
    failed: int


class StockCountOut(BaseModel):
    id: UUID
    number: str
    scope: Scope
    category_id: UUID | None
    category_name: dict[str, str] | None
    status: Status
    version: int
    created_by_id: UUID | None
    created_by_name: str | None
    created_at: datetime
    posted_by_id: UUID | None  # who started posting it
    posted_by_name: str | None
    posted_at: datetime | None  # when all of it was posted


class StockCountDetailOut(StockCountOut):
    progress: CountProgressOut | None  # once posting started; null without stock_counts.post


class StockCountPage(BaseModel):
    items: list[StockCountOut]
    next_cursor: str | None


class CountEntryOut(BaseModel):
    id: UUID
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: UnitType
    area: Area
    quantity: int
    counted_by_id: UUID | None
    counted_by_name: str | None
    counted_at: datetime
    replaced_at: datetime | None  # by a recount: it no longer counts
    not_found: bool | None  # set to zero by the review; null without stock_counts.post


class CountEntryPage(BaseModel):
    items: list[CountEntryOut]
    next_cursor: str | None


class CountProductOut(BaseModel):
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: UnitType
    counted: bool
    again: bool  # it was counted, and has to be counted again


class CountProductPage(BaseModel):
    items: list[CountProductOut]
    next_cursor: str | None


class ReviewLineOut(BaseModel):
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: UnitType
    counted: int
    expected: int  # when it was counted, and records_changed
    # Mended in the records since it was counted (deliveries corrected, supplier returns voided,
    # corrections by hand): already in `expected`. 0: nothing was.
    records_changed: int
    difference: int
    unit_cost_micro: int | None  # null without costs.view, or unknown, like the value
    value_minor: int | None  # of the difference, below 0 for goods that are missing
    # How long the entry that came latest had waited on its phone. The figures are those of when
    # it was counted, so this is only to be known.
    late_seconds: int
    result: Literal["waiting", "posted", "failed"] | None  # once posting started, if it differs
    error: str | None  # why it failed: its stock was left alone


class ReviewTotalsOut(BaseModel):
    products: int  # counted
    different: int
    # These three are null without costs.view.
    without_cost: int | None  # different ones that are not in the values
    surplus_minor: int | None
    missing_minor: int | None  # 0 or below


class ReviewPage(BaseModel):
    totals: ReviewTotalsOut | None  # on the first page only
    items: list[ReviewLineOut]
    next_cursor: str | None


class UncountedOut(BaseModel):
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: UnitType
    status: Literal["active", "discontinued"]
    quantity: int  # what the system says there is
    unit_cost_micro: int | None  # null without costs.view, or unknown, like the value
    value_minor: int | None


class SetAsideOut(UncountedOut):
    """`why`: goods of it arrived, or were typed in by hand, since the count began; it is or was
    counted in `other_count` since; it came into the category since; or it was to be counted again
    (`recount`), and is not in the count's scope otherwise."""

    why: Literal["arrived", "counted", "category", "recount"]
    other_count: str | None


class UncountedPage(BaseModel):
    count: int  # on all pages: what set-to-zero would set
    pieces: int  # by how much that changes their stock in all, up or down; without weighed goods
    grams: int  # the same of weighed goods
    set_aside: int  # how many are listed by set-aside
    items: list[UncountedOut]
    next_cursor: str | None


class SetAsidePage(BaseModel):
    count: int  # on all pages
    items: list[SetAsideOut]
    next_cursor: str | None


class SetToZeroOut(BaseModel):
    count: StockCountDetailOut
    products: int  # set to zero by this request
    set_aside: int  # left out: to be counted by hand, see set-aside


def _summary_out(s: CountSummary) -> StockCountOut:
    c = s.count
    return StockCountOut(
        id=c.id,
        number=c.number,
        scope=c.scope,
        category_id=c.category_id,
        category_name=s.category_name,
        status=c.status,
        version=c.version,
        created_by_id=c.created_by,
        created_by_name=s.created_by_name,
        created_at=c.created_at,
        posted_by_id=c.posted_by,
        posted_by_name=s.posted_by_name,
        posted_at=c.posted_at,
    )


def _may_post(ctx: Ctx) -> bool:
    return Permission.STOCK_COUNTS_POST in ctx.permissions


def _count_out(ctx: Ctx, count: StockCount) -> StockCountDetailOut:
    progress = None
    if _may_post(ctx) and count.status in ("posting", "posted"):
        done = counts.progress(ctx.session, count.id)
        progress = CountProgressOut(done=done.done, total=done.total, failed=done.failed)
    summary = _summary_out(counts.summary_of(ctx, count))
    return StockCountDetailOut(**dict(summary), progress=progress)


def _entry_out(ctx: Ctx, row: EntryRow) -> CountEntryOut:
    entry = row.entry
    return CountEntryOut(
        id=entry.id,
        product_id=entry.product_id,
        sku=row.product.sku,
        name=row.product.name,
        unit_type=row.product.unit_type,
        area=entry.area,
        quantity=entry.quantity,
        counted_by_id=entry.counted_by,
        counted_by_name=row.counted_by_name,
        counted_at=entry.counted_at,
        replaced_at=entry.replaced_at,
        not_found=entry.not_found if _may_post(ctx) else None,
    )


def _value(quantity: int, cost: int | None) -> int | None:
    """Of a difference or a balance: below 0 like the quantity, unlike the value of stock."""
    return None if cost is None else divide_round(quantity * cost, MICRO)


def _uncounted_values(ctx: Ctx, row: UncountedProduct) -> dict[str, Any]:
    costs = Permission.COSTS_VIEW in ctx.permissions
    return {
        "product_id": row.product.id,
        "sku": row.product.sku,
        "name": row.product.name,
        "unit_type": row.product.unit_type,
        "status": row.product.status,
        "quantity": row.quantity,
        "unit_cost_micro": row.unit_cost_micro if costs else None,
        "value_minor": _value(row.quantity, row.unit_cost_micro) if costs else None,
    }


def _line_out(line: ReviewLine, costs: bool) -> ReviewLineOut:
    cost = line.unit_cost_micro if costs else None
    return ReviewLineOut(
        product_id=line.product_id,
        sku=line.sku,
        name=line.name,
        unit_type=line.unit_type,
        counted=line.counted,
        expected=line.expected,
        records_changed=line.records_changed,
        difference=line.difference,
        unit_cost_micro=cost,
        value_minor=_value(line.difference, cost),
        late_seconds=line.late_seconds,
        result=line.result,
        error=line.error,
    )


@router.get("")
def list_counts(
    ctx: ReadCtx,
    status: Status | None = None,
    cursor: str | None = None,
    limit: Limit = counts.PAGE_SIZE,
) -> StockCountPage:
    """Newest first."""
    items, next_cursor = counts.list_counts(ctx, status=status, cursor=cursor, limit=limit)
    return StockCountPage(items=[_summary_out(s) for s in items], next_cursor=next_cursor)


@router.put("/{count_id}")
def create_count(count_id: UUID, body: StockCountBody, ctx: CountCtx) -> StockCountDetailOut:
    """Start a count under an id the client chose; sent again, it answers the same one."""
    return _count_out(ctx, counts.create_count(ctx, count_id, body.scope, body.category_id))


@router.get("/{count_id}")
def get_count(count_id: UUID, ctx: ReadCtx) -> StockCountDetailOut:
    return _count_out(ctx, counts.get_count(ctx, count_id))


@router.get("/{count_id}/products")
def list_products(
    count_id: UUID, ctx: ReadCtx, cursor: str | None = None, limit: Limit = counts.PAGE_SIZE
) -> CountProductPage:
    """What to count: the products of a count of negative stock, and in every count those that
    have to be counted again."""
    items, next_cursor = counts.list_products(ctx, count_id, cursor=cursor, limit=limit)
    return CountProductPage(
        items=[
            CountProductOut(
                product_id=p.id,
                sku=p.sku,
                name=p.name,
                unit_type=p.unit_type,
                counted=counted,
                again=again,
            )
            for p, counted, again in items
        ],
        next_cursor=next_cursor,
    )


@router.get("/{count_id}/entries")
def list_entries(
    count_id: UUID,
    ctx: ReadCtx,
    product_id: UUID | None = None,
    cursor: str | None = None,
    limit: Limit = counts.PAGE_SIZE,
) -> CountEntryPage:
    """The entries that count, the latest first, without those a recount replaced."""
    items, next_cursor = counts.list_entries(
        ctx, count_id, product_id=product_id, cursor=cursor, limit=limit
    )
    return CountEntryPage(items=[_entry_out(ctx, row) for row in items], next_cursor=next_cursor)


@router.put("/{count_id}/entries/{entry_id}")
def add_entry(count_id: UUID, entry_id: UUID, body: CountEntryBody, ctx: CountCtx) -> CountEntryOut:
    """Add what was found, under an id the client chose, or replace what was counted of the
    product in the area. Sent again, it changes nothing."""
    entry = counts.add_entry(
        ctx,
        count_id,
        entry_id,
        product_id=body.product_id,
        area=body.area,
        quantity=body.quantity,
        replaces=body.replaces,
        after=body.after,
        age_seconds=body.age_seconds,
    )
    return _entry_out(ctx, counts.entry_row(ctx, entry))


@router.post("/{count_id}/recount", status_code=204)
def recount(count_id: UUID, body: RecountBody, ctx: CountCtx) -> None:
    """Replace a product's entries, so that it can be counted again from nothing."""
    counts.recount(ctx, count_id, body.product_id, body.entry_ids)


@router.post("/{count_id}/take-out", status_code=204)
def take_out(count_id: UUID, body: RecountBody, ctx: ReadCtx) -> None:
    """Take a product that was scanned by mistake out of the count, with all its entries. Whoever
    may post the count may also do so while reviewing it."""
    counts.take_out(ctx, count_id, body.product_id, body.entry_ids)


@router.post("/{count_id}/to-review")
def to_review(count_id: UUID, ctx: CountCtx) -> StockCountDetailOut:
    """Counting is finished: no more entries, unless the count is reopened."""
    return _count_out(ctx, counts.to_review(ctx, count_id))


@router.post("/{count_id}/reopen")
def reopen(count_id: UUID, ctx: CountCtx) -> StockCountDetailOut:
    return _count_out(ctx, counts.reopen(ctx, count_id))


@router.post("/{count_id}/cancel")
def cancel(count_id: UUID, ctx: CountCtx) -> StockCountDetailOut:
    """Until posting starts."""
    return _count_out(ctx, counts.cancel(ctx, count_id))


@router.get("/{count_id}/review")
def review(
    count_id: UUID,
    ctx: PostCtx,
    only_failed: bool = False,
    cursor: str | None = None,
    limit: Limit = counts.PAGE_SIZE,
) -> ReviewPage:
    """The counted products, the largest difference in value first, then the differences without
    a known value by quantity, then those that agree."""
    costs = Permission.COSTS_VIEW in ctx.permissions
    items, next_cursor = counts.review_lines(
        ctx, count_id, only_failed=only_failed, cursor=cursor, limit=limit
    )
    totals = None
    if cursor is None:
        t = counts.review_totals(ctx, count_id)
        totals = ReviewTotalsOut(
            products=t.products,
            different=t.different,
            without_cost=t.without_cost if costs else None,
            surplus_minor=divide_round(t.surplus_micro, MICRO) if costs else None,
            missing_minor=divide_round(t.missing_micro, MICRO) if costs else None,
        )
    return ReviewPage(
        totals=totals, items=[_line_out(line, costs) for line in items], next_cursor=next_cursor
    )


@router.get("/{count_id}/uncounted")
def list_uncounted(
    count_id: UUID, ctx: PostCtx, cursor: str | None = None, limit: Limit = counts.PAGE_SIZE
) -> UncountedPage:
    """The products in the count's scope that have stock and were not counted, by SKU, without
    those that set-aside lists."""
    page = counts.list_uncounted(ctx, count_id, cursor=cursor, limit=limit)
    return UncountedPage(
        count=page.not_found,
        pieces=page.pieces,
        grams=page.grams,
        set_aside=page.set_aside,
        items=[UncountedOut(**_uncounted_values(ctx, row)) for row in page.items],
        next_cursor=page.next_cursor,
    )


@router.get("/{count_id}/set-aside")
def list_set_aside(
    count_id: UUID, ctx: PostCtx, cursor: str | None = None, limit: Limit = counts.PAGE_SIZE
) -> SetAsidePage:
    """The products that were not counted either, but arrived or were counted since the count
    began: set-to-zero leaves them alone, count them by hand."""
    page = counts.list_set_aside(ctx, count_id, cursor=cursor, limit=limit)
    return SetAsidePage(
        count=page.set_aside,
        items=[
            SetAsideOut(**_uncounted_values(ctx, row), why=row.why, other_count=row.other_count)
            for row in page.items
        ],
        next_cursor=page.next_cursor,
    )


@router.post("/{count_id}/send-back")
def send_back(count_id: UUID, body: SendBackBody, ctx: PostCtx) -> StockCountDetailOut:
    """Have these products counted again from nothing: the count is open again."""
    return _count_out(ctx, counts.send_back(ctx, count_id, body.version, body.product_ids))


@router.post("/{count_id}/set-to-zero")
def set_to_zero(count_id: UUID, body: CountVersionBody, ctx: PostCtx) -> SetToZeroOut:
    """Not found: count 0 of every product that `uncounted` lists."""
    count, products, left_out = counts.set_to_zero(ctx, count_id, body.version)
    return SetToZeroOut(count=_count_out(ctx, count), products=products, set_aside=left_out)


@router.post("/{count_id}/post")
def post_count(count_id: UUID, body: CountVersionBody, ctx: PostCtx) -> StockCountDetailOut:
    """Correct the stock. A large count is then `posting`: the worker does it, and `progress`
    tells how far it is."""
    return _count_out(ctx, counts.post_count(ctx, count_id, body.version))
