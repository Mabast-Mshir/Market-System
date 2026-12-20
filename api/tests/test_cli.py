import os
import subprocess
import sys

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


def test_openapi_prints_schema_without_database_or_environment(monkeypatch):
    for name in ("SUPERMARKET_DATABASE_URL", "SUPERMARKET_OWNER_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    result = CliRunner().invoke(app, ["openapi"])
    assert result.exit_code == 0, result.output
    import json

    doc = json.loads(result.output)
    assert "/api/auth/login" in doc["paths"]
