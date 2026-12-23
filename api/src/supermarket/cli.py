import json
import os
from pathlib import Path
from typing import Annotated

import pyrage
import typer
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from supermarket.auth.service import bootstrap, create_user
from supermarket.core.clock import SystemClock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import make_engine
from supermarket.core.errors import DomainError
from supermarket.core.settings import OwnerDatabaseUrlMissing, Settings
from supermarket.customers.loyalty import verify_points_ledger
from supermarket.ops.backup import run_backup
from supermarket.ops.jobs import job_partitions, run_job_detail
from supermarket.ops.restore_check import latest_backup, run_restore_check
from supermarket.ops.retention import MANIFEST_SUFFIX
from supermarket.ops.worker import build_scheduler, run_worker
from supermarket.pricing.tax_service import create_tax_class
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stores.models import Store

app = typer.Typer(
    no_args_is_help=True, pretty_exceptions_show_locals=False, help="Supermarket management system"
)

API_DIR = Path(__file__).resolve().parents[2]


@app.callback()
def main() -> None:
    """Supermarket management system."""


def _owner_settings() -> Settings:
    """Settings for a command that needs the owner role; a clear error if it is missing."""
    settings = Settings()  # type: ignore[call-arg]
    try:
        _ = settings.owner_url
    except OwnerDatabaseUrlMissing as exc:
        typer.echo(f"Error [owner_url_missing]: {exc}", err=True)
        raise typer.Exit(1) from exc
    return settings


@app.command()
def migrate() -> None:
    """Apply database migrations (runs as the owner role)."""
    settings = _owner_settings()
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.attributes["url"] = settings.owner_url
    command.upgrade(cfg, "head")
    typer.echo("Database is up to date.")


@app.command()
def init(
    store_code: str = typer.Option(..., "--store-code"),
    store_name: str = typer.Option(..., "--store-name"),
    timezone: str = typer.Option(..., "--timezone"),
    currency: str = typer.Option(..., "--currency", help="ISO 4217 code, e.g. USD"),
    exponent: int = typer.Option(..., "--exponent", help="Minor-unit digits (0-3)"),
    prices_include_tax: bool = typer.Option(..., "--prices-include-tax/--prices-exclude-tax"),
    locale: str = typer.Option("en", "--locale"),
    admin_username: str = typer.Option(..., "--admin-username"),
    admin_display_name: str = typer.Option(..., "--admin-display-name"),
) -> None:
    """Create the first store and its administrator."""
    admin_password = os.environ.get("SUPERMARKET_INIT_ADMIN_PASSWORD") or typer.prompt(
        "Admin password", hide_input=True, confirmation_prompt=True
    )
    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings.database_url)
    ctx_actor = Actor(None, "cli:init", "cli")
    try:
        with Session(engine) as session:
            ctx = Ctx(session=session, clock=SystemClock(), actor=ctx_actor, store_id=None)
            try:
                store, admin = bootstrap(
                    ctx,
                    store={
                        "code": store_code,
                        "name": store_name,
                        "timezone": timezone,
                        "currency_code": currency.upper(),
                        "currency_exponent": exponent,
                        "prices_include_tax": prices_include_tax,
                        "default_locale": locale,
                    },
                    admin_username=admin_username,
                    admin_display_name=admin_display_name,
                    admin_password=admin_password,
                )
            except DomainError as exc:
                session.rollback()
                typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
                raise typer.Exit(1) from exc
            session.commit()
            typer.echo(f"Created store {store.code} ({store.name}).")
            typer.echo(f"Created administrator {admin.username}.")
    finally:
        engine.dispose()


@app.command("create-user")
def create_user_command(
    username: str = typer.Option(..., "--username"),
    display_name: str = typer.Option(..., "--display-name"),
    role: str = typer.Option(..., "--role"),
) -> None:
    """Create a user in the store (password from SUPERMARKET_NEW_USER_PASSWORD or a prompt)."""
    password = os.environ.get("SUPERMARKET_NEW_USER_PASSWORD") or typer.prompt(
        "Password", hide_input=True, confirmation_prompt=True
    )
    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings.database_url)
    try:
        with Session(engine) as session:
            store = session.execute(select(Store).limit(1)).scalar_one_or_none()
            if store is None:
                typer.echo("Error [not_initialised]: run `init` first", err=True)
                raise typer.Exit(1)
            ctx = Ctx(
                session=session,
                clock=SystemClock(),
                actor=Actor(None, "cli:create-user", "cli"),
                store_id=store.id,
            )
            try:
                user = create_user(
                    ctx,
                    username=username,
                    display_name=display_name,
                    password=password,
                    role_code=role,
                )
            except DomainError as exc:
                session.rollback()
                typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
                raise typer.Exit(1) from exc
            session.commit()
            typer.echo(f"Created user {user.username} ({user.role_code}).")
    finally:
        engine.dispose()


@app.command("create-tax-class")
def create_tax_class_command(
    code: str = typer.Option(..., "--code", help="Short code used in imports, e.g. STD"),
    name: str = typer.Option(..., "--name", help="Display name, e.g. Standard"),
    rate: str = typer.Option(..., "--rate", help="Percentage as a decimal, e.g. 15 or 7.5"),
) -> None:
    """Create a tax class with its current rate (run after `init`)."""
    code, name = code.strip(), name.strip()
    if not 1 <= len(code) <= 40 or not 1 <= len(name) <= 200:
        typer.echo("Error [invalid_request]: code needs 1-40 characters, name 1-200", err=True)
        raise typer.Exit(1)
    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings.database_url)
    try:
        with Session(engine) as session:
            store = session.execute(select(Store).limit(1)).scalar_one_or_none()
            if store is None:
                typer.echo("Error [not_initialised]: run `init` first", err=True)
                raise typer.Exit(1)
            ctx = Ctx(
                session=session,
                clock=SystemClock(),
                actor=Actor(None, "cli:create-tax-class", "cli"),
                store_id=store.id,
            )
            try:
                tax_class = create_tax_class(ctx, code=code, name=name, rate_percent=rate)
            except DomainError as exc:
                session.rollback()
                typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
                raise typer.Exit(1) from exc
            session.commit()
            typer.echo(f"Created tax class {tax_class.code} ({tax_class.name}) at {rate.strip()}%.")
    finally:
        engine.dispose()


@app.command("openapi")
def openapi_command() -> None:
    """Print the API's OpenAPI document as JSON (needs no database or environment)."""
    from supermarket.app import create_app

    # Placeholder URLs: the engine is lazy, so nothing ever connects.
    settings = Settings(
        database_url="postgresql+psycopg://placeholder@127.0.0.1:1/placeholder",
        owner_database_url="postgresql+psycopg://placeholder@127.0.0.1:1/placeholder",
    )
    typer.echo(json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True))


@app.command("verify-ledger")
def verify_ledger_command() -> None:
    """Check every stock balance against the sum of its movements, every batch against its
    entries and the stock, and every points balance against the sum of its entries (exit 1 on
    mismatch)."""
    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            mismatches = verify_ledger(conn)
            points = verify_points_ledger(conn)
    finally:
        engine.dispose()
    if not mismatches and not points:
        typer.echo("Ledger OK: every balance matches its movements.")
        return
    for m in mismatches:
        where = f"store={m.store_id} product={m.product_id}"
        if m.kind == "balance":
            typer.echo(f"MISMATCH {where} balance={m.balance} ledger_sum={m.ledger_sum}")
        elif m.kind == "batch":
            typer.echo(
                f"BATCH MISMATCH {where} batch={m.batch_id} remaining={m.balance} "
                f"entries_sum={m.ledger_sum}"
            )
        else:
            typer.echo(f"BATCHES OVER STOCK {where} balance={m.balance} in_batches={m.ledger_sum}")
    for p in points:
        typer.echo(
            f"POINTS MISMATCH customer={p.customer_id} balance={p.balance} "
            f"ledger_sum={p.ledger_sum}"
        )
    raise typer.Exit(1)


@app.command("backup")
def backup_command() -> None:
    """Take an encrypted backup, copy it offsite if configured, and prune old ones."""
    settings = _owner_settings()
    try:
        result = run_backup(settings, now=SystemClock().now())
    except Exception as exc:
        typer.echo(f"Backup failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Backup written: {result.path.name}")


@app.command("restore-check")
def restore_check_command(
    file: Annotated[
        Path | None, typer.Option("--file", help="Backup to check (default: latest)")
    ] = None,
) -> None:
    """Restore a backup into a scratch database and compare it with its manifest."""
    settings = _owner_settings()
    try:
        if file is None:
            path, manifest = latest_backup(settings)
        else:
            path = file
            manifest = json.loads(path.with_name(path.name + MANIFEST_SUFFIX).read_text())
    except (OSError, ValueError) as exc:
        typer.echo(f"Restore check failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    result = run_restore_check(settings, path, manifest)
    if result.ok:
        typer.echo(f"Restore check OK: {result.backup}")
        return
    typer.echo(f"Restore check FAILED: {result.backup}", err=True)
    for problem in result.problems:
        typer.echo(f"  - {problem}", err=True)
    raise typer.Exit(1)


@app.command("gen-backup-key")
def gen_backup_key(
    out: Annotated[Path, typer.Argument(help="Where to write the age identity")],
) -> None:
    """Create an age identity at OUT (mode 0600, never overwritten); print the public key."""
    identity = pyrage.x25519.Identity.generate()
    recipient = str(identity.to_public())
    content = (
        f"# created: {SystemClock().now().isoformat()}\n# public key: {recipient}\n{identity}\n"
    )
    try:
        # Created private from the first byte: O_EXCL refuses to overwrite an existing key.
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        typer.echo(f"Error: {out} already exists; refusing to overwrite it", err=True)
        raise typer.Exit(1) from exc
    with os.fdopen(fd, "w") as f:
        f.write(content)
    typer.echo(f"Identity written to {out} (keep it secret; it decrypts every backup).")
    typer.echo(f"Public recipient (set SUPERMARKET_BACKUP_RECIPIENT): {recipient}")


@app.command("worker")
def worker_command() -> None:
    """Run the scheduled jobs (backups, partitions, checks) until stopped."""
    settings = _owner_settings()
    run_worker(build_scheduler(settings, SystemClock()))


@app.command("ensure-partitions")
def ensure_partitions_command() -> None:
    """Create the monthly partitions through 3 months ahead (exit 1 on failure)."""
    settings = _owner_settings()
    engine = make_engine(settings.owner_url)
    try:
        ok, detail = run_job_detail(
            engine,
            SystemClock(),
            "partitions",
            lambda: job_partitions(engine, SystemClock()),
            secrets=[
                p
                for u in (settings.database_url, settings.owner_url)
                if (p := make_url(u).password)
            ],
        )
    finally:
        engine.dispose()
    if not ok:
        typer.echo(f"Ensure partitions failed: {detail.get('error')}", err=True)
        raise typer.Exit(1)
    created = [n for names in detail["created"].values() for n in names]
    typer.echo(f"Partitions OK ({len(created)} created).")
