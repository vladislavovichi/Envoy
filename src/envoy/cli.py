import asyncio
from importlib.metadata import version
from typing import TYPE_CHECKING, Annotated

import typer

if TYPE_CHECKING:
    from envoy.app.settings import Settings

app = typer.Typer(
    help="Configure and run Envoy.", no_args_is_help=True, pretty_exceptions_show_locals=False
)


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


@app.command()
def init(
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
    from envoy.setup import initialize

    try:
        initialize(owner_id, miniapp_url, no_input, replace_invalid_keys)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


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
        raise typer.BadParameter(f"{exc}\nRun envoy init to configure this directory.") from None
    if settings.caila_api_key is None:
        raise typer.BadParameter("ENVOY_CAILA_API_KEY is required. Run envoy init.")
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
