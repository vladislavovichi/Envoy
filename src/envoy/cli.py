import asyncio
import signal
from enum import StrEnum
from functools import partial
from importlib.metadata import version
from pathlib import Path
from shutil import copyfileobj
from typing import TYPE_CHECKING, Annotated

import typer

from envoy.caila_cli import (
    CAILA_PROCESS,
    caila_app,
    caila_status,
    run_caila_foreground,
    start_caila,
    stop_caila,
)
from envoy.kube_cli import KUBE_CONTEXT, kube
from envoy.observability.local_logs import LocalLogs
from envoy.uninstall import uninstall

if TYPE_CHECKING:
    from envoy.app.settings import Settings

app = typer.Typer(
    help="Configure and run Envoy.", no_args_is_help=True, pretty_exceptions_show_locals=False
)
init_app = typer.Typer(help="Prepare Envoy for deployment.", no_args_is_help=True)
app.add_typer(init_app, name="init")
app.add_typer(caila_app, name="caila")
app.command(context_settings=KUBE_CONTEXT)(kube)
app.command()(uninstall)


class Service(StrEnum):
    ALL = "all"
    BOT = "bot"
    DB = "db"
    REDIS = "redis"
    MINIAPP = "miniapp"
    CAILA = "caila"
    GRAFANA = "grafana"


class StatusDetail(StrEnum):
    URL = "url"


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
    from envoy.caila_service import CAILA_SOCKET
    from envoy.local_docker import local_docker_snapshot

    application = build_application(
        settings,
        caila_socket=str(CAILA_SOCKET),
        local_docker=partial(local_docker_snapshot, Path.cwd().resolve()),
    )
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(application.runtime.run())

    def stop_runtime() -> None:
        task.cancel()

    loop.add_signal_handler(signal.SIGTERM, stop_runtime)
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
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
def init_db() -> None:
    """Start local PostgreSQL and apply migrations."""
    from sqlalchemy.exc import SQLAlchemyError

    from envoy.setup import configure_database

    try:
        configure_database(initialize=True)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    except (OSError, SQLAlchemyError) as exc:
        typer.echo(f"PostgreSQL initialization failed ({type(exc).__name__}).", err=True)
        raise typer.Exit(1) from None
    typer.echo("PostgreSQL schema is up to date.")


@init_app.command("redis")
def init_redis() -> None:
    """Start local Redis and save its connection URL."""
    from envoy.setup import configure_redis

    try:
        configure_redis(initialize=True)
    except (OSError, ValueError) as exc:
        typer.echo(f"Redis initialization failed. {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo("Local Redis is running.")


def run_foreground(migrate_first: bool, without_miniapp: bool) -> None:
    settings = load_settings()
    if migrate_first and settings.journal_store == "postgres":
        migrate()
    if without_miniapp:
        settings = settings.model_copy(update={"miniapp_port": None})
    try:
        start_caila()
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    asyncio.run(run_application(settings))


@app.command()
def up(
    service: Annotated[Service, typer.Argument()] = Service.ALL,
    migrate_first: Annotated[
        bool, typer.Option("--migrate", help="Upgrade the PostgreSQL schema before starting.")
    ] = False,
    foreground: Annotated[
        bool, typer.Option(help="Run the bot or Caila in the foreground.")
    ] = False,
    without_miniapp: Annotated[bool, typer.Option(hidden=True)] = False,
) -> None:
    """Start all configured services or a selected service."""
    if without_miniapp and (not foreground or service != Service.BOT):
        raise typer.BadParameter("--without-miniapp requires up bot --foreground.")
    if foreground:
        if service == Service.CAILA:
            if migrate_first:
                raise typer.BadParameter("--migrate applies to PostgreSQL and the bot.")
            run_caila_foreground()
            return
        if service != Service.BOT:
            raise typer.BadParameter("--foreground applies to up bot and up caila.")
        run_foreground(migrate_first, without_miniapp)
        return
    start_service(service, migrate_first)


@app.command()
def restart(
    service: Annotated[Service, typer.Argument()] = Service.ALL,
    migrate_first: Annotated[
        bool, typer.Option("--migrate", help="Upgrade the PostgreSQL schema before starting.")
    ] = False,
) -> None:
    """Restart all configured services or a selected service."""
    start_service(service, migrate_first, restarting=True)


def start_service(service: Service, migrate_first: bool, *, restarting: bool = False) -> None:
    if migrate_first and service in (Service.CAILA, Service.GRAFANA, Service.REDIS):
        raise typer.BadParameter("--migrate applies to PostgreSQL and the bot.")
    if service == Service.GRAFANA:
        from envoy.bot_process import bot_lifecycle

        try:
            with bot_lifecycle():
                LocalLogs(Path.cwd()).start_grafana(restarting=restarting)
        except (OSError, ValueError) as exc:
            typer.echo(f"Grafana startup failed. {exc}", err=True)
            raise typer.Exit(1) from None
        typer.echo("Grafana is running.")
        return
    if service == Service.CAILA:
        try:
            start_caila(restarting=restarting)
        except (OSError, ValueError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from None
        typer.echo("Caila is running.")
        return
    if service == Service.REDIS:
        from envoy.setup import configure_redis, configured_local_redis

        try:
            if configured_local_redis() is None:
                raise ValueError("No local Redis is configured. Run envoy init redis.")
            configure_redis(restart=restarting)
        except (OSError, ValueError) as exc:
            typer.echo(f"Redis operation failed. {exc}", err=True)
            raise typer.Exit(1) from None
        typer.echo("Local Redis is running.")
        return
    if service != Service.DB:
        run_background(load_settings(), migrate_first, service=service, restarting=restarting)
        return

    from envoy.setup import configure_database, configured_local_postgres

    try:
        if configured_local_postgres() is None:
            raise ValueError("No local PostgreSQL is configured. Run envoy init db.")
        configure_database(initialize=False, restart=restarting)
        if migrate_first:
            migrate()
    except (OSError, ValueError) as exc:
        typer.echo(f"PostgreSQL operation failed. {exc}", err=True)
        raise typer.Exit(1) from None


@app.command()
def stop(
    service: Annotated[Service, typer.Argument()] = Service.ALL,
    volumes: Annotated[
        bool, typer.Option("--volumes", "-v", help="Remove Docker volumes.")
    ] = False,
) -> None:
    """Stop all local services or a selected service."""
    from envoy.bot_process import bot_lifecycle, bot_state, stop_bot
    from envoy.setup import configured_local_postgres, configured_local_redis

    if volumes and service not in (Service.ALL, Service.DB, Service.GRAFANA):
        raise typer.BadParameter("--volumes applies to all, db, and grafana.")
    try:
        if service == Service.GRAFANA:
            with bot_lifecycle():
                LocalLogs(Path.cwd()).stop(grafana=True, volumes=volumes)
            typer.echo("Grafana is stopped.")
            return
        if service == Service.CAILA:
            if not stop_caila():
                raise ValueError("Caila is managed externally.")
            typer.echo("Caila is stopped.")
            return
        with bot_lifecycle():
            if service == Service.MINIAPP:
                running = bot_state()
                if running is not None and running.miniapp is not False:
                    settings = load_settings()
                    stop_bot()
                    launch_bot(settings, False, disable_miniapp=True)
                typer.echo("Mini App is stopped.")
                return

            if service == Service.REDIS:
                redis = configured_local_redis()
                if redis is None:
                    typer.echo("No local Redis is configured.")
                else:
                    redis.stop()
                    typer.echo("Local Redis is stopped.")
                return

            if service != Service.DB:
                stop_bot()
                typer.echo("Bot is stopped.")
            if service == Service.BOT:
                return
            if service == Service.ALL:
                typer.echo("Caila is stopped." if stop_caila() else "Caila is managed externally.")
            postgres = configured_local_postgres()
            if postgres is not None:
                postgres.stop(volumes=volumes)
                typer.echo("Local PostgreSQL is stopped.")
            elif service == Service.DB:
                typer.echo("No local PostgreSQL is configured.")
            if service == Service.ALL:
                redis = configured_local_redis()
                if redis is not None:
                    redis.stop()
                    typer.echo("Local Redis is stopped.")
                stop_monitoring(volumes=volumes)
    except (OSError, ValueError) as exc:
        typer.echo(f"Envoy shutdown failed. {exc}", err=True)
        raise typer.Exit(1) from None


def load_settings() -> Settings:
    from envoy.app.settings import Settings

    try:
        return Settings()
    except ValueError as exc:
        raise typer.BadParameter(f"{exc}\nSee envoy init --help for setup commands.") from None


def run_background(
    settings: Settings,
    migrate_first: bool,
    *,
    service: Service = Service.BOT,
    restarting: bool = False,
) -> None:
    from envoy.app.settings import DatabaseSettings
    from envoy.bot_process import bot_lifecycle, bot_state, stop_bot

    if service == Service.MINIAPP:
        from envoy.app.miniapp import miniapp_static_path

        if settings.miniapp_port is None or settings.bot_token is None:
            raise typer.BadParameter("Set miniapp_port in envoy.toml and ENVOY_BOT_TOKEN in .env.")
        static = miniapp_static_path(settings.miniapp_static)
        if not (static / "index.html").is_file() or not (static / "assets").is_dir():
            raise typer.BadParameter(
                f"Mini App files are missing in {static}. Build the frontend or set miniapp_static."
            )

    try:
        with bot_lifecycle():
            running = bot_state()
            all_services = service == Service.ALL
            enable_miniapp = service == Service.MINIAPP or (
                all_services
                and settings.miniapp_port is not None
                and settings.bot_token is not None
            )
            relaunch = restarting or (
                enable_miniapp and running is not None and running.miniapp is not True
            )
            if relaunch:
                stop_bot()
            if all_services:
                prepare_bot(settings, migrate_first, all_services=True, restarting=restarting)
                if running is not None and not relaunch and settings.journal_store == "postgres":
                    if DatabaseSettings().database_url != settings.database_url:
                        stop_bot()
            launch_bot(settings, migrate_first, prepare_dependencies=not all_services)
            start_monitoring(all_services=all_services, restarting=restarting)
    except (OSError, ValueError) as exc:
        action = "restart" if restarting else "startup"
        typer.echo(f"Envoy {action} failed. {exc}", err=True)
        raise typer.Exit(1) from None


def start_monitoring(*, all_services: bool, restarting: bool) -> None:
    logs = LocalLogs(Path.cwd())
    if all_services and restarting:
        stop_monitoring(volumes=False)
    try:
        if all_services and logs.grafana_configured:
            logs.start_grafana()
        else:
            logs.start()
    except (OSError, ValueError) as exc:
        typer.echo(f"Monitoring startup failed. {exc}", err=True)
        if all_services and logs.grafana_configured:
            raise typer.Exit(1) from None


def stop_monitoring(*, volumes: bool) -> None:
    logs = LocalLogs(Path.cwd())
    failed = False
    for service, grafana in (("Grafana", True), ("Log collection", False)):
        try:
            logs.stop(volumes=volumes, grafana=grafana)
        except (OSError, ValueError) as exc:
            typer.echo(f"{service} shutdown failed. {exc}", err=True)
            failed = True
    if volumes and failed:
        raise typer.Exit(1)


def prepare_bot(
    settings: Settings,
    migrate_first: bool,
    *,
    all_services: bool = False,
    restarting: bool = False,
) -> None:
    from envoy.setup import configure_database, configure_redis

    if all_services or settings.journal_store == "postgres":
        configure_database(initialize=False, restart=restarting)
        if migrate_first and settings.journal_store == "postgres":
            migrate()
    configure_redis(restart=all_services and restarting)
    if restarting:
        stop_caila()
    start_caila()


def launch_bot(
    settings: Settings,
    migrate_first: bool,
    *,
    disable_miniapp: bool = False,
    prepare_dependencies: bool = True,
) -> None:
    from envoy.app.settings import MiniAppConfig
    from envoy.bot_process import start_bot

    def prepare() -> None:
        prepare_bot(settings, migrate_first)

    miniapp = MiniAppConfig(
        miniapp_host=settings.miniapp_host,
        miniapp_port=settings.miniapp_port,
        miniapp_url=settings.miniapp_url,
    )
    pid = start_bot(
        prepare if prepare_dependencies else None,
        miniapp=miniapp,
        miniapp_enabled=not disable_miniapp
        and settings.miniapp_port is not None
        and settings.bot_token is not None,
        disable_miniapp=disable_miniapp,
    )
    if pid is None:
        typer.echo("Bot is already running or starting.")
    else:
        typer.echo(f"Bot started in the background (PID {pid}).")


@app.command()
def status(
    service: Annotated[Service, typer.Argument()] = Service.ALL,
    detail: Annotated[StatusDetail | None, typer.Argument()] = None,
    telegram: Annotated[
        bool, typer.Option(help="Read and compare the bot's default Telegram menu URL.")
    ] = False,
) -> None:
    """Show service status. Use 'status miniapp url' for URL diagnostics."""
    if service != Service.MINIAPP and (detail is not None or telegram):
        raise typer.BadParameter("URL diagnostics are available only for status miniapp.")

    try:
        if service == Service.REDIS:
            typer.echo(f"Redis: {redis_status()}")
            return
        if service == Service.CAILA:
            typer.echo(f"Caila: {caila_status()}")
            return
        if service == Service.GRAFANA:
            typer.echo(f"Grafana: {LocalLogs(Path.cwd()).grafana_status()}")
            return
        if service == Service.MINIAPP:
            from envoy.miniapp_status import show_miniapp_status

            show_miniapp_status(telegram=telegram)
            return
        if service != Service.DB:
            from envoy.bot_process import bot_status

            typer.echo(f"Bot: {bot_status()}")
        if service != Service.BOT:
            typer.echo(f"DB: {database_status()}")
        if service == Service.ALL:
            typer.echo(f"Redis: {redis_status()}")
            typer.echo(f"Caila: {caila_status()}")
            monitoring = LocalLogs(Path.cwd())
            if monitoring.grafana_configured:
                typer.echo(f"Grafana: {monitoring.grafana_status()}")
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None


def database_status() -> str:
    from envoy.app.settings import DatabaseSettings
    from envoy.setup import configured_local_postgres

    postgres = configured_local_postgres()
    if postgres is not None:
        return postgres.status()
    if DatabaseSettings().database_url is not None:
        return "external PostgreSQL"
    return "PostgreSQL is not configured"


def redis_status() -> str:
    from envoy.app.settings import RedisSettings
    from envoy.setup import configured_local_redis

    redis = configured_local_redis()
    if redis is not None:
        return redis.status()
    if RedisSettings().redis_url is not None:
        return "external Redis"
    return "Redis is not configured"


@app.command()
def logs(service: Annotated[Service, typer.Argument()] = Service.ALL) -> None:
    """Show logs from all configured services or a selected service."""
    if service == Service.ALL:
        services = [Service.BOT, Service.CAILA, Service.DB, Service.REDIS]
        if LocalLogs(Path.cwd()).grafana_configured:
            services.append(Service.GRAFANA)
        for selected in services:
            typer.echo(f"--- {selected} ---")
            show_logs(selected)
        return
    show_logs(service)


def show_logs(service: Service) -> None:
    from envoy.bot_process import BOT_LOG
    from envoy.setup import configured_local_postgres, configured_local_redis

    try:
        if service == Service.GRAFANA:
            typer.echo(LocalLogs(Path.cwd()).grafana_logs(), nl=False)
        elif service == Service.REDIS:
            redis = configured_local_redis()
            if redis is None:
                typer.echo("Redis logs are available only for local Redis.")
            else:
                typer.echo(redis.logs(), nl=False)
        elif service == Service.DB:
            postgres = configured_local_postgres()
            if postgres is None:
                typer.echo("DB logs are available only for local PostgreSQL.")
            else:
                typer.echo(postgres.logs(), nl=False)
        else:
            path = CAILA_PROCESS.log_file if service == Service.CAILA else BOT_LOG
            with path.open(encoding="utf-8", errors="replace") as log:
                copyfileobj(log, typer.get_text_stream("stdout"))
    except FileNotFoundError:
        typer.echo("No Caila logs yet." if service == Service.CAILA else "No bot logs yet.")
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None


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
