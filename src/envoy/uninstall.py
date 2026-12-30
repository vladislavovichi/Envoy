import shutil
import subprocess
import sys
import tomllib
from fcntl import LOCK_EX, LOCK_NB, flock
from io import StringIO
from pathlib import Path
from stat import S_IMODE
from typing import Annotated

import typer
from dotenv.parser import parse_stream

from envoy.setup import existing_text, write_file

CONFIG = Path("envoy.toml")
ENV = Path(".env")
STATE = Path(".envoy")
LOCK = Path(".envoy-update.lock")
TELEGRAM = Path("envoy.telegram.toml")


def check_installation() -> None:
    if Path.cwd() in (Path.home(), Path("/")) or Path(".git").exists():
        raise ValueError("Use a dedicated deployment directory, outside a source checkout.")
    for path in (CONFIG, TELEGRAM, ENV, STATE, LOCK):
        if path.is_symlink() or (
            path.exists() and not (path.is_dir() if path == STATE else path.is_file())
        ):
            raise ValueError(f"Unsafe deployment path: {path}")
    if not CONFIG.is_file() or "telegram_transport" not in tomllib.loads(existing_text(CONFIG)):
        raise ValueError("Run from the deployment directory containing Envoy's envoy.toml.")
    for path in STATE.rglob("*"):
        if path.is_symlink() or path.is_mount():
            raise ValueError(f"Refusing to remove a linked or mounted path: {path}")
    if STATE.is_mount():
        raise ValueError("Refusing to remove mounted .envoy.")


def check_tool() -> None:
    directory = subprocess.run(
        ["uv", "tool", "dir"], check=True, capture_output=True, text=True
    ).stdout.strip()
    tool = Path(directory) / "envoy"
    if (
        not directory
        or tool.resolve() != Path(sys.prefix).resolve()
        or not (tool / "uv-receipt.toml").is_file()
    ):
        raise ValueError("This CLI is not the active uv tool installation of Envoy.")


def shared_environment(content: str) -> str:
    remaining = []
    for binding in parse_stream(StringIO(content)):
        if binding.error:
            raise ValueError("Cannot safely parse .env. Fix it before removing Envoy.")
        if not (binding.key or "").startswith("ENVOY_"):
            remaining.append(binding.original.string)
    return "".join(remaining)


def shutdown(purge: bool) -> None:
    from envoy.bot_process import bot_lifecycle, stop_bot
    from envoy.caila_cli import stop_caila
    from envoy.observability.local_logs import LocalLogs
    from envoy.persistence.local_postgres import LocalPostgres
    from envoy.persistence.local_redis import LocalRedis

    root = Path.cwd()
    with bot_lifecycle():
        stop_bot()
        if not stop_caila():
            raise ValueError("Stop externally managed Caila first.")
        # Compose identifies each project by directory. No database credentials
        # are needed for stop/down, even if the configuration has changed.
        postgres = LocalPostgres(root, "unused")
        redis = LocalRedis(root, "unused")
        postgres.stop(volumes=purge)
        if purge:
            redis.remove()
        else:
            redis.stop()
        logs = LocalLogs(root)
        for grafana in (True, False):
            logs.stop(volumes=purge, grafana=grafana)


def uninstall(
    purge: Annotated[
        bool, typer.Option("--all", "-all", help="Delete local volumes, state and configuration.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview without changing anything.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Stop this deployment and uninstall the current user's Envoy uv tool."""
    try:
        check_installation()
        check_tool()
        original = existing_text(ENV) if purge else ""
        remaining = shared_environment(original)
        typer.echo(f"Stop bot, Caila, PostgreSQL, Redis and monitoring in {Path.cwd()}.")
        if purge:
            typer.echo(
                "Delete this deployment's Docker volumes, .envoy/, envoy.toml, "
                "envoy.telegram.toml and .envoy-update.lock."
            )
            typer.echo("Remove ENVOY_ variables from .env and delete it if empty.")
        else:
            typer.echo("Keep local data, volumes and configuration.")
        typer.echo("Uninstall the Envoy CLI shared by all deployments of this user.")
        if dry_run:
            return
        if not yes:
            typer.confirm("Proceed?", default=False, abort=True)
        with LOCK.open("a") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            check_installation()
            if purge and existing_text(ENV) != original:
                raise ValueError(".env changed before shutdown. Retry uninstall.")
            shutdown(purge)
            if purge:
                if existing_text(ENV) != original:
                    raise ValueError(".env changed during shutdown. Retry uninstall.")
                if remaining.strip():
                    if original != remaining:
                        write_file(ENV, remaining, S_IMODE(ENV.stat().st_mode))
                else:
                    ENV.unlink(missing_ok=True)
                if STATE.exists():
                    shutil.rmtree(STATE)
                TELEGRAM.unlink(missing_ok=True)
            subprocess.run(["uv", "tool", "uninstall", "envoy"], check=True)
            if purge:
                CONFIG.unlink()
                LOCK.unlink()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        typer.echo(f"Envoy uninstall failed. {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo("Envoy uninstalled.")
