import asyncio
import json
import os
import socket
import sqlite3
from collections.abc import AsyncIterator, Iterable
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic

import aiohttp
import structlog
from aiohttp import web

from envoy.app.settings import CailaSettings
from envoy.llm.caila import (
    CAILA_ERROR_HEADER,
    CAILA_PROVIDER_HEADER,
    CAILA_ROUTE,
    caila_headers,
    token_counts,
)
from envoy.llm.caila_traffic import CailaTraffic
from envoy.llm.caila_upstream import CIRCUIT_OPEN, CailaCircuitOpen, CailaUpstream, caila_timeout
from envoy.observability.logging import configure_logging
from envoy.observability.metrics import (
    CAILA_BYTES,
    CAILA_TOKENS,
    http_outcome,
    metrics_server,
    observe,
)

CAILA_SOCKET = Path(".envoy/caila/socket")
CAILA_TRAFFIC = CailaTraffic(Path(".envoy/caila.sqlite3"))
_TRAFFIC_CLEANUP_INTERVAL = 3600
logger = structlog.get_logger()


def create_caila_app(
    endpoint: str,
    api_key: str,
    traffic: CailaTraffic,
    *,
    timeout: float = 60,
    providers: Iterable[str] = (),
    metrics_host: str = "127.0.0.1",
    metrics_port: int | None = None,
) -> web.Application:
    upstream_key = web.AppKey("upstream", aiohttp.ClientSession)
    circuit = CailaUpstream(timeout)
    provider_circuits = {provider: CailaUpstream(timeout) for provider in providers}

    async def upstream_session(app: web.Application) -> AsyncIterator[None]:
        async with aiohttp.ClientSession(
            timeout=caila_timeout(timeout),
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as client:
            app[upstream_key] = client
            yield

    async def serve_metrics(app: web.Application) -> AsyncIterator[None]:
        async with metrics_server(metrics_host, metrics_port):
            yield

    async def maintain_traffic(app: web.Application) -> AsyncIterator[None]:
        stopped = asyncio.Event()

        async def prune_periodically() -> None:
            while not stopped.is_set():
                try:
                    async with asyncio.timeout(_TRAFFIC_CLEANUP_INTERVAL):
                        await stopped.wait()
                    return
                except TimeoutError:
                    pass
                try:
                    await asyncio.to_thread(traffic.prune)
                except sqlite3.Error:
                    logger.exception("caila_traffic_prune_failed")

        task = asyncio.create_task(prune_periodically())
        try:
            yield
        finally:
            stopped.set()
            await task

    async def complete(request: web.Request) -> web.Response:
        with observe("caila", "completion") as result:
            response = await forward(request)
            result.outcome = (
                CIRCUIT_OPEN
                if response.headers.get(CAILA_ERROR_HEADER) == CIRCUIT_OPEN
                else http_outcome(response.status)
            )
            return response

    async def forward(request: web.Request) -> web.Response:
        started = monotonic()
        payload = await request.read()
        CAILA_BYTES.labels("request").inc(len(payload))
        exchange_id = await asyncio.to_thread(traffic.start, payload)
        status = None
        response = None
        error = None
        try:
            provider = request.headers.get(CAILA_PROVIDER_HEADER)
            headers = caila_headers(api_key, provider)
            headers["Content-Type"] = "application/json"
            upstream_circuit = provider_circuits.get(provider, circuit) if provider else circuit
            async with upstream_circuit.post(
                request.app[upstream_key],
                endpoint,
                data=payload,
                headers=headers,
            ) as upstream:
                status = upstream.status
                response = await upstream.read()
                CAILA_BYTES.labels("response").inc(len(response))
                if status == 200:
                    _record_usage(response)
        except CailaCircuitOpen:
            error = CIRCUIT_OPEN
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
            error_status = {"timeout": 504, CIRCUIT_OPEN: 503}.get(error, 502)
            return web.Response(
                status=error_status,
                headers={CAILA_ERROR_HEADER: error},
            )
        assert status is not None
        return web.Response(status=status, body=response)

    app = web.Application(client_max_size=0)
    app.cleanup_ctx.extend((upstream_session, serve_metrics, maintain_traffic))
    app.router.add_post(CAILA_ROUTE, complete)
    return app


def _record_usage(response: bytes) -> None:
    try:
        body = json.loads(response)
    except ValueError, RecursionError:
        return
    for field, count in token_counts(body).items():
        if count is not None:
            CAILA_TOKENS.labels(field.removesuffix("_tokens")).inc(count)


def caila_ready() -> bool:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(0.25)
        try:
            client.connect(str(CAILA_SOCKET))
        except OSError:
            return False
    return True


def serve_caila() -> None:
    configure_logging()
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
            app = create_caila_app(
                settings.caila_endpoint,
                key.get_secret_value(),
                CAILA_TRAFFIC,
                providers=(
                    model.provider for model in settings.caila_models.values() if model.provider
                ),
                metrics_host=settings.metrics_host,
                metrics_port=settings.caila_metrics_port,
            )
            try:
                web.run_app(app, path=str(CAILA_SOCKET), access_log=None, shutdown_timeout=70)
            finally:
                CAILA_SOCKET.unlink(missing_ok=True)
    finally:
        os.umask(mask)
