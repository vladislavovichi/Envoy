import asyncio
import os
import socket
from collections.abc import AsyncIterator
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic

import aiohttp
from aiohttp import web

from envoy.app.settings import CailaSettings
from envoy.llm.caila import CAILA_ROUTE
from envoy.llm.caila_traffic import CailaTraffic

CAILA_SOCKET = Path(".envoy/caila/socket")
CAILA_TRAFFIC = CailaTraffic(Path(".envoy/caila.sqlite3"))


def create_caila_app(
    endpoint: str, api_key: str, traffic: CailaTraffic, *, timeout: float = 60
) -> web.Application:
    upstream_key = web.AppKey("upstream", aiohttp.ClientSession)

    async def upstream_session(app: web.Application) -> AsyncIterator[None]:
        async with aiohttp.ClientSession(
            headers={"Authorization": api_key},
            timeout=aiohttp.ClientTimeout(total=timeout),
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as client:
            app[upstream_key] = client
            yield

    async def complete(request: web.Request) -> web.Response:
        started = monotonic()
        payload = await request.read()
        exchange_id = await asyncio.to_thread(traffic.start, payload)
        status = None
        response = None
        error = None
        try:
            async with request.app[upstream_key].post(
                endpoint,
                data=payload,
                headers={"Content-Type": "application/json"},
                allow_redirects=False,
            ) as upstream:
                status = upstream.status
                response = await upstream.read()
        except TimeoutError:
            error = "timeout"
        except aiohttp.ClientError as exc:
            error = type(exc).__name__

        await asyncio.to_thread(
            traffic.finish,
            exchange_id,
            round((monotonic() - started) * 1000),
            status,
            response,
            error,
        )
        if error is not None:
            return web.Response(status=504 if error == "timeout" else 502)
        assert status is not None
        return web.Response(status=status, body=response)

    app = web.Application(client_max_size=0)
    app.cleanup_ctx.append(upstream_session)
    app.router.add_post(CAILA_ROUTE, complete)
    return app


def caila_ready() -> bool:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(0.25)
        try:
            client.connect(str(CAILA_SOCKET))
        except OSError:
            return False
    return True


def serve_caila() -> None:
    settings = CailaSettings()
    key = settings.caila_api_key
    if key is None or not key.get_secret_value():
        raise ValueError("ENVOY_CAILA_API_KEY is required. Run envoy init bot.")

    CAILA_SOCKET.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mask = os.umask(0o077)
    try:
        with CAILA_SOCKET.with_suffix(".lock").open("a") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            if CAILA_SOCKET.is_socket():
                CAILA_SOCKET.unlink()
            if CAILA_SOCKET.exists():
                raise FileExistsError(f"Cannot bind Caila socket at {CAILA_SOCKET}.")
            CAILA_TRAFFIC.initialize()
            app = create_caila_app(settings.caila_endpoint, key.get_secret_value(), CAILA_TRAFFIC)
            try:
                web.run_app(app, path=str(CAILA_SOCKET), access_log=None, shutdown_timeout=70)
            finally:
                CAILA_SOCKET.unlink(missing_ok=True)
    finally:
        os.umask(mask)
