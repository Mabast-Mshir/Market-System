from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue import service
from supermarket.catalogue.models import Category, Product
from supermarket.catalogue.service import ProductInput, ProductPatch, Status
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound

router = APIRouter(prefix="/api", tags=["catalogue"])

ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]
EditCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_EDIT), scope="function")]


class BarcodeBody(BaseModel):
    code: str


class CategoryBody(BaseModel):
    parent_id: UUID | None = None
    name: dict[str, str]


def product_json(p: Product) -> dict:
    return {
        "id": p.id,
        "sku": p.sku,
        "name": p.name,
        "brand": p.brand,
        "category_id": p.category_id,
        "unit_type": p.unit_type,
        "tax_class_code": p.tax_class.code,
        "status": p.status,
        "barcodes": service.barcodes_for_display(p),
    }


def category_json(c: Category) -> dict:
    return {"id": c.id, "parent_id": c.parent_id, "name": c.name}


@router.get("/products")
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
    return {"items": [product_json(p) for p in page.items], "next_cursor": page.next_cursor}


@router.post("/products", status_code=201)
def create_product(body: ProductInput, ctx: EditCtx) -> dict:
    return product_json(service.create_product(ctx, body))


@router.get("/products/{product_id}")
def get_product(product_id: UUID, ctx: ViewCtx) -> dict:
    return product_json(service.get_product(ctx.session, product_id))


@router.patch("/products/{product_id}")
def update_product(product_id: UUID, body: ProductPatch, ctx: EditCtx) -> dict:
    return product_json(service.update_product(ctx, product_id, body))


@router.post("/products/{product_id}/barcodes", status_code=201)
def add_barcode(product_id: UUID, body: BarcodeBody, ctx: EditCtx) -> dict:
    code = service.add_barcode(ctx, product_id, body.code)
    return {"code": service.display_barcode(code)}


@router.delete("/products/{product_id}/barcodes/{code}", status_code=204)
def remove_barcode(product_id: UUID, code: str, ctx: EditCtx) -> Response:
    service.remove_barcode(ctx, product_id, code)
    return Response(status_code=204)


@router.get("/barcodes/{raw}")
def lookup_barcode(raw: str, ctx: ViewCtx) -> dict:
    product = service.find_by_barcode(ctx.session, raw)
    if product is None:
        raise NotFound("Barcode not found")
    return product_json(product)


@router.get("/categories")
def list_categories(ctx: ViewCtx) -> list[dict]:
    return [category_json(c) for c in service.list_categories(ctx.session)]


@router.post("/categories", status_code=201)
def create_category(body: CategoryBody, ctx: EditCtx) -> dict:
    return category_json(service.create_category(ctx, parent_id=body.parent_id, name=body.name))
