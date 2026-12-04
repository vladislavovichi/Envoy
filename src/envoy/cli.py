import asyncio
from importlib.metadata import version
from typing import TYPE_CHECKING, Annotated

import typer

if TYPE_CHECKING:
    from envoy.app.settings import Settings

app = typer.Typer(
    help="Configure and run Envoy.", no_args_is_help=True, pretty_exceptions_show_locals=False
)
init_app = typer.Typer(help="Prepare Envoy for deployment.", no_args_is_help=True)
app.add_typer(init_app, name="init")


def show_version(value: bool) -> None:
    if value:
        typer.echo(version("envoy"))
        raise typer.Exit()


@app.callback()
def options(
    version_option: Annotated[
        bool,
        typer.Option("--version", callback=show_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    pass


async def run_application(settings: Settings) -> None:
    from envoy.app.bootstrap import build_application

    application = build_application(settings)
    try:
        await application.runtime.run()
    finally:
        await application.close()


@init_app.command("bot")
def init_bot(
    owner_id: Annotated[int | None, typer.Option(min=1, help="Telegram ID of the owner.")] = None,
    miniapp_url: Annotated[
        str | None, typer.Option(help="Public HTTPS URL for the Mini App.")
    ] = None,
    no_input: Annotated[bool, typer.Option(help="Prepare files without prompting.")] = False,
    replace_invalid_keys: Annotated[
        bool, typer.Option(help="Replace malformed local signing and master keys.")
    ] = False,
) -> None:
    """Prepare envoy.toml and .env for deployment."""
    from envoy.setup import initialize_bot

    try:
        initialize_bot(owner_id, miniapp_url, no_input, replace_invalid_keys)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@init_app.command("db")
def init_db(
    no_input: Annotated[
        bool, typer.Option(help="Use the configured URL without prompting.")
    ] = False,
) -> None:
    """Create the PostgreSQL database if needed and apply migrations."""
    from sqlalchemy.exc import SQLAlchemyError

    from envoy.setup import initialize_database

    try:
        initialize_database(no_input)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    except (OSError, SQLAlchemyError) as exc:
        typer.echo(f"PostgreSQL initialization failed ({type(exc).__name__}).", err=True)
        raise typer.Exit(1) from None
    typer.echo("PostgreSQL schema is up to date.")


@app.command()
def run(
    migrate_first: Annotated[
        bool, typer.Option("--migrate", help="Upgrade the PostgreSQL schema before starting.")
    ] = False,
) -> None:
    """Start the Envoy agent."""
    from envoy.app.settings import Settings

    try:
        settings = Settings()
    except ValueError as exc:
        raise typer.BadParameter(f"{exc}\nSee envoy init --help for setup commands.") from None
    if settings.caila_api_key is None:
        raise typer.BadParameter("ENVOY_CAILA_API_KEY is required. Run envoy init bot.")
    if migrate_first and settings.journal_store == "postgres":
        migrate()
    asyncio.run(run_application(settings))


@app.command()
def migrate(
    sql: Annotated[bool, typer.Option(help="Print migration SQL without connecting.")] = False,
) -> None:
    """Upgrade PostgreSQL to the latest schema."""
    from alembic import command
    from sqlalchemy.exc import SQLAlchemyError

    from envoy.persistence.migrations import migration_config

    try:
        command.upgrade(migration_config(), "head", sql=sql)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    except (OSError, SQLAlchemyError) as exc:
        typer.echo(f"PostgreSQL migration failed ({type(exc).__name__}).", err=True)
        raise typer.Exit(1) from None
    if not sql:
        typer.echo("PostgreSQL schema is up to date.")
