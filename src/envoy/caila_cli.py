import sqlite3
import sys
from time import monotonic, sleep

import typer

from envoy.background_process import BackgroundProcess

caila_app = typer.Typer(help="Run Caila and export its traffic.", no_args_is_help=True)
CAILA_PROCESS = BackgroundProcess("caila")
_SHUTDOWN_TIMEOUT = 80


def start_caila(*, restarting: bool = False) -> int | None:
    from envoy.caila_service import caila_ready

    with CAILA_PROCESS.lifecycle():
        if restarting:
            if CAILA_PROCESS.state() is None and caila_ready():
                raise ValueError("Caila is managed externally.")
            CAILA_PROCESS.stop(timeout=_SHUTDOWN_TIMEOUT)
        if caila_ready():
            return None

        from envoy.app.settings import CailaSettings

        key = CailaSettings().caila_api_key
        if key is None or not key.get_secret_value():
            raise ValueError("ENVOY_CAILA_API_KEY is required. Run envoy init bot.")

        pid = CAILA_PROCESS.start([sys.executable, "-u", "-m", "envoy", "caila", "serve"])
        deadline = monotonic() + 10
        while monotonic() < deadline:
            if caila_ready():
                return pid
            if CAILA_PROCESS.state() is None:
                break
            sleep(0.05)
        if pid is not None:
            CAILA_PROCESS.stop()
        raise OSError("Caila failed to start. See envoy logs caila.")


def stop_caila() -> bool:
    from envoy.caila_service import caila_ready

    with CAILA_PROCESS.lifecycle():
        if CAILA_PROCESS.state() is None and caila_ready():
            return False
        CAILA_PROCESS.stop(timeout=_SHUTDOWN_TIMEOUT)
        return True


def caila_status() -> str:
    from envoy.caila_service import caila_ready

    if caila_ready():
        return "running"
    if CAILA_PROCESS.state() is not None:
        return "starting or unavailable"
    return "stopped"


@caila_app.command("serve")
def serve() -> None:
    """Run the Caila service in the foreground."""
    from envoy.caila_service import serve_caila

    try:
        serve_caila()
    except (OSError, sqlite3.Error, ValueError) as exc:
        typer.echo(f"Caila startup failed. {exc}", err=True)
        raise typer.Exit(1) from None


@caila_app.command("export")
def export() -> None:
    """Export recorded Caila requests and responses as JSON Lines."""
    from envoy.caila_service import CAILA_TRAFFIC

    try:
        for record in CAILA_TRAFFIC.export():
            typer.echo(record)
    except (OSError, sqlite3.Error) as exc:
        typer.echo(f"Caila export failed. {exc}", err=True)
        raise typer.Exit(1) from None
