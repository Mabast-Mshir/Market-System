"""Suppliers, the products they supply, stock levels, and reading a code at goods-in or a count.

A supplier's contact name, phone, e-mail, address and notes stay out of audit values: audits
name the fields that changed, never what they hold.

Every change of a product's suppliers or levels first takes the supply lock, shared, and then
the product's own (advisory locks, so that selling and receiving are not held up), then the lock
of the case barcode it records, then, to make a supplier preferred, that supplier's row FOR
SHARE. The CSV import (supply_csv.py) takes the supply lock exclusively instead: no edit runs
beside it, so it needs no lock per product or per code. Posting a delivery records its typed
costs under the locks of a single edit, product after product in id order.

The rules on supplier rows are functions of their own, used by the single edits here and by the
import: `check_pack_size`, `check_pack_cost`, `clean_supplier_sku`, `normalised_case`,
`changes_known_cost`, `final_preferred`, `case_barcode_problems` and `check_levels`.

A supplier is preferred for a product only while it is active (`is_preferred`); the stored
choice is kept and returns when the supplier is reactivated.
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool, StrictInt
from sqlalchemy import ColumnElement, Row, and_, exists, func, or_, select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.catalogue.barcodes import InvalidBarcode, display_barcode, normalise_barcode
from supermarket.catalogue.models import Barcode, Product
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.scale import normalise_plu, parse_layouts, read_scale_barcode
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import (
    Conflict,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)
from supermarket.customers.service import clean_email, clean_phone
from supermarket.pricing.codes import CHUNK, code_in_use, shop_codes_in_use
from supermarket.stock.batches import tracks_expiry
from supermarket.stock.costing import MAX_PACK_COST_MINOR, MAX_PACK_SIZE, unit_cost_micro
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct

NAME_MAX = 120
CONTACT_NAME_MAX = 120
ADDRESS_MAX = 500
NOTES_MAX = 1000
SKU_MAX = 60
LEAD_TIME_MAX = 365
LEVEL_MAX = 10**12
CODE_MAX_SCANNED = 64
PAGE_SIZE = 50
CODE_KEY = "suppliers_code_key"
_CODE = re.compile(r"[0-9A-Za-z-]{1,20}")
AUDITED = ("code", "name", "lead_time_days", "active")
PRIVATE = ("contact_name", "phone", "email", "address", "notes")


class SupplierIn(BaseModel):
    """A whole supplier: PUT replaces every field."""

    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    contact_name: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    notes: str | None = None
    lead_time_days: StrictInt = 1
    active: StrictBool = True


class SupplierProductIn(BaseModel):
    """PUT replaces the supplier's SKU and case barcode. A cost left out is kept (who cannot
    see costs cannot send one), and `is_preferred` left out keeps the current choice.

    `expected_updated_at` is that of the row the edit was made from; null: there was none."""

    model_config = ConfigDict(extra="forbid")

    supplier_sku: str | None = None
    pack_size: StrictInt
    pack_cost_minor: StrictInt | None = None
    case_barcode: str | None = None
    is_preferred: StrictBool | None = None
    expected_updated_at: AwareDatetime | None


class LevelsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_level: StrictInt
    reorder_level: StrictInt


class SupplyIn(BaseModel):
    """Only the fields sent are changed; `null` removes the levels, or lets the category
    decide about expiry."""

    model_config = ConfigDict(extra="forbid")

    levels: LevelsBody | None = None
    track_expiry: StrictBool | None = None


@dataclass(frozen=True)
class CaseUse:
    """One supplier row as it is about to be saved. `code` is the normalised case barcode
    (None: the row will have none), `current` the one it has now."""

    supplier_id: UUID
    product_id: UUID
    code: str | None
    pack_size: int
    current: str | None


@dataclass(frozen=True)
class Offer:
    """A supplier_products row with its supplier and product."""

    row: SupplierProduct
    supplier: Supplier
    product: Product


class OfferChanged(Conflict):
    """The edit was made from another state of the supplier row than the present one. The route
    adds the row as it is now to the details, as the caller may see it."""

    def __init__(self, current: Offer | None) -> None:
        super().__init__("The supplier's product was changed by someone else", code="offer_changed")
        self.current = current


class StockScan(BaseModel):
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    track_expiry: bool
    quantity: int | None  # base units; null when the code does not say how much
    source: Literal["barcode", "case", "scale", "plu", "sku"]


# ---- suppliers ----------------------------------------------------------------------------


def _clean(value: str | None, limit: int) -> str | None:
    cleaned = (value or "").strip() or None
    if cleaned is None:
        return None
    if len(cleaned) > limit:
        raise ValidationFailed(
            f"At most {limit} characters", code="supplier_field_too_long", details={"max": limit}
        )
    refuse_card_text(cleaned)
    return cleaned


def is_supplier_code(text: str) -> bool:
    return _CODE.fullmatch(text) is not None


def _values(data: SupplierIn) -> dict:
    code = data.code.strip()
    if not is_supplier_code(code):
        raise ValidationFailed(
            "A supplier code is 1 to 20 letters, digits or dashes", code="supplier_code_invalid"
        )
    name = data.name.strip()
    if not name or len(name) > NAME_MAX:
        raise ValidationFailed(f"A name is 1 to {NAME_MAX} characters", code="name_invalid")
    refuse_card_text(name)
    if not 0 <= data.lead_time_days <= LEAD_TIME_MAX:
        raise ValidationFailed(
            f"A lead time is 0 to {LEAD_TIME_MAX} days", code="lead_time_invalid"
        )
    return {
        "code": code.upper(),
        "name": name,
        "contact_name": _clean(data.contact_name, CONTACT_NAME_MAX),
        "phone": clean_phone(data.phone)[0],
        "email": clean_email(data.email),
        "address": _clean(data.address, ADDRESS_MAX),
        "notes": _clean(data.notes, NOTES_MAX),
        "lead_time_days": data.lead_time_days,
        "active": data.active,
    }


def _flush_supplier(ctx: Ctx, supplier: Supplier, values: dict) -> None:
    try:
        with ctx.session.begin_nested():  # keeps the session usable on a taken code
            for field, value in values.items():
                setattr(supplier, field, value)
            ctx.session.add(supplier)
    except IntegrityError as exc:
        if catalogue.constraint_name(exc) != CODE_KEY:
            raise
        raise Conflict("The supplier code is already in use", code="supplier_code_taken") from exc


def create_supplier(ctx: Ctx, data: SupplierIn) -> Supplier:
    values = _values(data)
    now = ctx.clock.now()
    supplier = Supplier(created_at=now, updated_at=now)
    _flush_supplier(ctx, supplier, values)
    audit.record(
        ctx,
        action="supplier.created",
        entity_type="supplier",
        entity_id=supplier.id,
        after={f: values[f] for f in AUDITED}
        | {"fields": [f for f in PRIVATE if values[f] is not None]},
    )
    return supplier


def get_supplier(session: Session, supplier_id: UUID) -> Supplier:
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise NotFound("Supplier not found")
    return supplier


def update_supplier(ctx: Ctx, supplier_id: UUID, data: SupplierIn) -> Supplier:
    supplier = ctx.session.scalar(
        select(Supplier)
        .where(Supplier.id == supplier_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if supplier is None:
        raise NotFound("Supplier not found")
    values = _values(data)
    before = {f: getattr(supplier, f) for f in AUDITED}
    changed = [f for f in PRIVATE if getattr(supplier, f) != values[f]]
    supplier.updated_at = ctx.clock.now()
    _flush_supplier(ctx, supplier, values)
    audit.record(
        ctx,
        action="supplier.updated",
        entity_type="supplier",
        entity_id=supplier.id,
        before=before,
        after={f: values[f] for f in AUDITED} | {"fields": changed},
    )
    return supplier


def list_suppliers(
    session: Session, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[Supplier], str | None]:
    """By code, which is also the cursor."""
    stmt = select(Supplier)
    if cursor is not None:
        if not is_supplier_code(cursor):
            raise ValidationFailed("Invalid cursor", code="invalid_cursor")
        stmt = stmt.where(Supplier.code > cursor)
    rows = list(session.scalars(stmt.order_by(Supplier.code).limit(limit + 1)))
    items = rows[:limit]
    return items, items[-1].code if len(rows) > limit else None


# ---- what a supplier sells ----------------------------------------------------------------


def _offers_query():
    return (
        select(SupplierProduct, Supplier, Product)
        .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
        .join(Product, Product.id == SupplierProduct.product_id)
    )


def offers_of_product(session: Session, product_id: UUID) -> list[Offer]:
    rows = session.execute(
        _offers_query().where(SupplierProduct.product_id == product_id).order_by(Supplier.code)
    )
    return [Offer(*row) for row in rows]


def offers_of_supplier(
    session: Session, supplier_id: UUID, *, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[Offer], str | None]:
    get_supplier(session, supplier_id)
    stmt = _offers_query().where(SupplierProduct.supplier_id == supplier_id)
    if cursor:
        sku, last_id = catalogue._decode_cursor(cursor)
        stmt = stmt.where(tuple_(func.lower(Product.sku), Product.id) > tuple_(sku, last_id))
    rows = session.execute(stmt.order_by(func.lower(Product.sku), Product.id).limit(limit + 1))
    offers = [Offer(*row) for row in rows]
    items = offers[:limit]
    more = len(offers) > limit
    return items, catalogue._encode_cursor(items[-1].product) if more else None


def search_offers(session: Session, supplier_id: UUID, search: str, *, limit: int) -> list[Offer]:
    """The active products of a supplier that a text or a scanned code finds: part of the name,
    SKU, brand or supplier's code, by SKU. The whole barcode of a product or its case finds that
    product alone."""
    get_supplier(session, supplier_id)
    term = search.strip()
    if "\x00" in term:
        raise ValidationFailed("Search text contains an invalid character", code="invalid_search")
    stmt = _offers_query().where(
        SupplierProduct.supplier_id == supplier_id, Product.status == "active"
    )

    def first(*conditions: ColumnElement[bool]) -> list[Offer]:
        rows = session.execute(
            stmt.where(*conditions).order_by(func.lower(Product.sku), Product.id).limit(limit)
        )
        return [Offer(*row) for row in rows]

    if not term:
        return first()
    try:
        code = normalise_barcode(term)
    except InvalidBarcode:
        pass
    else:
        own = exists().where(Barcode.product_id == Product.id, Barcode.code == code)
        exact = first(or_(own, SupplierProduct.case_barcode == code))
        if exact:
            return exact
    pattern = f"%{catalogue._escape_like(term.lower())}%"
    return first(
        or_(
            Product.search_text.ilike(pattern, escape="\\"),
            SupplierProduct.supplier_sku.ilike(pattern, escape="\\"),
        )
    )


def lock_all_supply(session: Session) -> None:
    """For a writer of many products: waits for the edits under way and holds off new ones."""
    session.execute(text("select pg_advisory_xact_lock(hashtextextended('supply', 0))"))


def lock_supply_shared(session: Session) -> None:
    """For a writer of single products: waits for, and holds off, the writers of many."""
    session.execute(text("select pg_advisory_xact_lock_shared(hashtextextended('supply', 0))"))


def _lock_supply(session: Session, product_id: UUID) -> None:
    lock_supply_shared(session)
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"supply:{product_id}"},
    )


def offer_snapshot(row: SupplierProduct | Row[Any]) -> dict[str, Any]:
    """The audit payload of a supplier row; shared with the import."""
    return {
        "supplier_id": row.supplier_id,
        "supplier_sku": row.supplier_sku,
        "pack_size": row.pack_size,
        "pack_cost_minor": row.pack_cost_minor,
        "case_barcode": row.case_barcode,
        "is_preferred": row.is_preferred,
    }


def _audit_offer(
    ctx: Ctx, action: str, product_id: UUID, before: dict | None, after: dict | None
) -> None:
    audit.record(
        ctx,
        action=action,
        entity_type="product",
        entity_id=product_id,
        before=before,
        after=after,
    )


def _need_costs(ctx: Ctx, message: str) -> None:
    if Permission.COSTS_VIEW not in ctx.permissions:
        raise PermissionDenied(message, details={"missing": [str(Permission.COSTS_VIEW)]})


def check_pack_size(pack_size: int) -> None:
    if not 1 <= pack_size <= MAX_PACK_SIZE:
        raise ValidationFailed("Invalid pack size", code="pack_size_invalid")


def check_pack_cost(cost: int) -> None:
    if not 0 <= cost <= MAX_PACK_COST_MINOR:
        raise ValidationFailed("Invalid pack cost", code="pack_cost_invalid")


def clean_supplier_sku(value: str | None) -> str | None:
    return _clean(value, SKU_MAX)


def changes_known_cost(row: SupplierProduct | Row[Any] | None, pack_size: int) -> bool:
    """Whether a new pack size changes a unit cost: that needs costs.view (R17)."""
    return row is not None and row.pack_cost_minor is not None and row.pack_size != pack_size


class PreferredRefused(Exception):
    def __init__(self, reason: Literal["supplier_inactive", "two_preferred"], supplier_id: UUID):
        super().__init__(reason)
        self.reason = reason
        self.supplier_id = supplier_id


def final_preferred(
    stored: Mapping[UUID, bool],
    wanted: Sequence[tuple[UUID, bool | None]],
    is_active: Callable[[UUID], bool],
) -> UUID | None:
    """The supplier a product prefers once `wanted` is saved: each supplier row written, in
    order, with its choice (None: says nothing). `stored` holds the choices saved now.

    One supplier at most, and only an active one, can be chosen; choosing it takes the place of
    the present one. The first supplier of a product becomes preferred, unless it says
    otherwise or is inactive. `is_active` is asked only about a supplier that would become
    preferred, so it may lock the supplier."""
    chosen = [supplier_id for supplier_id, choice in wanted if choice]
    if len(chosen) > 1:
        raise PreferredRefused("two_preferred", chosen[1])
    if chosen:
        if not is_active(chosen[0]):
            raise PreferredRefused("supplier_inactive", chosen[0])
        return chosen[0]
    if not stored and wanted and wanted[0][1] is None:
        first = wanted[0][0]
        return first if is_active(first) else None
    given_up = {supplier_id for supplier_id, choice in wanted if choice is False}
    return next((s for s, on in stored.items() if on and s not in given_up), None)


def normalised_case(raw: str) -> str:
    try:
        return normalise_barcode(raw)
    except InvalidBarcode as exc:
        raise ValidationFailed(
            "Invalid barcode", code="invalid_barcode", details={"reason": exc.reason}
        ) from exc


def _lock_case_code(session: Session, code: str) -> None:
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"case:{code}"}
    )


def case_barcode_problems(session: Session, uses: Sequence[CaseUse]) -> list[dict | None]:
    """For each row about to be saved, why its case barcode is refused (the details of a
    `code_in_use`), or None. A code belongs to one product in one pack size, however many
    suppliers record it; nothing else may hold it (R15: not the product's own barcode either).

    To save the rows, the caller must hold the lock of every code (`_lock_case_code`), or the
    whole supply lock, until the end of the transaction."""
    codes = sorted({u.code for u in uses if u.code is not None})
    if not codes:
        return [None] * len(uses)
    replaced = {(u.supplier_id, u.product_id) for u in uses}
    holders: dict[str, set[tuple[UUID, int]]] = {}
    stored: set[str] = set()
    for i in range(0, len(codes), CHUNK):
        for row in session.execute(
            select(
                SupplierProduct.supplier_id,
                SupplierProduct.product_id,
                SupplierProduct.case_barcode,
                SupplierProduct.pack_size,
            ).where(SupplierProduct.case_barcode.in_(codes[i : i + CHUNK]))
        ):
            stored.add(row.case_barcode)
            if (row.supplier_id, row.product_id) not in replaced:
                holders.setdefault(row.case_barcode, set()).add((row.product_id, row.pack_size))
    taken = shop_codes_in_use(
        session,
        [u.code for u in uses if u.code and u.code != u.current and u.code not in stored],
        products=True,
    )

    problems: list[dict | None] = []
    for use in uses:
        problem = None
        if use.code is not None:
            others = holders.setdefault(use.code, set())
            if use.code in taken:
                problem = {"kind": taken[use.code]}
            elif any(product_id != use.product_id for product_id, _ in others):
                problem = {"kind": "case", "reason": "product"}
            elif any(size != use.pack_size for _, size in others):
                problem = {"kind": "case", "reason": "pack_size"}
            else:
                others.add((use.product_id, use.pack_size))  # later rows must agree
        problems.append(problem)
    return problems


def put_supplier_product(
    ctx: Ctx, supplier_id: UUID, product_id: UUID, data: SupplierProductIn
) -> Offer:
    sent_cost = "pack_cost_minor" in data.model_fields_set
    if sent_cost:
        _need_costs(ctx, "Setting a cost needs costs.view")
    check_pack_size(data.pack_size)
    cost = data.pack_cost_minor
    if cost is not None:
        check_pack_cost(cost)
    supplier_sku = clean_supplier_sku(data.supplier_sku)
    session = ctx.session
    supplier = get_supplier(session, supplier_id)
    product = catalogue.get_product(session, product_id)
    _lock_supply(session, product_id)
    rows = {
        r.supplier_id: r
        for r in session.scalars(
            select(SupplierProduct)
            .where(SupplierProduct.product_id == product_id)
            .execution_options(populate_existing=True)
        )
    }
    row = rows.get(supplier_id)
    if (row.updated_at if row else None) != data.expected_updated_at:
        raise OfferChanged(Offer(row, supplier, product) if row else None)
    if changes_known_cost(row, data.pack_size):
        _need_costs(ctx, "Changing the pack size of a known cost needs costs.view")
    before = offer_snapshot(row) if row else None
    current_case = row.case_barcode if row else None
    case_barcode = normalised_case(data.case_barcode) if (data.case_barcode or "").strip() else None
    if case_barcode is not None:
        _lock_case_code(session, case_barcode)
    use = CaseUse(supplier_id, product_id, case_barcode, data.pack_size, current_case)
    (problem,) = case_barcode_problems(session, [use])
    if problem is not None:
        raise Conflict("The code is already in use", code="code_in_use", details=problem)

    def is_active(asked: UUID) -> bool:
        return bool(
            session.scalar(
                select(Supplier.active).where(Supplier.id == asked).with_for_update(read=True)
            )
        )

    stored = {r.supplier_id: r.is_preferred for r in rows.values()}
    try:
        chosen = final_preferred(stored, [(supplier_id, data.is_preferred)], is_active)
    except PreferredRefused as exc:  # one row is saved, so it can only be inactive
        raise Conflict(
            "An inactive supplier cannot be preferred", code="supplier_inactive"
        ) from exc
    preferred = chosen == supplier_id
    now = ctx.clock.now()
    if preferred:
        for other in rows.values():
            if other.supplier_id != supplier_id and other.is_preferred:
                lost = offer_snapshot(other)
                other.is_preferred = False
                other.updated_at = now
                session.flush()  # before the new one: only one may be preferred at a time
                _audit_offer(
                    ctx, "supplier_product.updated", product_id, lost, offer_snapshot(other)
                )
    if row is None:
        row = SupplierProduct(supplier_id=supplier_id, product_id=product_id)
        session.add(row)
    row.supplier_sku = supplier_sku
    row.pack_size = data.pack_size
    if sent_cost:
        row.pack_cost_minor = cost
    row.case_barcode = case_barcode
    row.is_preferred = preferred
    row.updated_at = now
    session.flush()
    action = "supplier_product.updated" if before else "supplier_product.added"
    _audit_offer(ctx, action, product_id, before, offer_snapshot(row))
    return Offer(row, supplier, product)


def record_delivery_costs(
    ctx: Ctx,
    supplier_id: UUID,
    costs: Mapping[UUID, Sequence[tuple[int, int]]],
    *,
    replacing: tuple[int, int | None] | None = None,
) -> None:
    """The (pack size, pack cost) pairs typed on a delivery, per product and in line order: the
    last one for the pack size the supplier sells becomes what the product costs now. Any other
    is left alone, as is a product the supplier does not list: a cost belongs to a pack size.
    `replacing` is for a correction: the (pack size, pack cost) that was wrong. If the supplier's
    is another one now, it is newer and stays."""
    session = ctx.session
    for product_id, typed in sorted(costs.items()):
        _lock_supply(session, product_id)
        row = session.get(SupplierProduct, (supplier_id, product_id), populate_existing=True)
        if row is None:
            continue
        if replacing is not None and replacing != (row.pack_size, row.pack_cost_minor):
            continue
        cost = next((c for size, c in reversed(typed) if size == row.pack_size), None)
        if cost is None or cost == row.pack_cost_minor:
            continue
        before = offer_snapshot(row)
        row.pack_cost_minor = cost
        row.updated_at = ctx.clock.now()
        session.flush()
        _audit_offer(ctx, "supplier_product.updated", product_id, before, offer_snapshot(row))


def remove_supplier_product(ctx: Ctx, supplier_id: UUID, product_id: UUID) -> UUID | None:
    """Returns the product's preferred supplier afterwards: removing the preferred one
    leaves none until someone chooses."""
    session = ctx.session
    _lock_supply(session, product_id)
    row = session.get(SupplierProduct, (supplier_id, product_id), populate_existing=True)
    if row is None:
        raise NotFound("The supplier does not supply this product")
    if row.pack_cost_minor is not None:
        _need_costs(ctx, "Removing a known cost needs costs.view")
    before = offer_snapshot(row)
    session.delete(row)
    session.flush()
    _audit_offer(ctx, "supplier_product.removed", product_id, before, None)
    return preferred_supplier_id(offers_of_product(session, product_id))


def is_preferred(row: SupplierProduct, supplier: Supplier) -> bool:
    """Whether the supplier is the product's preferred one now: chosen, and active."""
    return row.is_preferred and supplier.active


# The same in SQL, for a query that joins the two.
PREFERRED = and_(SupplierProduct.is_preferred, Supplier.active)


def preferred_supplier_id(offers: Sequence[Offer]) -> UUID | None:
    return next((o.supplier.id for o in offers if is_preferred(o.row, o.supplier)), None)


def offer_cost_micro(row: SupplierProduct) -> int | None:
    if row.pack_cost_minor is None:
        return None
    return unit_cost_micro(row.pack_cost_minor, row.pack_size)


def last_cost(session: Session, product_id: UUID, supplier_id: UUID | None) -> int | None:
    """What a base unit last cost, micro-minor: from that supplier, else from the preferred
    one. None if neither has a cost."""
    offers = offers_of_product(session, product_id)
    named = [o.row for o in offers if o.supplier.id == supplier_id]
    for row in named + [o.row for o in offers if is_preferred(o.row, o.supplier)]:
        cost = offer_cost_micro(row)
        if cost is not None:
            return cost
    return None


# What a base unit costs now from each product's preferred supplier, where that is known: as
# `offer_cost_micro` says (unit_cost_micro: halves are rounded up).
PREFERRED_COSTS = """
    SELECT sp.product_id, CAST(div(
        2 * CAST(sp.pack_cost_minor AS numeric) * 1000000 + sp.pack_size, 2 * sp.pack_size
    ) AS bigint) AS unit_cost_micro
    FROM supplier_products sp
    JOIN suppliers s ON s.id = sp.supplier_id
    WHERE sp.is_preferred AND s.active AND sp.pack_cost_minor IS NOT NULL
"""


def preferred_costs(session: Session, product_ids: Collection[UUID]) -> dict[UUID, int]:
    """`last_cost` of many products at once, without those whose cost is unknown."""
    rows = session.execute(
        text(f"{PREFERRED_COSTS} AND sp.product_id = ANY(:ids)"), {"ids": list(product_ids)}
    )
    return {row.product_id: row.unit_cost_micro for row in rows}


# ---- a product's supply -------------------------------------------------------------------


def stock_levels(session: Session, store_id: UUID, product_id: UUID) -> ProductStockLevel | None:
    return session.get(ProductStockLevel, (store_id, product_id), populate_existing=True)


def level_values(row: ProductStockLevel | Row[Any] | None) -> dict[str, Any]:
    return {
        "min_level": row.min_level if row else None,
        "reorder_level": row.reorder_level if row else None,
    }


def check_levels(min_level: int, reorder_level: int) -> None:
    if not 0 <= min_level <= reorder_level <= LEVEL_MAX:
        raise ValidationFailed(
            "The reorder level cannot be below the minimum", code="levels_invalid"
        )


def _set_levels(ctx: Ctx, product_id: UUID, levels: LevelsBody | None) -> None:
    assert ctx.store_id is not None
    if levels is not None:
        check_levels(levels.min_level, levels.reorder_level)
    session = ctx.session
    row = stock_levels(session, ctx.store_id, product_id)
    before = level_values(row)
    if levels is None:
        if row is None:
            return
        session.delete(row)
        row = None
    else:
        if row is None:
            row = ProductStockLevel(store_id=ctx.store_id, product_id=product_id)
            session.add(row)
        row.min_level = levels.min_level
        row.reorder_level = levels.reorder_level
    session.flush()
    audit.record(
        ctx,
        action="product.levels_updated",
        entity_type="product",
        entity_id=product_id,
        before=before,
        after=level_values(row),
    )


def set_supply(ctx: Ctx, product_id: UUID, data: SupplyIn) -> None:
    """The levels need suppliers.manage, expiry tracking needs catalogue.edit."""
    sent = data.model_fields_set
    needed = [
        permission
        for field, permission in (
            ("levels", Permission.SUPPLIERS_MANAGE),
            ("track_expiry", Permission.CATALOGUE_EDIT),
        )
        if field in sent and permission not in ctx.permissions
    ]
    if needed:
        raise PermissionDenied("Permission denied", details={"missing": [str(p) for p in needed]})
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    catalogue.get_product(ctx.session, product_id)
    _lock_supply(ctx.session, product_id)
    if "levels" in sent:
        _set_levels(ctx, product_id, data.levels)
    if "track_expiry" in sent:
        patch = catalogue.ProductPatch(track_expiry=data.track_expiry)
        catalogue.update_product(ctx, product_id, patch)


# ---- scanning stock in --------------------------------------------------------------------


def scan_stock_code(ctx: Ctx, code: str) -> StockScan:
    """What a code read at goods-in or a count stands for: a product barcode, a case barcode,
    a scale label, a PLU or an exact SKU. Cards and stickers are unknown here."""
    assert ctx.store_id is not None
    session = ctx.session
    code = code.strip()
    unknown = NotFound("No product has this code", code="unknown_barcode")
    if not code or len(code) > CODE_MAX_SCANNED:
        raise unknown

    def found(product: Product, source: str, quantity: int | None = 1) -> StockScan:
        return StockScan(
            product_id=product.id,
            sku=product.sku,
            name=product.name,
            unit_type=product.unit_type,
            track_expiry=tracks_expiry(session, [product.id])[product.id],
            quantity=quantity,
            source=source,
        )

    def one(product: Product) -> int | None:
        return None if product.unit_type == "weight" else 1  # a weight has to be weighed

    def by_plu(plu: str) -> Product | None:
        return session.scalar(select(Product).where(Product.plu == plu))

    try:
        normalised: str | None = normalise_barcode(code)
    except InvalidBarcode:
        normalised = None
    if normalised is not None:
        product = session.scalar(
            select(Product)
            .join(Barcode, Barcode.product_id == Product.id)
            .where(Barcode.code == normalised)
        )
        if product is not None:
            return found(product, "barcode", one(product))
        case = session.execute(
            select(Product, SupplierProduct.pack_size)
            .join(SupplierProduct, SupplierProduct.product_id == Product.id)
            .where(SupplierProduct.case_barcode == normalised)
        ).first()
        if case is not None:
            return found(case[0], "case", case[1])
    if code_in_use(session, code) is not None:  # a sticker, member card or gift card
        raise unknown
    layouts = parse_layouts(get_checkout_settings(session, ctx.store_id).scale_layouts)
    try:
        read = read_scale_barcode(code, layouts)
    except InvalidBarcode:
        raise unknown from None
    if read is not None:
        product = by_plu(read.item_code)
        if product is None:
            raise unknown
        if read.value_kind != "weight_g":
            return found(product, "scale", None)  # a price label does not say how much
        if product.unit_type != "weight":
            raise Conflict(
                "A weight label on a counted product",
                code="label_mismatch",
                details={"product_id": str(product.id)},
            )
        return found(product, "scale", read.value or None)
    try:
        product = by_plu(normalise_plu(code))
    except ValueError:
        product = None
    if product is not None:
        return found(product, "plu", one(product))
    product = session.scalar(select(Product).where(func.lower(Product.sku) == code.lower()))
    if product is not None:
        return found(product, "sku", one(product))
    raise unknown


def shown_case_barcode(row: SupplierProduct) -> str | None:
    return display_barcode(row.case_barcode) if row.case_barcode else None
