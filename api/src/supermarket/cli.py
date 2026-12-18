import os
from pathlib import Path

import typer
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.auth.service import bootstrap, create_user
from supermarket.core.clock import SystemClock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import make_engine
from supermarket.core.errors import DomainError
from supermarket.core.settings import Settings
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stores.models import Store

app = typer.Typer(
    no_args_is_help=True, pretty_exceptions_show_locals=False, help="Supermarket management system"
)

API_DIR = Path(__file__).resolve().parents[2]


@app.callback()
def main() -> None:
    """Supermarket management system."""


@app.command()
def migrate() -> None:
    """Apply database migrations (runs as the owner role)."""
    settings = Settings()  # type: ignore[call-arg]
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.attributes["url"] = settings.owner_database_url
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


@app.command("verify-ledger")
def verify_ledger_command() -> None:
    """Check every stock balance against the sum of its movements (exit 1 on mismatch)."""
    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            mismatches = verify_ledger(conn)
    finally:
        engine.dispose()
    if not mismatches:
        typer.echo("Ledger OK: every balance matches its movements.")
        return
    for m in mismatches:
        typer.echo(
            f"MISMATCH store={m.store_id} product={m.product_id} "
            f"balance={m.balance} ledger_sum={m.ledger_sum}"
        )
    raise typer.Exit(1)
