import asyncio
import json
import os
import tomllib
from pathlib import Path
from secrets import token_hex
from stat import S_IMODE
from tempfile import NamedTemporaryFile

import typer
from dotenv import dotenv_values, set_key
from pydantic import SecretStr
from pydantic_settings import DotEnvSettingsSource, EnvSettingsSource

from envoy.app.settings import (
    DEFAULT_CAILA_ENDPOINT,
    DEFAULT_CAILA_MODEL,
    DatabaseSettings,
    RedisSettings,
    Settings,
    configured_secrets,
)
from envoy.persistence.local_postgres import LocalPostgres
from envoy.persistence.local_redis import LocalRedis

DEPLOYMENT_DEFAULTS = {
    "journal_store": "postgres",
    "telegram_transport": "aiogram",
    "default_timezone": "Europe/Moscow",
    "owner_view": "widget",
    "caila_endpoint": DEFAULT_CAILA_ENDPOINT,
    "caila_model": DEFAULT_CAILA_MODEL,
    "miniapp_host": "127.0.0.1",
    "miniapp_port": 8080,
}


def existing_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def write_file(path: Path, content: str, mode: int, updates: dict[str, str] | None = None) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(content.encode("utf-8"))
        for name, value in (updates or {}).items():
            set_key(temporary, f"ENVOY_{name.upper()}", value)
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configured_local_postgres() -> LocalPostgres | None:
    if DatabaseSettings(_env_file=None).database_url is not None:
        return None
    directory = Path.cwd()
    password = dotenv_values(directory / ".env", interpolate=False).get(
        "ENVOY_LOCAL_POSTGRES_PASSWORD"
    )
    return LocalPostgres(directory, password) if password is not None else None


def configure_database(*, initialize: bool, restart: bool = False) -> None:
    from fcntl import LOCK_EX, flock

    from envoy.persistence.provision import prepare_database

    directory = Path.cwd()
    env_path = (directory / ".env").resolve()
    directory_fd = os.open(directory, os.O_RDONLY)
    try:
        flock(directory_fd, LOCK_EX)
        postgres = configured_local_postgres()
        if postgres is None:
            if not initialize:
                return
            external_url = DatabaseSettings().database_url
            if external_url is not None:
                asyncio.run(prepare_database(external_url.get_secret_value()))
                return
            password = token_hex(32)
            write_file(
                env_path, existing_text(env_path), 0o600, {"local_postgres_password": password}
            )
            postgres = LocalPostgres(directory, password)
        if restart:
            postgres.stop()
        typer.echo("Starting local PostgreSQL with Docker Compose...")
        url = postgres.start()
        if initialize:
            asyncio.run(prepare_database(url))
        if dotenv_values(env_path, interpolate=False).get("ENVOY_DATABASE_URL") != url:
            write_file(env_path, existing_text(env_path), 0o600, {"database_url": url})
    finally:
        os.close(directory_fd)


def configured_local_redis() -> LocalRedis | None:
    if RedisSettings(_env_file=None).redis_url is not None:
        return None
    directory = Path.cwd()
    password = dotenv_values(directory / ".env", interpolate=False).get(
        "ENVOY_LOCAL_REDIS_PASSWORD"
    )
    return LocalRedis(directory, password) if password else None


def configure_redis(*, initialize: bool = False, restart: bool = False) -> None:
    from fcntl import LOCK_EX, flock

    directory = Path.cwd()
    env_path = (directory / ".env").resolve()
    directory_fd = os.open(directory, os.O_RDONLY)
    try:
        flock(directory_fd, LOCK_EX)
        redis = configured_local_redis()
        if redis is None:
            if not initialize:
                return
            if RedisSettings().redis_url is not None:
                raise ValueError("Redis is managed externally.")
            password = token_hex(32)
            write_file(env_path, existing_text(env_path), 0o600, {"local_redis_password": password})
            redis = LocalRedis(directory, password)
        url = redis.start(restart=restart)
        if dotenv_values(env_path, interpolate=False).get("ENVOY_REDIS_URL") != url:
            write_file(env_path, existing_text(env_path), 0o600, {"redis_url": url})
    finally:
        os.close(directory_fd)


def initialize_bot(
    owner_id: int | None, miniapp_url: str | None, no_input: bool, replace_invalid_keys: bool
) -> None:
    config_path = Path("envoy.toml").resolve()
    env_path = Path(".env").resolve()
    content = existing_text(config_path)
    current = tomllib.loads(content)
    defaults = dict(DEPLOYMENT_DEFAULTS)
    if miniapp_url is not None:
        defaults["miniapp_url"] = miniapp_url
    settings = defaults | current
    if settings["telegram_transport"] == "aiogram" and "owner_ids" not in current:
        if not no_input:
            while owner_id is None or owner_id < 1:
                owner_id = typer.prompt("Telegram owner ID", type=int)
                if owner_id < 1:
                    typer.echo("Enter a positive Telegram ID.", err=True)
        if owner_id is not None:
            settings["owner_ids"] = [owner_id]

    dotenv = configured_secrets(Settings, DotEnvSettingsSource(Settings))
    environment = configured_secrets(Settings, EnvSettingsSource(Settings))
    secrets = dotenv | environment
    updates = {}
    pending = []
    for name in ("agent_key", "master_key"):
        if name not in secrets:
            updates[name] = token_hex(32)
            continue
        try:
            Settings.valid_key(SecretStr(secrets[name]))
        except ValueError:
            variable = f"ENVOY_{name.upper()}"
            if name in environment:
                message = f"Set a valid {variable} or unset it in the shell."
            elif replace_invalid_keys:
                updates[name] = token_hex(32)
                continue
            else:
                message = f"Fix {variable} in .env or run envoy init bot --replace-invalid-keys."
            if not no_input:
                raise ValueError(message) from None
            pending.append(message)

    required = {"caila_api_key": "Caila API key"}
    if settings["telegram_transport"] == "aiogram":
        required["bot_token"] = "Telegram bot token"
    for name, label in required.items():
        if name not in secrets:
            updates[name] = "" if no_input else typer.prompt(label, hide_input=True)
            if not updates[name]:
                pending.append(f"Set ENVOY_{name.upper()} in .env.")

    if not pending:
        validation_settings = settings | secrets | updates
        if "database_url" not in secrets and settings["journal_store"] == "postgres":
            validation_settings["journal_store"] = "memory"
        Settings.model_validate(validation_settings)

    env_content = existing_text(env_path)
    if updates or not env_path.exists():
        write_file(env_path, env_content, 0o600, updates)
    else:
        env_path.chmod(0o600)
    new_options = settings.keys() - current.keys()
    if new_options:
        lines = [
            f"{name} = {json.dumps(value, ensure_ascii=False)}\n"
            for name, value in settings.items()
            if name in new_options
        ]
        mode = S_IMODE(config_path.stat().st_mode) if config_path.exists() else 0o644
        write_file(config_path, "".join(lines) + content, mode)

    typer.echo("Configuration prepared in envoy.toml and .env.")
    for message in pending:
        typer.echo(message)
