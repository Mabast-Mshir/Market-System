import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from supermarket.cli import app

CANARY = "Leak-Canary-98765"
OPTIONS = [
    "init",
    "--store-code", "MAIN",
    "--store-name", "Main",
    "--timezone", "Asia/Baghdad",
    "--currency", "USD",
    "--exponent", "2",
    "--prices-include-tax",
    "--admin-username", "admin",
    "--admin-display-name", "Admin",
]  # fmt: skip


def test_init_failure_does_not_leak_password():
    dead = "postgresql+psycopg://sm_app@127.0.0.1:1/none"
    env = os.environ | {
        "SUPERMARKET_DATABASE_URL": dead,
        "SUPERMARKET_OWNER_DATABASE_URL": dead,
        "SUPERMARKET_INIT_ADMIN_PASSWORD": CANARY,
    }
    # A real process, so Typer's own exception rendering (not CliRunner's) is exercised.
    result = subprocess.run(
        [sys.executable, "-c", "from supermarket.cli import app; app()", *OPTIONS],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "OperationalError" in result.stdout + result.stderr  # failed for the expected reason
    assert CANARY not in result.stdout + result.stderr


def test_password_flag_is_not_accepted(monkeypatch):
    result = CliRunner().invoke(app, [*OPTIONS, "--admin-password", "x"])
    assert result.exit_code != 0
    assert "No such option" in result.output


def _cli_env(settings, monkeypatch):
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("SUPERMARKET_OWNER_DATABASE_URL", settings.owner_database_url)


def test_verify_ledger_ok(settings, monkeypatch):
    _cli_env(settings, monkeypatch)
    result = CliRunner().invoke(app, ["verify-ledger"])
    assert result.exit_code == 0, result.output
    assert "Ledger OK" in result.output


def test_verify_ledger_reports_mismatch(settings, owner_engine, monkeypatch):
    from datetime import UTC, datetime

    from factories import assert_purged, make_product, make_store, purge_store, system_ctx
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from supermarket.core.clock import FixedClock
    from supermarket.stock import service
    from supermarket.stock.rules import MovementType

    _cli_env(settings, monkeypatch)
    clock = FixedClock(datetime(2026, 12, 18, 10, 0, tzinfo=UTC))
    store_id = product_id = None
    try:
        with Session(owner_engine) as s:
            store = make_store(s, clock, code="CLILEDG")
            store_id = store.id
            product = make_product(s, clock, store, sku="CLILEDG-1")
            product_id = product.id
            service.record_movement(
                system_ctx(s, clock, store.id), product_id=product.id,
                movement_type=MovementType.RECEIVED, quantity_delta=5, reason=None,
            )  # fmt: skip
            s.execute(
                text("update stock_balances set quantity = 9 where store_id = :s"), {"s": store.id}
            )
            s.commit()
        result = CliRunner().invoke(app, ["verify-ledger"])
        lines = result.output.strip().splitlines()
        assert result.exit_code == 1, result.output
        assert len(lines) == 1 and f"product={product_id}" in lines[0]
        assert "balance=9" in lines[0] and "ledger_sum=5" in lines[0]
    finally:
        purge_store(owner_engine, store_id, skus=["CLILEDG-1"], tax_codes=["STD"])
    assert_purged(owner_engine, store_id, skus=["CLILEDG-1"], tax_codes=["STD"])


def test_verify_ledger_prints_batch_problems(settings, monkeypatch):
    from uuid import UUID

    from supermarket import cli
    from supermarket.stock.ledger_check import LedgerMismatch

    _cli_env(settings, monkeypatch)
    store, product, batch = (UUID(int=n) for n in (1, 2, 3))
    found = [
        LedgerMismatch(store, product, 6, 7, kind="batch", batch_id=batch),
        LedgerMismatch(store, product, 5, 7, kind="batches_over_stock"),
    ]
    monkeypatch.setattr(cli, "verify_ledger", lambda conn: found)
    result = CliRunner().invoke(app, ["verify-ledger"])
    assert result.exit_code == 1, result.output
    where = f"store={store} product={product}"
    assert result.output.strip().splitlines() == [
        f"BATCH MISMATCH {where} batch={batch} remaining=6 entries_sum=7",
        f"BATCHES OVER STOCK {where} balance=5 in_batches=7",
    ]


def test_openapi_prints_schema_without_database_or_environment(monkeypatch):
    for name in ("SUPERMARKET_DATABASE_URL", "SUPERMARKET_OWNER_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    result = CliRunner().invoke(app, ["openapi"])
    assert result.exit_code == 0, result.output
    import json

    doc = json.loads(result.output)
    assert "/api/auth/login" in doc["paths"]


def _shared_session(db, monkeypatch):
    import supermarket.cli as cli

    class SharedSession:  # run the command inside the test's rolled-back transaction
        def __init__(self, _engine):
            pass

        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(cli, "Session", SharedSession)


def test_create_tax_class_cli(db, clock, settings, monkeypatch):
    from factories import make_store
    from sqlalchemy import select

    from supermarket.audit.models import AuditLog
    from supermarket.pricing.models import TaxClass, TaxRate

    _shared_session(db, monkeypatch)
    _cli_env(settings, monkeypatch)
    args = ["create-tax-class", "--code", "STD", "--name", "Standard", "--rate", "15"]
    runner = CliRunner()
    no_store = runner.invoke(app, args)
    assert no_store.exit_code == 1 and "not_initialised" in no_store.output
    make_store(db, clock)
    ok = runner.invoke(app, args)
    assert ok.exit_code == 0, ok.output
    assert "Created tax class STD" in ok.output
    tc = db.execute(select(TaxClass).where(TaxClass.code == "STD")).scalar_one()
    assert tc.name == "Standard"
    rate = db.execute(select(TaxRate).where(TaxRate.tax_class_id == tc.id)).scalar_one()
    assert rate.rate_bp == 1500
    actions = {
        (a.action, a.source)
        for a in db.scalars(select(AuditLog).where(AuditLog.entity_type == "tax_class"))
    }
    assert actions == {("tax_class.created", "cli"), ("tax_rate.scheduled", "cli")}

    dup = runner.invoke(app, args)
    assert dup.exit_code == 1 and "tax_class_exists" in dup.output
    assert "Traceback" not in dup.output


@pytest.mark.parametrize("rate", ["abc", "101", "-1", "7.255", "1,000"])
def test_create_tax_class_cli_rejects_bad_rate(db, clock, settings, monkeypatch, rate):
    from factories import make_store
    from sqlalchemy import func, select

    from supermarket.pricing.models import TaxClass

    _shared_session(db, monkeypatch)
    _cli_env(settings, monkeypatch)
    make_store(db, clock)
    result = CliRunner().invoke(
        app, ["create-tax-class", "--code", "BAD", "--name", "Bad", "--rate", rate]
    )
    assert result.exit_code == 1 and "invalid_rate" in result.output
    assert "Traceback" not in result.output
    assert db.scalar(select(func.count()).select_from(TaxClass)) == 0


@pytest.mark.parametrize(
    "code,name", [("", "Name"), ("   ", "Name"), ("X" * 41, "Name"), ("C", "")]
)
def test_create_tax_class_cli_rejects_bad_code_or_name(settings, monkeypatch, code, name):
    _cli_env(settings, monkeypatch)
    result = CliRunner().invoke(
        app, ["create-tax-class", "--code", code, "--name", name, "--rate", "15"]
    )
    assert result.exit_code == 1 and "invalid_request" in result.output


# ---- I3: the api service runs without the owner URL -------------------------------------


def test_settings_load_without_owner_url(monkeypatch):
    from supermarket.core.settings import OwnerDatabaseUrlMissing, Settings

    monkeypatch.delenv("SUPERMARKET_OWNER_DATABASE_URL", raising=False)
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", "postgresql+psycopg://sm_app@127.0.0.1:1/x")
    s = Settings()
    assert s.owner_database_url is None
    with pytest.raises(OwnerDatabaseUrlMissing, match="SUPERMARKET_OWNER_DATABASE_URL"):
        _ = s.owner_url


def test_app_and_health_work_without_owner_url(settings):
    from fastapi.testclient import TestClient

    from supermarket.app import create_app

    app_only = settings.model_copy(update={"owner_database_url": None})
    r = TestClient(create_app(app_only)).get("/api/health")
    assert r.status_code == 200 and r.json() == {"status": "ok", "database": "ok"}


@pytest.mark.parametrize(
    "args", [["migrate"], ["backup"], ["restore-check"], ["worker"], ["ensure-partitions"]]
)
def test_commands_needing_the_owner_fail_clearly_without_it(settings, monkeypatch, args):
    monkeypatch.delenv("SUPERMARKET_OWNER_DATABASE_URL", raising=False)
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", settings.database_url)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    assert "owner_url_missing" in result.output
    assert "SUPERMARKET_OWNER_DATABASE_URL is not set" in result.output
    assert "Traceback" not in result.output


def test_backup_job_without_owner_url_fails_with_the_reason(tmp_path, settings):
    import pyrage

    from supermarket.core.clock import SystemClock
    from supermarket.ops import jobs

    recipient = str(pyrage.x25519.Identity.generate().to_public())
    s = settings.model_copy(
        update={"owner_database_url": None, "backup_dir": tmp_path, "backup_recipient": recipient}
    )
    with pytest.raises(RuntimeError, match="SUPERMARKET_OWNER_DATABASE_URL is not set"):
        jobs.job_backup(s, SystemClock())
