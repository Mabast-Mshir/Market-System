import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from supermarket.app import create_app
from supermarket.auth import passwords
from supermarket.core.clock import FixedClock
from supermarket.core.db import get_session
from supermarket.core.settings import Settings

ADMIN_URL = os.environ.get(
    "SUPERMARKET_TEST_ADMIN_URL", "postgresql+psycopg://postgres@127.0.0.1:54329/postgres"
)
API_DIR = Path(__file__).resolve().parent.parent
# PostgreSQL 18 client tools: the repo's docker wrappers unless the host has native ones.
PG_BIN_DIR = Path(
    os.environ.get("SUPERMARKET_TEST_PG_BIN_DIR") or API_DIR.parent / "scripts" / "pg18-bin"
)


# Argon2 is slow on purpose and most tests sign someone in: the suite hashes with the cheapest
# parameters. test_production_hasher.py checks the ones the application really uses.
passwords._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@dataclass(frozen=True)
class DbUrls:
    owner: str
    app: str
    name: str


def _ensure_roles(conn) -> None:
    for role, attrs in (("sm_owner", "LOGIN CREATEDB REPLICATION"), ("sm_app", "LOGIN")):
        exists = conn.execute(text("select 1 from pg_roles where rolname = :r"), {"r": role})
        if exists.scalar() is None:
            conn.execute(text(f"CREATE ROLE {role} {attrs}"))


@pytest.fixture(scope="session")
def db_urls() -> Iterator[DbUrls]:
    name = f"sm_test_{secrets.token_hex(4)}"
    admin_url = make_url(ADMIN_URL)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        _ensure_roles(conn)
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER sm_owner'))
    urls = DbUrls(
        owner=admin_url.set(username="sm_owner", database=name).render_as_string(False),
        app=admin_url.set(username="sm_app", database=name).render_as_string(False),
        name=name,
    )
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = urls.owner
        command.upgrade(cfg, "head")
        yield urls
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="session")
def owner_engine(db_urls: DbUrls) -> Iterator[Engine]:
    engine = create_engine(db_urls.owner)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app_engine(db_urls: DbUrls) -> Iterator[Engine]:
    engine = create_engine(db_urls.app)
    yield engine
    engine.dispose()


@pytest.fixture
def db(app_engine: Engine) -> Iterator[Session]:
    conn = app_engine.connect()
    outer = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        conn.close()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 12, 18, 10, 0, tzinfo=UTC))


@pytest.fixture
def owner_conn(owner_engine: Engine) -> Iterator[Connection]:
    """Owner connection inside an outer transaction that is rolled back (DDL included)."""
    conn = owner_engine.connect()
    outer = conn.begin()
    try:
        yield conn
    finally:
        outer.rollback()
        conn.close()


@pytest.fixture
def settings(db_urls: DbUrls) -> Settings:
    return Settings(
        database_url=db_urls.app,
        owner_database_url=db_urls.owner,
        cookie_secure=False,
        pg_bin_dir=PG_BIN_DIR,
    )


@pytest.fixture
def client(settings: Settings, db: Session, clock: FixedClock) -> TestClient:
    app = create_app(settings, clock=clock)

    def _override() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_session] = _override
    return TestClient(app)


PASSWORD = "correct horse battery"


def login(client: TestClient, username: str, password: str = PASSWORD) -> None:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


@pytest.fixture
def app_with_probe(client: TestClient):
    """The app with a test-only route that needs prices.edit."""
    from fastapi import Depends

    from supermarket.auth.deps import require
    from supermarket.auth.permissions import Permission

    needs_prices_dep = Depends(require(Permission.PRICES_EDIT), scope="function")

    @client.app.get("/api/_needs_prices")
    def needs_prices(_=needs_prices_dep) -> dict:
        return {"ok": True}

    return client.app


@pytest.fixture
def client_as(app_with_probe, db: Session, clock: FixedClock):
    """Factory: a logged-in TestClient for a fresh user with the given role."""
    from factories import make_store, make_user
    from sqlalchemy import select

    from supermarket.stores.models import Store

    def factory(role_code: str) -> TestClient:
        store = db.execute(select(Store)).scalars().first() or make_store(db, clock)
        user = make_user(db, clock, store, role_code=role_code)
        c = TestClient(app_with_probe)
        login(c, user.username)
        return c

    return factory
