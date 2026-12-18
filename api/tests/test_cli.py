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
