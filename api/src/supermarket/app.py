from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from supermarket.auth.admin_routes import router as admin_router
from supermarket.auth.routes import router as auth_router
from supermarket.catalogue.import_routes import router as import_router
from supermarket.catalogue.routes import router as catalogue_router
from supermarket.checkout.basket_routes import router as baskets_router
from supermarket.checkout.sale_routes import router as sales_router
from supermarket.checkout.settings_routes import router as checkout_settings_router
from supermarket.checkout.till_auth import router as till_auth_router
from supermarket.checkout.tills_routes import router as tills_router
from supermarket.core.clock import Clock, SystemClock
from supermarket.core.db import SessionDep, make_engine
from supermarket.core.error_handlers import register_error_handlers
from supermarket.core.settings import Settings
from supermarket.core.upload_limit import UploadLimitMiddleware
from supermarket.customers.routes import router as customers_router
from supermarket.customers.till_routes import router as till_customers_router
from supermarket.fiscal.routes import router as receipts_router
from supermarket.ops.routes import router as ops_router
from supermarket.pricing.markdown_routes import router as markdowns_router
from supermarket.pricing.price_list_routes import router as price_lists_router
from supermarket.pricing.promotion_routes import router as promotions_router
from supermarket.pricing.routes import router as prices_router
from supermarket.pricing.shelf_label_routes import router as shelf_labels_router
from supermarket.pricing.tax_routes import router as tax_router
from supermarket.purchasing.order_routes import router as purchase_orders_router
from supermarket.purchasing.receipt_routes import router as goods_in_router
from supermarket.purchasing.suggestion_routes import router as suggestions_router
from supermarket.purchasing.supplier_return_routes import router as supplier_returns_router
from supermarket.reports.routes import router as reports_router
from supermarket.returns.routes import router as returns_router
from supermarket.shifts.routes import router as shifts_router
from supermarket.stock.count_routes import router as stock_counts_router
from supermarket.stock.expiry_routes import router as expiry_router
from supermarket.stock.routes import router as stock_router
from supermarket.stored_value.routes import UPLOAD_PATH as GIFT_CARD_UPLOAD
from supermarket.stored_value.routes import router as gift_cards_router
from supermarket.stored_value.till_routes import router as card_loads_router
from supermarket.suppliers.import_routes import UPLOAD_PATHS as SUPPLY_UPLOADS
from supermarket.suppliers.import_routes import router as supply_import_router
from supermarket.suppliers.routes import router as suppliers_router


def create_app(settings: Settings, *, clock: Clock | None = None) -> FastAPI:
    engine = make_engine(settings.database_url)  # lazy: no connection yet

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="Supermarket", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.clock = clock or SystemClock()
    register_error_handlers(app)
    for path in (
        "/api/catalogue/import",
        "/api/price-lists/check",
        "/api/price-lists/apply",
        GIFT_CARD_UPLOAD,
        *SUPPLY_UPLOADS,
    ):
        app.add_middleware(UploadLimitMiddleware, path=path)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(tax_router)
    app.include_router(catalogue_router)
    app.include_router(import_router)
    app.include_router(prices_router)
    app.include_router(price_lists_router)
    app.include_router(promotions_router)
    app.include_router(markdowns_router)
    app.include_router(shelf_labels_router)
    app.include_router(stock_router)
    app.include_router(expiry_router)
    app.include_router(stock_counts_router)
    app.include_router(suppliers_router)
    app.include_router(supply_import_router)
    app.include_router(purchase_orders_router)
    app.include_router(suggestions_router)
    app.include_router(goods_in_router)
    app.include_router(supplier_returns_router)
    app.include_router(checkout_settings_router)
    app.include_router(tills_router)
    app.include_router(till_auth_router)
    app.include_router(shifts_router)
    app.include_router(baskets_router)
    app.include_router(card_loads_router)
    app.include_router(gift_cards_router)
    app.include_router(customers_router)
    app.include_router(till_customers_router)
    app.include_router(sales_router)
    app.include_router(returns_router)
    app.include_router(receipts_router)
    app.include_router(reports_router)
    app.include_router(ops_router)

    @app.get("/api/health")
    def health(session: SessionDep) -> JSONResponse:
        try:
            session.execute(text("select 1"))
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503, content={"status": "degraded", "database": "unavailable"}
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    return app
