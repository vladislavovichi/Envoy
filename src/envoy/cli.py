import asyncio
from importlib.metadata import version
from typing import Annotated

import typer

app = typer.Typer(help="Run Envoy and manage its database.", no_args_is_help=True)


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


async def run_application() -> None:
    from envoy.app.bootstrap import build_application
    from envoy.app.settings import Settings

    application = build_application(Settings())
    try:
        await application.runtime.run()
    finally:
        await application.close()


@app.command()
def run() -> None:
    """Start the Envoy agent."""
    asyncio.run(run_application())


@app.command()
def migrate(
    sql: Annotated[bool, typer.Option(help="Print migration SQL without connecting.")] = False,
) -> None:
    """Upgrade PostgreSQL to the latest schema."""
    from alembic import command

    from envoy.persistence.migrations import migration_config

    command.upgrade(migration_config(), "head", sql=sql)
