"""Scheduled price lists: a CSV of future prices, checked as a whole, then applied as one batch.

The file is `sku,price,effective_from,effective_to`. Times are local to the store; a date alone
means the business-day cut-off of that date.
"""

import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, tuple_

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.auth.models import User
from supermarket.catalogue.csv_io import (
    ErrorList,
    MalformedCsv,
    RowError,
    decode_csv_bytes,
    iter_records,
    unescape_cell,
)
from supermarket.catalogue.models import Product
from supermarket.checkout.rules import business_day_end, contains_card_number
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.money import InvalidAmount, parse_amount
from supermarket.pricing.models import Price
from supermarket.pricing.promotion_service import decode_time_cursor, encode_time_cursor
from supermarket.pricing.service import (
    NewPrice,
    cancel_price,
    current_prices,
    ends_too_early,
    schedule_prices,
    starts_in_past,
)
from supermarket.stores.models import Store
from supermarket.stores.service import get_store

MAX_ROWS = 20_000
PAGE_SIZE = 50
UPCOMING_WINDOW = timedelta(days=30)
MAX_FILENAME = 200
_COLUMNS = ("sku", "price", "effective_from", "effective_to")
_REQUIRED = ("sku", "price", "effective_from")
_MOMENT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}(:[0-9]{2})?)?")


@dataclass(frozen=True)
class PriceChange:
    product_id: UUID
    sku: str
    current_minor: int | None
    new_minor: int
    effective_from: datetime
    effective_to: datetime | None


@dataclass(frozen=True)
class PriceListCheck:
    rows: int
    errors: list[RowError]
    changes: list[PriceChange]


@dataclass(frozen=True)
class PriceListResult:
    scheduled: int
    batch_id: UUID


@dataclass(frozen=True)
class UpcomingPrice:
    price_id: UUID
    product_id: UUID
    sku: str
    name: str
    current_minor: int | None
    new_minor: int
    effective_from: datetime
    effective_to: datetime | None
    created_by_username: str | None


@dataclass(frozen=True)
class UpcomingPage:
    items: list[UpcomingPrice]
    next_cursor: str | None


def _store(ctx: Ctx) -> Store:
    if ctx.store_id is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return get_store(ctx.session, ctx.store_id)


# ---- the file --------------------------------------------------------------------------------


def _parse_moment(text: str, timezone: str, cutoff: time) -> datetime | None:
    """The UTC instant a local date-time or date means; None if it means none.

    A time skipped by the spring-forward does not exist. One repeated by the autumn fall-back
    is its first occurrence.
    """
    if not _MOMENT.fullmatch(text):
        return None
    try:
        if "T" not in text:
            # the cut-off of a date is where the previous business day ends
            return business_day_end(
                date.fromisoformat(text) - timedelta(days=1), timezone, cutoff
            ).astimezone(UTC)
        zone = ZoneInfo(timezone)
        local = datetime.fromisoformat(text)
        at = local.replace(tzinfo=zone).astimezone(UTC)
        return at if at.astimezone(zone).replace(tzinfo=None) == local else None
    except ValueError, OverflowError:
        return None


def _read(data: bytes, errors: ErrorList) -> tuple[list[tuple[int, dict[str, str]]], int]:
    """The data rows as {column: cell} with their line numbers, and how many rows were seen."""
    text = decode_csv_bytes(data)
    rows: list[tuple[int, dict[str, str]]] = []
    keys: list[str] | None = None
    count = 0
    try:
        for line, cells in iter_records(text):
            if keys is None:
                keys = [c.strip().lower() for c in cells]
                if not _check_header(keys, line, errors):
                    return [], 0
                continue
            if count >= MAX_ROWS:
                errors.add(line, None, "too_many_rows", f"More than {MAX_ROWS} rows")
                break
            count += 1
            if len(cells) > len(keys):
                message = f"{len(cells)} cells but {len(keys)} columns"
                errors.add(line, None, "column_count", message)
                continue
            values: dict[str, str] = {}
            for key, raw in zip(keys, cells + [""] * (len(keys) - len(cells)), strict=True):
                if "\x00" in raw:
                    errors.add(line, key, "invalid_text", "Cell contains an invalid character")
                    break
                values[key] = unescape_cell(raw.strip())
            else:
                rows.append((line, values))
    except MalformedCsv as exc:
        errors.add(exc.line, None, "malformed_csv", str(exc))
    else:
        if keys is None:
            errors.add(1, None, "empty_file", "The file is empty")
        elif count == 0:
            errors.add(1, None, "no_rows", "The file has a header but no rows")
    return rows, count


def _check_header(keys: list[str], line: int, errors: ErrorList) -> bool:
    before = errors.total
    for i, key in enumerate(keys):
        if key not in _COLUMNS:
            errors.add(line, key[:40], "unknown_column", f"Unknown column {key[:40]!r}")
        elif key in keys[:i]:
            errors.add(line, key, "duplicate_column", f"Column {key!r} appears twice")
    for key in _REQUIRED:
        if key not in keys:
            errors.add(line, key, "missing_column", f"Column {key} is required")
    return errors.total == before


# ---- check and apply -------------------------------------------------------------------------


def _validate(ctx: Ctx, data: bytes, now: datetime) -> PriceListCheck:
    store = _store(ctx)
    errors = ErrorList()
    rows, count = _read(data, errors)

    wanted = {values["sku"].lower() for _, values in rows if values["sku"]}
    products: dict[str, tuple[UUID, str]] = {}
    if wanted:
        for product_id, sku in ctx.session.execute(
            select(Product.id, Product.sku).where(func.lower(Product.sku).in_(wanted))
        ):
            products[sku.lower()] = (product_id, sku)
    current = current_prices(ctx.session, store.id, [p for p, _ in products.values()], now)

    changes: list[PriceChange] = []
    seen: dict[tuple[str, datetime], int] = {}  # (lower SKU, start) -> first line
    for line, values in rows:
        before = errors.total
        for column in _REQUIRED:
            if not values[column]:
                errors.add(line, column, "required", f"{column} is required")
        sku = values["sku"]
        product = products.get(sku.lower())
        if sku and product is None:
            errors.add(line, "sku", "unknown_sku", f"Unknown SKU {sku[:40]!r}")

        amount_minor = None
        if values["price"]:
            try:
                amount_minor = parse_amount(values["price"], store.currency_exponent)
            except InvalidAmount:
                message = f"Invalid price {values['price'][:40]!r}"
                errors.add(line, "price", "invalid_price", message)

        moments: dict[str, datetime | None] = {}
        for column in ("effective_from", "effective_to"):
            text = values.get(column, "")
            moments[column] = None
            if text:
                moments[column] = _parse_moment(text, store.timezone, store.business_day_cutoff)
                if moments[column] is None:
                    message = f"Invalid date or time {text[:40]!r}"
                    errors.add(line, column, "invalid_date", message)

        start, end = moments["effective_from"], moments["effective_to"]
        if start is not None:
            if starts_in_past(start, now):
                errors.add(line, "effective_from", "effective_in_past", "The start is in the past")
            if ends_too_early(start, end):
                errors.add(line, "effective_to", "invalid_period", "End must be after the start")
            first = seen.setdefault((sku.lower(), start), line)
            if sku and first != line:
                message = f"Same SKU and start as line {first}"
                errors.add(line, "effective_from", "duplicate_sku_period", message)

        if errors.total == before:
            assert product is not None and start is not None and amount_minor is not None
            price = current.get(product[0])
            change = PriceChange(
                product_id=product[0],
                sku=product[1],
                current_minor=price.amount_minor if price else None,
                new_minor=amount_minor,
                effective_from=start,
                effective_to=end,
            )
            changes.append(change)

    listed = sorted(errors.items, key=lambda e: e.line)
    return PriceListCheck(count, listed, changes)


def check_price_list(ctx: Ctx, data: bytes) -> PriceListCheck:
    """Validate every row against the database; writes nothing."""
    return _validate(ctx, data, ctx.clock.now())


def _replay(ctx: Ctx, batch_id: UUID, sha256: str, expected_rows: int) -> PriceListResult | None:
    """The stored result if this batch was already applied; None if it has not been."""
    in_batch = Price.batch_id == batch_id
    count = ctx.session.scalar(select(func.count()).select_from(Price).where(in_batch))
    if not count:
        return None
    applied = ctx.session.scalar(
        select(AuditLog.after).where(
            AuditLog.action == "price_list.apply",
            AuditLog.entity_type == "price_list",
            AuditLog.entity_id == str(batch_id),
            AuditLog.store_id == _store(ctx).id,
        )
    )
    if count != expected_rows or applied is None or applied.get("sha256") != sha256:
        raise Conflict("This batch id was used for another price list", code="idempotency_conflict")
    return PriceListResult(scheduled=count, batch_id=batch_id)


def apply_price_list(
    ctx: Ctx, data: bytes, *, batch_id: UUID, expected_rows: int, filename: str = ""
) -> PriceListResult:
    """Schedule every row as one batch, or nothing at all.

    The client names the batch, so a request repeated after an unknown outcome returns the
    first result instead of scheduling the list twice.
    """
    # held to the end of the transaction: a concurrent twin waits, then replays
    ctx.session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"price-list:{batch_id}", 0)))
    )
    sha256 = hashlib.sha256(data).hexdigest()
    if replay := _replay(ctx, batch_id, sha256, expected_rows):
        return replay
    now = ctx.clock.now()  # one moment for the check and the write
    check = _validate(ctx, data, now)
    if check.errors:
        raise ValidationFailed(
            "The file has errors; nothing was scheduled",
            code="price_list_invalid",
            details={"rows": check.rows, "errors": [asdict(e) for e in check.errors]},
        )
    if check.rows != expected_rows:
        raise Conflict(
            "The file is not the one that was checked; check it again",
            code="price_list_changed",
            details={"rows": check.rows},
        )
    rows = [
        NewPrice(c.product_id, c.new_minor, c.effective_from, c.effective_to) for c in check.changes
    ]
    name = filename.replace("\x00", "")
    with ctx.session.begin_nested():
        schedule_prices(ctx, rows, batch_id=batch_id, now=now)
        audit.record(
            ctx,
            action="price_list.apply",
            entity_type="price_list",
            entity_id=batch_id,
            after={
                "batch_id": batch_id,
                "rows": len(rows),
                "sha256": sha256,
                # §2: a card number is never stored, not even as a file name
                "filename": None if contains_card_number(name) else name[:MAX_FILENAME],
            },
        )
    return PriceListResult(scheduled=len(rows), batch_id=batch_id)


# ---- upcoming changes and cancelling ----------------------------------------------------------


def upcoming_prices(
    ctx: Ctx, *, from_: datetime | None, to: datetime | None, cursor: str | None
) -> UpcomingPage:
    """Prices starting in [from_, to), soonest first; by default the next 30 days.

    Without `from_`, a price starting at this very moment is in effect, not upcoming.
    """
    store = _store(ctx)
    now = ctx.clock.now()
    stmt = (
        select(Price, Product.sku, Product.name, User.username)
        .join(Product, Product.id == Price.product_id)
        .outerjoin(User, User.id == Price.created_by)
        .where(
            Price.store_id == store.id,
            Price.cancelled_at.is_(None),
            Price.effective_from > now if from_ is None else Price.effective_from >= from_,
            Price.effective_from < (to or now + UPCOMING_WINDOW),
        )
    )
    if cursor:
        after, last_id = decode_time_cursor(cursor)
        stmt = stmt.where(tuple_(Price.effective_from, Price.id) > tuple_(after, last_id))
    rows = ctx.session.execute(
        stmt.order_by(Price.effective_from, Price.id).limit(PAGE_SIZE + 1)
    ).all()
    more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    current = current_prices(ctx.session, store.id, [r.Price.product_id for r in rows], now)
    items = [
        UpcomingPrice(
            price_id=price.id,
            product_id=price.product_id,
            sku=sku,
            name=name.get(store.default_locale) or next(iter(name.values()), ""),
            current_minor=(
                current[price.product_id].amount_minor if price.product_id in current else None
            ),
            new_minor=price.amount_minor,
            effective_from=price.effective_from,
            effective_to=price.effective_to,
            created_by_username=username,
        )
        for price, sku, name, username in rows
    ]
    last = items[-1] if more else None
    return UpcomingPage(
        items, encode_time_cursor(last.effective_from, last.price_id) if last else None
    )


def cancel_batch(ctx: Ctx, batch_id: UUID) -> int:
    """Cancel the batch's prices that have not started; returns how many."""
    store = _store(ctx)
    in_batch = (Price.batch_id == batch_id, Price.store_id == store.id)
    if ctx.session.scalar(select(Price.id).where(*in_batch).limit(1)) is None:
        raise NotFound("Price list not found", code="batch_not_found")
    pending = ctx.session.scalars(
        select(Price.id)
        .where(*in_batch, Price.cancelled_at.is_(None), Price.effective_from > ctx.clock.now())
        .order_by(Price.id)
        .with_for_update()
    ).all()
    cancelled = 0
    for price_id in pending:
        try:
            cancel_price(ctx, price_id)
        except ValidationFailed as exc:
            if exc.code != "price_already_effective":  # it started while we were cancelling
                raise
        else:
            cancelled += 1
    audit.record(
        ctx,
        action="price_list.cancel",
        entity_type="price_list",
        entity_id=batch_id,
        after={"batch_id": batch_id, "cancelled": cancelled},
    )
    return cancelled
