from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session


def make_engine(url: str) -> Engine:
    """Create an engine. It does not connect until first use."""
    return create_engine(url, pool_pre_ping=True)


def get_session(request: Request) -> Iterator[Session]:
    """Yield a session on the app's engine; commit on success, roll back on error."""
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
