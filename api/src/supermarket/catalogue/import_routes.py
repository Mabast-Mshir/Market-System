from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, UploadFile
from sqlalchemy import func, select

from supermarket.auth.deps import require
from supermarket.auth.permissions import Permission
from supermarket.catalogue.csv_io import ExportRow, write_product_csv
from supermarket.catalogue.importer import CHUNK, ImportReport, import_products
from supermarket.catalogue.models import Barcode, Category, Product
from supermarket.core.context import Ctx
from supermarket.core.errors import PayloadTooLarge, ValidationFailed
from supermarket.pricing.models import TaxClass
from supermarket.pricing.service import current_prices
from supermarket.stores.service import get_store

router = APIRouter(prefix="/api/catalogue", tags=["catalogue"])

ImportCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_IMPORT), scope="function")]
ViewCtx = Annotated[Ctx, Depends(require(Permission.CATALOGUE_VIEW), scope="function")]

READ_BLOCK = 1024 * 1024


def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read the upload block by block, stopping as soon as it is over the limit."""
    data = bytearray()
    while block := file.file.read(READ_BLOCK):
        data += block
        if len(data) > max_bytes:
            raise PayloadTooLarge(
                f"The file is larger than {max_bytes // (1024 * 1024)} MB",
                details={"max_bytes": max_bytes},
            )
    return bytes(data)


@router.post("/import")
def import_csv(
    request: Request, file: UploadFile, ctx: ImportCtx, dry_run: bool = True
) -> ImportReport:
    max_bytes = request.app.state.settings.max_upload_mb * 1024 * 1024
    data = _read_limited(file, max_bytes)
    report = import_products(ctx, data, dry_run=dry_run)
    if not report.valid:
        raise ValidationFailed(
            "The file has errors; nothing was imported",
            code="import_invalid",
            details=asdict(report),
        )
    return report


@router.get("/export.csv")
def export_csv(ctx: ViewCtx) -> Response:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    session = ctx.session
    store = get_store(session, ctx.store_id)
    locale = store.default_locale

    paths: dict[UUID, list[str]] = {}
    cats = {
        c.id: (c.parent_id, c.name.get(locale) or next(iter(c.name.values()), ""))
        for c in session.scalars(select(Category))
    }

    def path_of(cid: UUID) -> list[str]:
        if cid not in paths:
            parent, name = cats[cid]
            paths[cid] = [*(path_of(parent) if parent else []), name]
        return paths[cid]

    barcodes: dict[UUID, list[str]] = {}
    for product_id, code in session.execute(
        select(Barcode.product_id, Barcode.code).order_by(Barcode.code)
    ):
        barcodes.setdefault(product_id, []).append(code)

    products = session.execute(
        select(
            Product.id,
            Product.sku,
            Product.name,
            Product.brand,
            Product.category_id,
            Product.unit_type,
            Product.status,
            Product.plu,
            TaxClass.code.label("tax_code"),
        )
        .join(TaxClass, TaxClass.id == Product.tax_class_id)
        .order_by(func.lower(Product.sku), Product.id)
    ).all()
    prices: dict = {}
    ids = [p.id for p in products]
    for i in range(0, len(ids), CHUNK):
        prices |= current_prices(session, ctx.store_id, ids[i : i + CHUNK], ctx.clock.now())
    locales = sorted({loc for p in products for loc in p.name})
    rows = (
        ExportRow(
            sku=p.sku,
            names=p.name,
            category_path=path_of(p.category_id) if p.category_id else None,
            brand=p.brand,
            unit_type=p.unit_type,
            tax_class=p.tax_code,
            barcodes=barcodes.get(p.id, []),
            plu=p.plu,
            price_minor=prices[p.id].amount_minor if p.id in prices else None,
            status=p.status,
        )
        for p in products
    )
    text = write_product_csv(
        rows,
        locales=locales,
        default_locale=locale,
        currency_exponent=store.currency_exponent,
    )
    return Response(
        # The BOM tells Excel the file is UTF-8; without it Arabic names show as mojibake
        # and a save-and-reimport corrupts them. The importer strips it (utf-8-sig).
        "\ufeff" + text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="products.csv"'},
    )
