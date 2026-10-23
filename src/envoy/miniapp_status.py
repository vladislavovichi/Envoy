import asyncio
import tomllib
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

import typer

from envoy.app.settings import MiniAppConfig, Settings
from envoy.bot_process import bot_state


def _configured_miniapp() -> MiniAppConfig:
    try:
        with Path("envoy.toml").open("rb") as file:
            return MiniAppConfig.model_validate(tomllib.load(file))
    except FileNotFoundError:
        return MiniAppConfig()


def _probe(host: str, port: int) -> str:
    probe_host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host)
    connection = HTTPConnection(probe_host, port, timeout=2)
    try:
        connection.request("HEAD", "/app/")
        return f"HTTP {connection.getresponse().status}"
    except OSError, HTTPException, ValueError:
        return "unreachable"
    finally:
        connection.close()


def _https_url(value: str) -> bool:
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    return (
        url.scheme == "https"
        and bool(url.hostname)
        and url.username is None
        and (port is None or port > 0)
        and not any(character.isspace() for character in value)
    )


async def _telegram_menu_url(settings: Settings) -> str | None:
    from aiogram.utils.token import TokenValidationError

    from envoy.telegram.adapter import AiogramAdapter
    from envoy.telegram.outbound import RetryAfter, TransientSendError
    from envoy.telegram.ports import SendRejected

    if settings.bot_token is None:
        raise ValueError("Set ENVOY_BOT_TOKEN to check the Telegram menu button.")
    try:
        adapter = AiogramAdapter(settings.bot_token.get_secret_value(), settings.telegram_api_base)
        try:
            async with asyncio.timeout(5):
                button = await adapter.call_raw("getChatMenuButton")
        finally:
            await adapter.close()
    except RetryAfter, SendRejected, TimeoutError, TokenValidationError, TransientSendError:
        raise ValueError("Could not read the Telegram menu button.") from None
    if button.get("type") == "web_app":
        return str(button["web_app"]["url"])
    return None


def show_miniapp_status(*, telegram: bool = False) -> None:
    configured = _configured_miniapp()
    running = bot_state()
    active = running.miniapp_config if running is not None else None
    address = active or configured
    host, port = address.miniapp_host, address.miniapp_port
    if port is None:
        typer.echo("Mini App: no local port configured.")
    else:
        authority = f"[{host}]" if ":" in host else host or "0.0.0.0"
        if running is not None and running.miniapp is False:
            local = "disabled in the running bot"
        else:
            local = _probe(host, port)
        typer.echo(f"Mini App: http://{authority}:{port}/app/ ({local})")

    public = configured.miniapp_url
    typer.echo(f"Configured public URL: {public or 'unset'}")
    if active is not None:
        typer.echo(f"Bot link: {active.miniapp_url or 'unset'}")
        if public != active.miniapp_url or (host, port) != (
            configured.miniapp_host,
            configured.miniapp_port,
        ):
            typer.echo("Settings changed. Run envoy restart miniapp to apply them.")
    elif running is not None:
        typer.echo("Bot link: unavailable for this process. Run envoy restart miniapp.")
    if public is not None:
        typer.echo(
            "Public URL format: HTTPS URL."
            if _https_url(public)
            else "Public URL format: expected an HTTPS URL."
        )

    if telegram:
        menu = asyncio.run(_telegram_menu_url(Settings()))
        typer.echo(f"Telegram menu URL: {menu or 'unset'}")
        expected = active.miniapp_url if active is not None else public
        if menu is not None and expected is not None:
            typer.echo(
                "Telegram menu URL matches the bot link."
                if menu == expected
                else "Telegram menu URL differs from the bot link."
            )
