from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from supermarket.core.db import get_session, make_engine
from supermarket.core.settings import Settings


def create_app(settings: Settings) -> FastAPI:
    engine = make_engine(settings.database_url)  # lazy: no connection yet

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="Supermarket", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine

    @app.get("/api/health")
    def health(session: Annotated[Session, Depends(get_session)]) -> JSONResponse:
        try:
            session.execute(text("select 1"))
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503, content={"status": "ok", "database": "unavailable"}
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    return app
