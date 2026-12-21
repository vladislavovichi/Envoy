import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from time import perf_counter

from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

_OPERATIONS = ("component", "operation")
_LABELS = (*_OPERATIONS, "outcome")
OPERATIONS = Counter("envoy_operations", "Completed operations by outcome", _LABELS)
DURATION = Histogram(
    "envoy_operation_duration_seconds",
    "Operation duration in seconds",
    _LABELS,
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 60),
)
for outcome in (
    "ok",
    "http_error",
    "timeout",
    "transport_error",
    "circuit_open",
    "invalid_response",
    "cancelled",
    "error",
):
    OPERATIONS.labels("llm", "caila_exchange", outcome)
    DURATION.labels("llm", "caila_exchange", outcome)

IN_FLIGHT = Gauge("envoy_operations_in_flight", "Operations in progress", _OPERATIONS)
UPDATE_DROPS = Counter(
    "envoy_telegram_update_drops", "Rejected Telegram updates", ("kind", "reason")
)
QUEUE_DEPTH = Gauge("envoy_telegram_queue_depth", "Telegram calls waiting in outbound queues")
INBOX_PROGRESS = Gauge(
    "envoy_telegram_inbox_last_progress_timestamp_seconds",
    "Unix timestamp of the last acknowledged or terminal incoming update",
)
QUEUE_WAIT = Histogram(
    "envoy_telegram_queue_wait_seconds", "Time until an outbound call first starts"
)
JOURNAL_EVENTS = Counter("envoy_journal_events", "Persisted session events", ("kind",))
CAILA_TOKENS = Counter("envoy_caila_tokens", "Tokens reported by Caila", ("kind",))
CAILA_BYTES = Counter(
    "envoy_caila_payload_bytes", "Payload bytes exchanged with Caila", ("direction",)
)
for kind in ("prompt", "completion", "total"):
    CAILA_TOKENS.labels(kind)
for direction in ("request", "response"):
    CAILA_BYTES.labels(direction)

LLM_ESTIMATED_TOKENS = Counter("envoy_llm_budget_tokens", "Estimated tokens for LLM requests")
SYSTEM_CHECK = Gauge(
    "envoy_system_check_healthy", "Result of the latest system check", ("service", "check")
)
SQL_CONNECTIONS = Gauge("envoy_postgres_connections_in_use", "PostgreSQL connections checked out")


@dataclass
class OperationResult:
    outcome: str = "ok"


def record_operation(component: str, operation: str, outcome: str, duration: float) -> None:
    OPERATIONS.labels(component, operation, outcome).inc()
    DURATION.labels(component, operation, outcome).observe(duration)


@contextmanager
def observe(component: str, operation: str) -> Generator[OperationResult]:
    start = perf_counter()
    result = OperationResult()
    with IN_FLIGHT.labels(component, operation).track_inprogress():
        try:
            yield result
        except asyncio.CancelledError:
            result.outcome = "cancelled"
            raise
        except Exception:
            if result.outcome == "ok":
                result.outcome = "error"
            raise
        finally:
            record_operation(component, operation, result.outcome, perf_counter() - start)


def http_outcome(status: int) -> str:
    return f"{status // 100}xx"


@web.middleware
async def miniapp_metrics(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    resource = request.match_info.route.resource
    operation = "unmatched" if resource is None else resource.canonical
    with observe("miniapp", operation) as result:
        try:
            response = await handler(request)
        except web.HTTPException as error:
            result.outcome = http_outcome(error.status)
            raise
        result.outcome = http_outcome(response.status)
        return response


def metrics_app(collect: Callable[[], Awaitable[None]] | None = None) -> web.Application:
    async def liveness(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def scrape(request: web.Request) -> web.Response:
        if collect is not None:
            await collect()
        return web.Response(body=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    app = web.Application()
    app.router.add_get("/livez", liveness)
    app.router.add_get("/metrics", scrape)
    return app


@asynccontextmanager
async def metrics_server(
    host: str, port: int | None, *, collect: Callable[[], Awaitable[None]] | None = None
) -> AsyncGenerator[None]:
    if port is None:
        yield
        return
    runner = web.AppRunner(metrics_app(collect), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
        yield
    finally:
        await runner.cleanup()
