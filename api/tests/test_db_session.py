import uuid

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from supermarket.core.db import SessionDep, make_engine


@pytest.fixture
def scratch(owner_engine, db_urls):
    """A committed scratch table; sm_app may write to it. Dropped afterwards."""
    table = f"scratch_{uuid.uuid4().hex[:8]}"
    with owner_engine.begin() as c:
        c.execute(text(f"create table {table} (id int primary key)"))
        c.execute(text(f"grant select, insert on {table} to sm_app"))
        # constraint that fails only at commit time
        c.execute(
            text(
                f"create table {table}_c (id int, constraint {table}_c_fk foreign key (id) "
                f"references {table}(id) deferrable initially deferred)"
            )
        )
        c.execute(text(f"grant select, insert on {table}_c to sm_app"))
    yield table
    with owner_engine.begin() as c:
        c.execute(text(f"drop table {table}_c, {table}"))


@pytest.fixture
def real_client(db_urls, scratch):
    app = FastAPI()
    app.state.engine = make_engine(db_urls.app)

    @app.post("/ok")
    def ok(session: SessionDep):
        session.execute(text(f"insert into {scratch} values (1)"))
        return {"ok": True}

    @app.post("/boom")
    def boom(session: SessionDep):
        session.execute(text(f"insert into {scratch} values (2)"))
        raise HTTPException(status_code=400, detail="nope")

    @app.post("/commit-fails")
    def commit_fails(session: SessionDep):
        session.execute(text(f"insert into {scratch}_c values (999)"))
        return {"ok": True}

    yield TestClient(app, raise_server_exceptions=False)
    app.state.engine.dispose()


def _count(owner_engine, table):
    with owner_engine.connect() as c:
        return c.execute(text(f"select count(*) from {table}")).scalar_one()


def test_commit_on_success(real_client, owner_engine, scratch):
    assert real_client.post("/ok").status_code == 200
    assert _count(owner_engine, scratch) == 1


def test_rollback_on_exception(real_client, owner_engine, scratch):
    assert real_client.post("/boom").status_code == 400
    assert _count(owner_engine, scratch) == 0


def test_failed_commit_returns_error_not_200(real_client, owner_engine, scratch):
    r = real_client.post("/commit-fails")
    assert r.status_code >= 500
    assert _count(owner_engine, f"{scratch}_c") == 0


def test_engine_errors_never_carry_statement_parameters(db_urls):
    # m2: the 500 log prints SQLAlchemy's error text; parameters (passwords, tokens) must
    # not be in it.
    from sqlalchemy.exc import DBAPIError

    engine = make_engine(db_urls.app)
    try:
        with engine.connect() as conn, pytest.raises(DBAPIError) as exc:
            conn.execute(text("select cast(:v as text), 1 / 0"), {"v": "Secret-Canary-4242"})
    finally:
        engine.dispose()
    assert "Secret-Canary-4242" not in str(exc.value)
    assert "hidden due to hide_parameters" in str(exc.value)
