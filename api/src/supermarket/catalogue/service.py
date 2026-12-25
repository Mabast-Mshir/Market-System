import base64
import binascii
import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import func, select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.catalogue.barcodes import InvalidBarcode, display_barcode, normalise_barcode
from supermarket.catalogue.models import Barcode, Category, Product
from supermarket.checkout.scale import normalise_plu
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.ids import uuid7
from supermarket.pricing.codes import code_in_use
from supermarket.pricing.models import TaxClass
from supermarket.purchasing.order_models import PurchaseOrderLine
from supermarket.purchasing.receipt_models import GoodsReceiptLine
from supermarket.stock.count_models import StockCountClaim
from supermarket.stock.models import StockMovement
from supermarket.stores.models import Store
from supermarket.suppliers.models import ProductStockLevel, SupplierProduct

SKU_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,40}")
LOCALE_PATTERN = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")
_CURSOR_SKU = re.compile(r"[a-z0-9._-]{1,40}")
MAX_CATEGORY_DEPTH = 6
CATEGORY_PATH_SEPARATOR = ">"
MAX_PAGE = 200
SKU_INDEX = "products_sku_lower_key"
PLU_INDEX = "products_plu_key"
NIL_UUID = UUID(int=0)

UnitType = Literal["each", "weight"]
Status = Literal["active", "discontinued"]


class ProductInput(BaseModel):
    sku: str
    name: dict[str, str]
    brand: str | None = None
    plu: str | None = None
    category_id: UUID | None = None
    unit_type: UnitType
    tax_class_code: str
    status: Status = "active"
    track_expiry: bool | None = None  # None: as the category says


class ProductPatch(BaseModel):
    """Every field optional; the SKU cannot be changed. Only fields that were sent apply."""

    model_config = ConfigDict(extra="forbid")

    name: dict[str, str] | None = None
    brand: str | None = None
    plu: str | None = None
    category_id: UUID | None = None
    unit_type: UnitType | None = None
    tax_class_code: str | None = None
    status: Status | None = None
    track_expiry: bool | None = None

    @model_validator(mode="after")
    def _no_null_for_required(self) -> ProductPatch:
        for field in ("name", "unit_type", "tax_class_code", "status"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


@dataclass
class Page[T]:
    items: list[T]
    next_cursor: str | None


# ---- helpers ----------------------------------------------------------------------------


def _default_locale(ctx: Ctx) -> str:
    locale = None
    if ctx.store_id is not None:
        locale = ctx.session.scalar(select(Store.default_locale).where(Store.id == ctx.store_id))
    if locale is None:
        raise ValidationFailed("No store is selected for this action", code="no_store")
    return locale


def _clean_text(value: str) -> str:
    if "\x00" in value:
        raise ValidationFailed("Text contains an invalid character", code="invalid_text")
    return value.strip()


def _clean_names(names: dict[str, str], locale: str) -> dict[str, str]:
    for key in names:
        if len(key) > 35 or not LOCALE_PATTERN.fullmatch(key):
            raise ValidationFailed(f"Invalid locale code {key[:35]!r}", code="invalid_locale")
    cleaned = {k: _clean_text(v) for k, v in names.items()}
    if not cleaned.get(locale):
        raise ValidationFailed(
            f"A name in the default locale ({locale}) is required",
            code="missing_default_locale_name",
        )
    return {k: v for k, v in cleaned.items() if v}


def constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def build_search_text(sku: str, names: dict[str, str], brand: str | None) -> str:
    parts = [sku, *(names[k] for k in sorted(names)), brand or ""]
    return " ".join(p for p in parts if p).lower()


def _tax_class(session: Session, code: str) -> TaxClass:
    tax_class = (
        None if "\x00" in code else session.scalar(select(TaxClass).where(TaxClass.code == code))
    )
    if tax_class is None:
        raise ValidationFailed(f"Unknown tax class {code}", code="unknown_tax_class")
    return tax_class


def _clean_plu(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return normalise_plu(value.strip())
    except ValueError as exc:
        raise ValidationFailed("PLU must be 1 to 6 digits", code="plu_invalid") from exc


def _check_category(session: Session, category_id: UUID | None) -> None:
    if category_id is not None and session.get(Category, category_id) is None:
        raise ValidationFailed("Unknown category", code="unknown_category")


def product_snapshot(
    *,
    sku: str,
    name: dict[str, str],
    brand: str | None,
    plu: str | None,
    category_id: UUID | None,
    unit_type: str,
    tax_class_code: str,
    status: str,
    track_expiry: bool | None,
) -> dict[str, Any]:
    """The audit payload of a product; shared with the bulk import path."""
    return {
        "sku": sku,
        "name": name,
        "brand": brand,
        "plu": plu,
        "category_id": category_id,
        "unit_type": unit_type,
        "tax_class_code": tax_class_code,
        "status": status,
        "track_expiry": track_expiry,
    }


def _snapshot(p: Product) -> dict[str, Any]:
    return product_snapshot(
        sku=p.sku,
        name=p.name,
        brand=p.brand,
        plu=p.plu,
        category_id=p.category_id,
        unit_type=p.unit_type,
        tax_class_code=p.tax_class.code,
        status=p.status,
        track_expiry=p.track_expiry,
    )


def barcode_audit_after(code: str, sku: str) -> dict[str, str]:
    return {"code": code, "sku": sku}


def get_product(session: Session, product_id: UUID) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise NotFound("Product not found")
    return product


# ---- products ---------------------------------------------------------------------------


def create_product(ctx: Ctx, data: ProductInput) -> Product:
    locale = _default_locale(ctx)
    sku = data.sku.strip()
    if not SKU_PATTERN.fullmatch(sku):
        raise ValidationFailed(
            "SKU must be 1 to 40 letters, digits, dots, dashes or underscores", code="invalid_sku"
        )
    names = _clean_names(data.name, locale)
    brand = _clean_text(data.brand) or None if data.brand is not None else None
    plu = _clean_plu(data.plu)
    tax_class = _tax_class(ctx.session, data.tax_class_code)
    _check_category(ctx.session, data.category_id)
    now = ctx.clock.now()
    product = Product(
        id=uuid7(),
        sku=sku,
        name=names,
        brand=brand,
        plu=plu,
        category_id=data.category_id,
        unit_type=data.unit_type,
        tax_class_id=tax_class.id,
        status=data.status,
        track_expiry=data.track_expiry,
        search_text=build_search_text(sku, names, brand),
        created_at=now,
        updated_at=now,
    )
    try:
        with ctx.session.begin_nested():
            ctx.session.add(product)
    except IntegrityError as exc:
        if constraint_name(exc) == SKU_INDEX:
            raise Conflict(f"SKU {sku} is already in use", code="sku_taken") from exc
        if constraint_name(exc) == PLU_INDEX:
            raise Conflict(f"PLU {plu} is already in use", code="plu_taken") from exc
        raise
    ctx.session.refresh(product)
    audit.record(
        ctx,
        action="product.created",
        entity_type="product",
        entity_id=product.id,
        after=_snapshot(product),
    )
    return product


def lock_product_keys(session: Session, product_ids: Collection[UUID]) -> None:
    """What the foreign keys of lines of these products lock one by one, in the lines' order: here
    in id order, as the import locks the products it changes, so that neither waits in a ring.
    Call it just before writing lines of several products."""
    session.execute(
        select(Product.id)
        .where(Product.id.in_(set(product_ids)))
        .order_by(Product.id)
        .with_for_update(read=True, key_share=True)
    )


def _ensure_no_movements(session: Session, product_id: UUID) -> None:
    """Quantities already recorded are in the old unit, so the unit type is fixed once stock
    has moved (same rule as the import). Called with the product row locked FOR UPDATE;
    record_movement holds FOR SHARE on it, so a movement cannot slip in between."""
    moved = session.scalar(
        select(StockMovement.id).where(StockMovement.product_id == product_id).limit(1)
    )
    if moved is not None:
        raise ValidationFailed(
            "The unit type cannot change once the product has stock movements",
            code="unit_type_locked",
        )


UNIT_TYPE_IN_USE = (
    "Remove the product's suppliers and stock levels before changing its unit type. "
    "If it is being counted, post or cancel the count first. "
    "If it is on a purchase order or a delivery, make a new product instead"
)


def supplied_products(session: Session, product_ids: Collection[UUID]) -> set[UUID]:
    """Those with supplier rows, stock levels, purchase order lines, delivery lines or entries in
    an unposted stock count: their pack sizes, levels and quantities are in the product's unit,
    so the unit type is fixed while they exist (order lines for ever)."""
    found: set[UUID] = set()
    for column in (
        SupplierProduct.product_id,
        ProductStockLevel.product_id,
        PurchaseOrderLine.product_id,
        GoodsReceiptLine.product_id,
        StockCountClaim.product_id,
    ):
        found.update(session.scalars(select(column).where(column.in_(product_ids)).distinct()))
    return found


def update_product(ctx: Ctx, product_id: UUID, patch: ProductPatch) -> Product:
    # Lock the row and re-read it, so concurrent patches serialise and search_text and the
    # audit "before" are built from the latest committed state.
    product = ctx.session.scalar(
        select(Product)
        .where(Product.id == product_id)
        .with_for_update(of=Product)
        .execution_options(populate_existing=True)
    )
    if product is None:
        raise NotFound("Product not found")
    locale = _default_locale(ctx)
    before = _snapshot(product)
    sent = patch.model_fields_set
    if "unit_type" in sent and patch.unit_type != product.unit_type:
        _ensure_no_movements(ctx.session, product.id)  # before anything is changed
        if supplied_products(ctx.session, [product.id]):
            raise Conflict(UNIT_TYPE_IN_USE, code="unit_type_in_use")
    if "name" in sent:
        assert patch.name is not None
        product.name = _clean_names(patch.name, locale)
    if "brand" in sent:
        product.brand = _clean_text(patch.brand) or None if patch.brand is not None else None
    if "category_id" in sent:
        _check_category(ctx.session, patch.category_id)
        product.category_id = patch.category_id
    if "unit_type" in sent:
        assert patch.unit_type is not None
        product.unit_type = patch.unit_type
    if "tax_class_code" in sent:
        assert patch.tax_class_code is not None
        product.tax_class_id = _tax_class(ctx.session, patch.tax_class_code).id
    if "status" in sent:
        assert patch.status is not None
        product.status = patch.status
    if "track_expiry" in sent:
        product.track_expiry = patch.track_expiry
    product.search_text = build_search_text(product.sku, product.name, product.brand)
    product.updated_at = ctx.clock.now()
    if "plu" in sent:
        plu = _clean_plu(patch.plu)
        try:
            with ctx.session.begin_nested():  # a savepoint keeps the session usable on conflict
                product.plu = plu
        except IntegrityError as exc:
            if constraint_name(exc) == PLU_INDEX:
                raise Conflict(f"PLU {plu} is already in use", code="plu_taken") from exc
            raise
    ctx.session.flush()
    ctx.session.refresh(product)
    audit.record(
        ctx,
        action="product.updated",
        entity_type="product",
        entity_id=product.id,
        before=before,
        after=_snapshot(product),
    )
    return product


# ---- barcodes ---------------------------------------------------------------------------


def add_barcode(ctx: Ctx, product_id: UUID, raw: str) -> str:
    try:
        code = normalise_barcode(raw)
    except InvalidBarcode as exc:
        raise ValidationFailed(
            "Invalid barcode", code="invalid_barcode", details={"reason": exc.reason}
        ) from exc
    product = get_product(ctx.session, product_id)
    taken = Conflict("Barcode is already registered", code="barcode_taken")
    existing = ctx.session.get(Barcode, code)
    if existing is not None:
        taken.details = {"product_id": str(existing.product_id)}
        raise taken
    # A shop-issued code (a markdown sticker, ...); a product's code is barcode_taken, above
    # or through the unique violation below.
    kind = code_in_use(ctx.session, raw)
    if kind is not None and kind != "product":
        raise Conflict("The code is already in use", code="code_in_use", details={"kind": kind})
    try:
        with ctx.session.begin_nested():
            ctx.session.add(Barcode(code=code, product_id=product.id, created_at=ctx.clock.now()))
    except IntegrityError as exc:  # lost a race with a concurrent registration
        owner = ctx.session.scalar(select(Barcode.product_id).where(Barcode.code == code))
        taken.details = {"product_id": str(owner) if owner else None}
        raise taken from exc
    ctx.session.expire(product, ["barcodes"])
    audit.record(
        ctx,
        action="barcode.added",
        entity_type="product",
        entity_id=product.id,
        after=barcode_audit_after(code, product.sku),
    )
    return code


def remove_barcode(ctx: Ctx, product_id: UUID, raw: str) -> None:
    product = get_product(ctx.session, product_id)
    try:
        code = normalise_barcode(raw)
    except InvalidBarcode as exc:
        raise NotFound("Barcode not found") from exc
    barcode = ctx.session.scalar(
        select(Barcode).where(Barcode.code == code, Barcode.product_id == product.id)
    )
    if barcode is None:
        raise NotFound("Barcode not found")
    ctx.session.delete(barcode)
    ctx.session.flush()
    ctx.session.expire(product, ["barcodes"])
    audit.record(
        ctx,
        action="barcode.removed",
        entity_type="product",
        entity_id=product.id,
        before={"code": code, "sku": product.sku},
    )


def find_by_barcode(session: Session, raw: str) -> Product | None:
    try:
        code = normalise_barcode(raw)
    except InvalidBarcode:
        return None
    return session.scalar(
        select(Product).join(Barcode, Barcode.product_id == Product.id).where(Barcode.code == code)
    )


def barcodes_for_display(product: Product) -> list[str]:
    return [display_barcode(b.code) for b in product.barcodes]


# ---- search and paging ------------------------------------------------------------------


def _encode_cursor(product: Product) -> str:
    raw = json.dumps([product.sku.lower(), str(product.id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[str, UUID]:
    invalid = ValidationFailed("Invalid cursor", code="invalid_cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not (isinstance(data, list) and len(data) == 2):
            raise invalid
        sku, raw_id = data
        if not (isinstance(sku, str) and isinstance(raw_id, str) and _CURSOR_SKU.fullmatch(sku)):
            raise invalid
        return sku, UUID(raw_id)
    except (binascii.Error, ValueError) as exc:  # includes JSON and Unicode decode errors
        raise invalid from exc


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_products(
    session: Session,
    *,
    search: str | None,
    status: str | None,
    after: str | None,
    limit: int = 50,
) -> Page[Product]:
    if not 1 <= limit <= MAX_PAGE:
        raise ValidationFailed(f"limit must be between 1 and {MAX_PAGE}", code="invalid_limit")
    term = (search or "").strip()
    if "\x00" in term:
        raise ValidationFailed("Search text contains an invalid character", code="invalid_search")
    stmt = select(Product)
    if status is not None:
        stmt = stmt.where(Product.status == status)
    if term:
        hit = find_by_barcode(session, term)
        if hit is not None and (status is None or hit.status == status):
            return Page([hit], None)
        pattern = _escape_like(term.lower())
        # search_text starts with lower(sku), so one trigram-indexable ILIKE also covers SKU
        # prefixes; a separate "lower(sku) LIKE" branch would force a sequential scan.
        stmt = stmt.where(Product.search_text.ilike(f"%{pattern}%", escape="\\"))
    if after:
        sku, last_id = _decode_cursor(after)
        stmt = stmt.where(tuple_(func.lower(Product.sku), Product.id) > tuple_(sku, last_id))
    rows = list(
        session.scalars(stmt.order_by(func.lower(Product.sku), Product.id).limit(limit + 1))
    )
    more = len(rows) > limit
    items = rows[:limit]
    return Page(items, _encode_cursor(items[-1]) if more else None)


# ---- categories -------------------------------------------------------------------------


def _lock_category_name(session: Session, parent_id: UUID | None, name: str) -> None:
    """Serialise creation of the same (parent, name) so concurrent requests cannot both insert."""
    key = f"category:{parent_id or NIL_UUID}:{name.lower()}"
    session.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})


def _find_category(
    session: Session, parent_id: UUID | None, locale: str, name: str
) -> Category | None:
    parent = Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id
    return session.scalar(
        select(Category).where(parent, func.lower(Category.name[locale].astext) == func.lower(name))
    )


def _depth(session: Session, category_id: UUID | None) -> int:
    depth = 0
    while category_id is not None and depth <= MAX_CATEGORY_DEPTH:
        category = session.get(Category, category_id)
        if category is None:
            raise NotFound("Parent category not found")
        depth += 1
        category_id = category.parent_id
    return depth


def _check_category_names(names: list[str]) -> None:
    # ">" separates the levels of a category path in the CSV import and export
    if any(CATEGORY_PATH_SEPARATOR in n for n in names):
        raise ValidationFailed(
            f"Category names cannot contain {CATEGORY_PATH_SEPARATOR!r}", code="invalid_category"
        )


def _insert_category(
    ctx: Ctx, parent_id: UUID | None, names: dict[str, str], locale: str
) -> Category:
    _check_category_names(list(names.values()))
    if _depth(ctx.session, parent_id) + 1 > MAX_CATEGORY_DEPTH:
        raise ValidationFailed(
            f"Categories can be at most {MAX_CATEGORY_DEPTH} levels deep", code="category_too_deep"
        )
    if _find_category(ctx.session, parent_id, locale, names[locale]) is not None:
        raise Conflict(f"Category {names[locale]} already exists here", code="category_exists")
    category = Category(id=uuid7(), parent_id=parent_id, name=names, created_at=ctx.clock.now())
    ctx.session.add(category)
    ctx.session.flush()
    audit.record(
        ctx,
        action="category.created",
        entity_type="category",
        entity_id=category.id,
        after={"parent_id": parent_id, "name": names},
    )
    return category


def create_category(ctx: Ctx, *, parent_id: UUID | None, name: dict[str, str]) -> Category:
    locale = _default_locale(ctx)
    names = _clean_names(name, locale)
    _check_category_names(list(names.values()))
    _lock_category_name(ctx.session, parent_id, names[locale])
    return _insert_category(ctx, parent_id, names, locale)


def get_or_create_category_path(ctx: Ctx, path: list[str]) -> Category:
    locale = _default_locale(ctx)
    segments = [_clean_text(s) for s in path]
    if not segments or not all(segments):
        raise ValidationFailed("Category path needs non-empty names", code="invalid_category")
    _check_category_names(segments)
    if len(segments) > MAX_CATEGORY_DEPTH:
        raise ValidationFailed(
            f"Categories can be at most {MAX_CATEGORY_DEPTH} levels deep", code="category_too_deep"
        )
    parent_id: UUID | None = None
    category: Category | None = None
    for segment in segments:
        _lock_category_name(ctx.session, parent_id, segment)
        category = _find_category(ctx.session, parent_id, locale, segment)
        if category is None:
            category = _insert_category(ctx, parent_id, {locale: segment}, locale)
        parent_id = category.id
    assert category is not None
    return category


def update_category(ctx: Ctx, category_id: UUID, *, track_expiry: bool | None) -> Category:
    """Set whether the category's products track expiry (None: as its parent says). Stock and
    batches already recorded are left as they are."""
    category = ctx.session.scalar(
        select(Category)
        .where(Category.id == category_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if category is None:
        raise NotFound("Category not found")
    before = {"track_expiry": category.track_expiry}
    category.track_expiry = track_expiry
    ctx.session.flush()
    audit.record(
        ctx,
        action="category.updated",
        entity_type="category",
        entity_id=category.id,
        before=before,
        after={"track_expiry": track_expiry},
    )
    return category


def list_categories(session: Session) -> list[Category]:
    return list(session.scalars(select(Category).order_by(Category.created_at, Category.id)))
