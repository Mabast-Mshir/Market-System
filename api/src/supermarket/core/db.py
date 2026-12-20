from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session


def make_engine(url: str) -> Engine:
    """Create an engine. It does not connect until first use.

    hide_parameters: statement parameters (passwords, tokens, user data) never appear in
    SQLAlchemy's error text, so they cannot reach the 500 log (m2).
    """
    return create_engine(url, pool_pre_ping=True, hide_parameters=True)


def get_session(request: Request) -> Iterator[Session]:
    """Yield a session on the app's engine; commit on success, roll back on error.

    Use it only through ``SessionDep``. The scope is "function", so the commit runs
    when the route function returns, BEFORE the response is sent; a failed commit
    becomes an error response instead of surfacing after a 200 went out. FastAPI
    refuses request-scoped dependencies that depend on function-scoped ones, so
    every dependency that itself depends on the session must also be declared with
    ``Depends(..., scope="function")``.
    """
    with Session(request.app.state.engine) as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


def libpq_url(sqlalchemy_url: str) -> str:
    """Turn a SQLAlchemy URL into one libpq tools (pg_dump etc.) accept."""
    return sqlalchemy_url.replace("+psycopg", "", 1)


SessionDep = Annotated[Session, Depends(get_session, scope="function")]


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
