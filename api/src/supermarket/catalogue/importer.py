"""Product CSV import: validate the whole file against the database, then write in one go.

Lookups are batched (a bounded number of queries however many rows the file has); the writes go
through the catalogue and pricing services so audit and locking conventions stay in one place.
"""

import hashlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.csv_io import ProductRow, RowError, decode_csv_bytes, parse_product_csv
from supermarket.catalogue.import_writer import (
    CategoryKey,
    Existing,
    Plan,
    apply_plans,
    diff_plan,
    lookup_category,
)
from supermarket.catalogue.models import Barcode, Category, Product
from supermarket.catalogue.service import (
    LOCALE_PATTERN,
    PLU_INDEX,
    SKU_INDEX,
    SKU_PATTERN,
    UNIT_TYPE_IN_USE,
    constraint_name,
    supplied_products,
)
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.pricing.codes import shop_codes_in_use
from supermarket.pricing.models import TaxClass
from supermarket.pricing.service import current_prices
from supermarket.stock.models import StockMovement
from supermarket.stores.models import Store
from supermarket.stores.service import get_store

CHUNK = 5000
MAX_ERRORS = 1000
SHOP_CODE_NAMES = {
    "markdown": "markdown sticker",
    "member_card": "member card",
    "case": "case barcode",
}


@dataclass
class ImportReport:
    valid: bool
    rows: int
    creates: int
    updates: int
    price_changes: int
    errors: list[RowError] = field(default_factory=list)


def _chunks[T](items: Sequence[T]) -> Iterator[Sequence[T]]:
    for i in range(0, len(items), CHUNK):
        yield items[i : i + CHUNK]


def _category_map(ctx: Ctx, locale: str) -> dict[tuple[UUID | None, str], UUID]:
    """(parent id, lower default-locale name) -> category id, for every category (one query)."""
    out: dict[tuple[UUID | None, str], UUID] = {}
    for cid, parent, name in ctx.session.execute(
        select(Category.id, Category.parent_id, Category.name[locale].astext)
    ):
        if name:
            out[(parent, name.lower())] = cid
    return out


def _validate(
    ctx: Ctx, store: Store, rows: list[ProductRow], errors: list[RowError]
) -> tuple[list[Plan], dict[str, UUID], dict[CategoryKey, UUID]]:
    session = ctx.session
    can_price = Permission.PRICES_EDIT in ctx.permissions

    def fail(row: ProductRow, column: str | None, code: str, message: str) -> None:
        if len(errors) < MAX_ERRORS:
            errors.append(RowError(row.line, column, code, message))

    tax_ids = {code: tid for code, tid in session.execute(select(TaxClass.code, TaxClass.id))}

    existing: dict[str, Existing] = {}
    skus = [r.sku.lower() for r in rows]
    for chunk in _chunks(skus):
        for p in session.execute(
            select(
                Product.id,
                Product.sku,
                Product.name,
                Product.brand,
                Product.category_id,
                Product.unit_type,
                Product.tax_class_id,
                Product.status,
                Product.plu,
                Product.track_expiry,
            ).where(func.lower(Product.sku).in_(chunk))
        ):
            existing[p.sku.lower()] = Existing(*p)

    owners: dict[str, UUID] = {}
    codes = [c for r in rows for c in r.barcodes or []]
    for chunk in _chunks(codes):
        for code, owner in session.execute(
            select(Barcode.code, Barcode.product_id).where(Barcode.code.in_(chunk))
        ):
            owners[code] = owner
    # R17: a new barcode may not take a shop-issued code (a sticker, a member card, ...).
    shop_codes = shop_codes_in_use(session, [c for c in codes if c not in owners])

    plu_owners: dict[str, UUID] = {}
    plus = [r.plu for r in rows if r.plu]
    for chunk in _chunks(plus):
        for plu, owner in session.execute(
            select(Product.plu, Product.id).where(Product.plu.in_(chunk))
        ):
            plu_owners[plu] = owner

    categories = (
        _category_map(ctx, store.default_locale) if any(r.category_path for r in rows) else {}
    )

    plans: list[Plan] = []
    for row in rows:
        plan = Plan(row, existing.get(row.sku.lower()))
        plans.append(plan)
        ex = plan.existing
        ok = True
        if not SKU_PATTERN.fullmatch(row.sku):
            fail(row, "sku", "invalid_sku", "SKU must be 1 to 40 letters, digits, . - or _")
            ok = False
        for locale in row.names:
            if len(locale) > 35 or not LOCALE_PATTERN.fullmatch(locale):
                fail(row, "name", "invalid_locale", f"Invalid locale code {locale[:35]!r}")
                ok = False
        if row.tax_class is not None:
            plan.tax_id = tax_ids.get(row.tax_class)
            if plan.tax_id is None:
                fail(
                    row, "tax_class", "unknown_tax_class", f"Unknown tax class {row.tax_class[:40]}"
                )
                ok = False
        if ex is None:
            for column, value in (("unit_type", row.unit_type), ("tax_class", row.tax_class)):
                if value is None:
                    fail(row, column, "required_for_new", f"{column} is required for a new product")
                    ok = False
        if row.plu is not None:
            plu_owner = plu_owners.get(row.plu)
            if plu_owner is not None and (ex is None or plu_owner != ex.id):
                fail(row, "plu", "plu_taken", f"PLU {row.plu} belongs to another product")
                ok = False
        for code in row.barcodes or []:
            owner = owners.get(code)
            if owner is not None and (ex is None or owner != ex.id):
                fail(row, "barcodes", "barcode_taken", f"Barcode {code} belongs to another product")
                ok = False
            elif code in shop_codes:
                kind = SHOP_CODE_NAMES.get(shop_codes[code], shop_codes[code])
                fail(row, "barcodes", "code_in_use", f"Code {code} is already a {kind}")
                ok = False
            elif owner is None:
                plan.new_barcodes.append(code)
        if not ok:
            continue
        if ex is not None:
            diff_plan(plan, ex, lambda path: lookup_category(path, categories))
    _check_unit_type_locks(ctx, plans, fail)
    _check_prices(ctx, plans, can_price, fail)
    return plans, tax_ids, categories


def _check_unit_type_locks(ctx: Ctx, plans: list[Plan], fail: Callable[..., None]) -> None:
    changing = {p.existing.id: p for p in plans if p.existing and "unit_type" in p.patch}
    ids = list(changing)
    for chunk in _chunks(ids):
        for pid in ctx.session.scalars(
            select(StockMovement.product_id).where(StockMovement.product_id.in_(chunk)).distinct()
        ):
            plan = changing[pid]
            fail(
                plan.row,
                "unit_type",
                "unit_type_locked",
                "The unit type cannot change once the product has stock movements",
            )
            plan.patch.pop("unit_type")
        for pid in supplied_products(ctx.session, chunk):
            plan = changing[pid]
            if "unit_type" in plan.patch:
                fail(plan.row, "unit_type", "unit_type_in_use", UNIT_TYPE_IN_USE)
                plan.patch.pop("unit_type")


def _check_prices(ctx: Ctx, plans: list[Plan], can_price: bool, fail: Callable[..., None]) -> None:
    assert ctx.store_id is not None
    now = ctx.clock.now()
    current: dict[UUID, int] = {}
    ids = [p.existing.id for p in plans if p.existing and p.row.price_minor is not None]
    for chunk in _chunks(ids):
        current.update(
            {
                pid: price.amount_minor
                for pid, price in current_prices(ctx.session, ctx.store_id, chunk, now).items()
            }
        )
    for plan in plans:
        wanted = plan.row.price_minor
        if wanted is None:
            continue
        if plan.existing is not None and current.get(plan.existing.id) == wanted:
            continue
        if not can_price:
            fail(plan.row, "price", "forbidden_price_change", "Changing prices needs prices.edit")
            continue
        plan.price_minor = wanted


def _count(plans: list[Plan]) -> tuple[int, int, int]:
    creates = sum(1 for p in plans if p.existing is None)
    updates = sum(1 for p in plans if p.existing is not None and (p.patch or p.new_barcodes))
    prices = sum(1 for p in plans if p.price_minor is not None)
    return creates, updates, prices


def import_products(ctx: Ctx, data: bytes, *, dry_run: bool) -> ImportReport:
    store = get_store(ctx.session, ctx.store_id) if ctx.store_id else None
    if store is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    text = decode_csv_bytes(data)
    parsed = parse_product_csv(
        text, default_locale=store.default_locale, currency_exponent=store.currency_exponent
    )
    errors = list(parsed.errors)
    plans: list[Plan] = []
    tax_ids: dict[str, UUID] = {}
    categories: dict[CategoryKey, UUID] = {}
    if parsed.rows:
        plans, tax_ids, categories = _validate(ctx, store, parsed.rows, errors)
    creates, updates, price_changes = _count(plans)
    errors.sort(key=lambda e: e.line)
    report = ImportReport(
        valid=not errors,
        rows=parsed.row_count,
        creates=creates,
        updates=updates,
        price_changes=price_changes,
        errors=errors[:MAX_ERRORS],
    )
    if errors or dry_run:
        return report
    digest = hashlib.sha256(data).hexdigest()
    _write(ctx, plans, digest, report, store, tax_ids, categories)
    return report


_CONSTRAINT_CONFLICTS = {
    SKU_INDEX: ("A product with one of these SKUs was created meanwhile", "sku_taken"),
    PLU_INDEX: ("One of these PLUs was assigned meanwhile", "plu_taken"),
    "barcodes_pkey": ("One of these barcodes was registered meanwhile", "barcode_taken"),
}


def _write(
    ctx: Ctx,
    plans: list[Plan],
    digest: str,
    report: ImportReport,
    store: Store,
    tax_ids: dict[str, UUID],
    categories: dict[CategoryKey, UUID],
) -> None:
    """Apply the plan atomically: any failure rolls the whole import back."""
    try:
        with ctx.session.begin_nested():
            apply_plans(
                ctx,
                plans,
                store=store,
                tax_codes={tid: code for code, tid in tax_ids.items()},
                categories=categories,
            )
            audit.record(
                ctx,
                action="catalogue.imported",
                entity_type="catalogue",
                entity_id=digest,
                after={
                    "sha256": digest,
                    "rows": report.rows,
                    "creates": report.creates,
                    "updates": report.updates,
                    "price_changes": report.price_changes,
                },
            )
    except IntegrityError as exc:
        message, code = _CONSTRAINT_CONFLICTS.get(
            constraint_name(exc),
            (
                "The catalogue changed while importing; nothing was imported, try again",
                "import_conflict",
            ),
        )
        raise Conflict(f"{message}; nothing was imported", code=code) from exc
