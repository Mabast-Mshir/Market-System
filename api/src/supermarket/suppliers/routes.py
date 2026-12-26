"""Suppliers, what they sell, a product's supply, and the stock scan. A supplier's contact
details go in bodies only, never in a URL. Costs are null without costs.view."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from supermarket.auth.deps import require, require_any
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service as catalogue
from supermarket.core.context import Ctx
from supermarket.core.errors import ValidationFailed
from supermarket.stock.batches import tracks_expiry
from supermarket.suppliers import service
from supermarket.suppliers.models import Supplier
from supermarket.suppliers.service import (
    Offer,
    StockScan,
    SupplierIn,
    SupplierProductIn,
    SupplyIn,
)

router = APIRouter(prefix="/api", tags=["suppliers"])

READ_PERMISSIONS = (
    Permission.SUPPLIERS_MANAGE,
    Permission.PURCHASE_ORDERS_MANAGE,
    Permission.GOODS_IN_RECEIVE,
    Permission.SUPPLIER_RETURNS_MANAGE,
)
_read = require_any(*READ_PERMISSIONS)
ReadCtx = Annotated[Ctx, Depends(_read, scope="function")]
ManageCtx = Annotated[Ctx, Depends(require(Permission.SUPPLIERS_MANAGE), scope="function")]
SupplyCtx = Annotated[
    Ctx,
    Depends(require_any(Permission.SUPPLIERS_MANAGE, Permission.CATALOGUE_EDIT), scope="function"),
]
ScanCtx = Annotated[
    Ctx,
    Depends(
        require_any(
            Permission.GOODS_IN_RECEIVE,
            Permission.STOCK_COUNTS_COUNT,
            Permission.STOCK_RECORD_WASTE,
            Permission.SUPPLIER_RETURNS_MANAGE,
        ),
        scope="function",
    ),
]
Limit = Annotated[int, Query(ge=1, le=catalogue.MAX_PAGE)]


class SupplierOut(BaseModel):
    id: UUID
    code: str
    name: str
    contact_name: str | None
    phone: str | None
    email: str | None
    address: str | None
    notes: str | None
    lead_time_days: int
    active: bool
    created_at: datetime
    updated_at: datetime


class SupplierPage(BaseModel):
    items: list[SupplierOut]
    next_cursor: str | None


class SupplierProductOut(BaseModel):
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    supplier_active: bool
    product_id: UUID
    sku: str
    name: dict[str, str]
    unit_type: Literal["each", "weight"]
    supplier_sku: str | None
    pack_size: int  # base units
    pack_cost_minor: int | None  # null without costs.view, or unknown
    unit_cost_micro: int | None  # likewise
    case_barcode: str | None
    is_preferred: bool
    updated_at: datetime


class SupplierProductPage(BaseModel):
    items: list[SupplierProductOut]
    next_cursor: str | None


class SupplierSearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str
    limit: Annotated[int, Field(ge=1, le=catalogue.MAX_PAGE)] = 10


class RemovedOut(BaseModel):
    product_id: UUID
    preferred_supplier_id: UUID | None  # null: the product now has no preferred supplier


class LevelsOut(BaseModel):
    min_level: int
    reorder_level: int


class SupplyOut(BaseModel):
    product_id: UUID
    track_expiry: bool | None  # the product's own setting; null: as the category says
    tracks_expiry: bool  # what applies
    levels: LevelsOut | None  # this store's
    preferred_supplier_id: UUID | None  # null too without a supplier read permission
    suppliers: list[SupplierProductOut] | None  # null without a supplier read permission


class StockScanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str


def _supplier_out(s: Supplier) -> SupplierOut:
    return SupplierOut.model_validate(s, from_attributes=True)


def _offer_out(ctx: Ctx, offer: Offer) -> SupplierProductOut:
    row, supplier, product = offer.row, offer.supplier, offer.product
    costs = Permission.COSTS_VIEW in ctx.permissions
    return SupplierProductOut(
        supplier_id=supplier.id,
        supplier_code=supplier.code,
        supplier_name=supplier.name,
        supplier_active=supplier.active,
        product_id=product.id,
        sku=product.sku,
        name=product.name,
        unit_type=product.unit_type,
        supplier_sku=row.supplier_sku,
        pack_size=row.pack_size,
        pack_cost_minor=row.pack_cost_minor if costs else None,
        unit_cost_micro=service.offer_cost_micro(row) if costs else None,
        case_barcode=service.shown_case_barcode(row),
        is_preferred=service.is_preferred(row, supplier),
        updated_at=row.updated_at,
    )


def _supply_out(ctx: Ctx, product_id: UUID) -> SupplyOut:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    session = ctx.session
    product = catalogue.get_product(session, product_id)
    readable = any(p in ctx.permissions for p in READ_PERMISSIONS)
    offers = service.offers_of_product(session, product_id) if readable else []
    levels = service.stock_levels(session, ctx.store_id, product_id)
    return SupplyOut(
        product_id=product_id,
        track_expiry=product.track_expiry,
        tracks_expiry=tracks_expiry(session, [product_id])[product_id],
        levels=LevelsOut.model_validate(levels, from_attributes=True) if levels else None,
        preferred_supplier_id=service.preferred_supplier_id(offers),
        suppliers=[_offer_out(ctx, o) for o in offers] if readable else None,
    )


@router.get("/suppliers")
def list_suppliers(
    ctx: ReadCtx, cursor: str | None = None, limit: Limit = service.PAGE_SIZE
) -> SupplierPage:
    items, next_cursor = service.list_suppliers(ctx.session, cursor=cursor, limit=limit)
    return SupplierPage(items=[_supplier_out(s) for s in items], next_cursor=next_cursor)


@router.post("/suppliers", status_code=201)
def create_supplier(body: SupplierIn, ctx: ManageCtx) -> SupplierOut:
    return _supplier_out(service.create_supplier(ctx, body))


@router.get("/suppliers/{supplier_id}")
def get_supplier(supplier_id: UUID, ctx: ReadCtx) -> SupplierOut:
    return _supplier_out(service.get_supplier(ctx.session, supplier_id))


@router.put("/suppliers/{supplier_id}")
def update_supplier(supplier_id: UUID, body: SupplierIn, ctx: ManageCtx) -> SupplierOut:
    return _supplier_out(service.update_supplier(ctx, supplier_id, body))


@router.get("/suppliers/{supplier_id}/products")
def list_supplier_products(
    supplier_id: UUID, ctx: ReadCtx, cursor: str | None = None, limit: Limit = service.PAGE_SIZE
) -> SupplierProductPage:
    offers, next_cursor = service.offers_of_supplier(
        ctx.session, supplier_id, cursor=cursor, limit=limit
    )
    return SupplierProductPage(items=[_offer_out(ctx, o) for o in offers], next_cursor=next_cursor)


@router.post("/suppliers/{supplier_id}/products/search")
def search_supplier_products(
    supplier_id: UUID, body: SupplierSearchBody, ctx: ReadCtx
) -> list[SupplierProductOut]:
    """For ordering: the text is in the body, as a card may be scanned by mistake (a URL is
    logged)."""
    offers = service.search_offers(ctx.session, supplier_id, body.search, limit=body.limit)
    return [_offer_out(ctx, o) for o in offers]


@router.put("/suppliers/{supplier_id}/products/{product_id}")
def put_supplier_product(
    supplier_id: UUID, product_id: UUID, body: SupplierProductIn, ctx: ManageCtx
) -> SupplierProductOut:
    try:
        offer = service.put_supplier_product(ctx, supplier_id, product_id, body)
    except service.OfferChanged as exc:
        current = _offer_out(ctx, exc.current).model_dump(mode="json") if exc.current else None
        exc.details = {"current": current}
        raise
    return _offer_out(ctx, offer)


@router.delete("/suppliers/{supplier_id}/products/{product_id}")
def remove_supplier_product(supplier_id: UUID, product_id: UUID, ctx: ManageCtx) -> RemovedOut:
    preferred = service.remove_supplier_product(ctx, supplier_id, product_id)
    return RemovedOut(product_id=product_id, preferred_supplier_id=preferred)


@router.get("/products/{product_id}/supply")
def get_supply(product_id: UUID, ctx: ReadCtx) -> SupplyOut:
    return _supply_out(ctx, product_id)


@router.put("/products/{product_id}/supply")
def put_supply(product_id: UUID, body: SupplyIn, ctx: SupplyCtx) -> SupplyOut:
    service.set_supply(ctx, product_id, body)
    return _supply_out(ctx, product_id)


@router.post("/stock/scan")
def scan_stock(body: StockScanBody, ctx: ScanCtx) -> StockScan:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return service.scan_stock_code(ctx, body.code)
