from pathlib import Path

import typer
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from supermarket.auth.service import bootstrap
from supermarket.core.clock import SystemClock
from supermarket.core.context import Actor, Ctx
from supermarket.core.db import make_engine
from supermarket.core.errors import DomainError
from supermarket.core.settings import Settings

app = typer.Typer(no_args_is_help=True, help="Supermarket management system")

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
    admin_password: str | None = typer.Option(
        None, "--admin-password", envvar="SUPERMARKET_INIT_ADMIN_PASSWORD", hidden=True
    ),
) -> None:
    """Create the first store and its administrator."""
    if admin_password is None:
        admin_password = typer.prompt("Admin password", hide_input=True, confirmation_prompt=True)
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
