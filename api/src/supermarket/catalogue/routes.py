from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service
from supermarket.catalogue.models import Category, Product
from supermarket.catalogue.service import ProductInput, ProductPatch, Status
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound
from supermarket.pricing.service import current_prices

router = APIRouter(prefix="/api", tags=["catalogue"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
EditCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_EDIT), scope="function")]


class BarcodeBody(BaseModel):
    code: str


class ProductSearchBody(BaseModel):
    search: str
    status: Status | None = None
    limit: int = 50


class ProductOut(BaseModel):
    id: UUID
    sku: str
    name: dict[str, str]
    brand: str | None
    plu: str | None
    category_id: UUID | None
    unit_type: Literal["each", "weight"]
    tax_class_code: str
    status: Status
    track_expiry: bool | None  # null: as the category says
    barcodes: list[str]
    current_price_minor: int | None


class ProductPageOut(BaseModel):
    items: list[ProductOut]
    next_cursor: str | None


class CategoryBody(BaseModel):
    parent_id: UUID | None = None
    name: dict[str, str]


class CategoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_expiry: bool | None  # null: as the parent category says


class CategoryOut(BaseModel):
    id: UUID
    parent_id: UUID | None
    name: dict[str, str]
    track_expiry: bool | None


def product_json(p: Product, price_minor: int | None = None) -> dict:
    return {
        "id": p.id,
        "sku": p.sku,
        "name": p.name,
        "brand": p.brand,
        "plu": p.plu,
        "category_id": p.category_id,
        "unit_type": p.unit_type,
        "tax_class_code": p.tax_class.code,
        "status": p.status,
        "track_expiry": p.track_expiry,
        "barcodes": service.barcodes_for_display(p),
        "current_price_minor": price_minor,
    }


def products_json(ctx: Ctx, products: list[Product]) -> list[dict]:
    """Serialise products with their current price, looked up in one query."""
    prices = (
        current_prices(ctx.session, ctx.store_id, [p.id for p in products], ctx.clock.now())
        if ctx.store_id is not None
        else {}
    )
    return [
        product_json(p, prices[p.id].amount_minor if p.id in prices else None) for p in products
    ]


def category_json(c: Category) -> dict:
    return {"id": c.id, "parent_id": c.parent_id, "name": c.name, "track_expiry": c.track_expiry}


@router.get("/products", response_model=ProductPageOut)
def list_products(
    ctx: ViewCtx,
    search: str | None = None,
    status: Status | None = None,
    after: str | None = None,
    limit: Annotated[int, Query(ge=1, le=service.MAX_PAGE)] = 50,
) -> dict:
    page = service.search_products(
        ctx.session, search=search, status=status, after=after, limit=limit
    )
    return {"items": products_json(ctx, page.items), "next_cursor": page.next_cursor}


@router.post("/products/search", response_model=ProductPageOut)
def search_products(body: ProductSearchBody, ctx: ViewCtx) -> dict:
    """The first page of `GET /products?search=`, with the text in the body: scanner boxes use
    it, where a gift card or credit note may be scanned by mistake (a URL is logged)."""
    page = service.search_products(
        ctx.session, search=body.search, status=body.status, after=None, limit=body.limit
    )
    return {"items": products_json(ctx, page.items), "next_cursor": page.next_cursor}


@router.post("/products", response_model=ProductOut, status_code=201)
def create_product(body: ProductInput, ctx: EditCtx) -> dict:
    return products_json(ctx, [service.create_product(ctx, body)])[0]


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: UUID, ctx: ViewCtx) -> dict:
    return products_json(ctx, [service.get_product(ctx.session, product_id)])[0]


@router.patch("/products/{product_id}", response_model=ProductOut)
def update_product(product_id: UUID, body: ProductPatch, ctx: EditCtx) -> dict:
    return products_json(ctx, [service.update_product(ctx, product_id, body)])[0]


@router.post("/products/{product_id}/barcodes", status_code=201)
def add_barcode(product_id: UUID, body: BarcodeBody, ctx: EditCtx) -> dict:
    code = service.add_barcode(ctx, product_id, body.code)
    return {"code": service.display_barcode(code)}


@router.delete("/products/{product_id}/barcodes/{code}", status_code=204)
def remove_barcode(product_id: UUID, code: str, ctx: EditCtx) -> Response:
    service.remove_barcode(ctx, product_id, code)
    return Response(status_code=204)


@router.get("/barcodes/{raw}", response_model=ProductOut)
def lookup_barcode(raw: str, ctx: ViewCtx) -> dict:
    product = service.find_by_barcode(ctx.session, raw)
    if product is None:
        raise NotFound("Barcode not found")
    return products_json(ctx, [product])[0]


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(ctx: ViewCtx) -> list[dict]:
    return [category_json(c) for c in service.list_categories(ctx.session)]


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(body: CategoryBody, ctx: EditCtx) -> dict:
    return category_json(service.create_category(ctx, parent_id=body.parent_id, name=body.name))


@router.patch("/categories/{category_id}", response_model=CategoryOut)
def update_category(category_id: UUID, body: CategoryPatch, ctx: EditCtx) -> dict:
    return category_json(service.update_category(ctx, category_id, track_expiry=body.track_expiry))
