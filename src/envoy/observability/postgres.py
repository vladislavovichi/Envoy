import asyncio
from time import perf_counter

from prometheus_client import Gauge
from sqlalchemy import event, text
from sqlalchemy.engine import ExceptionContext, ExecutionContext
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from envoy.observability.metrics import SQL_CONNECTIONS, record_operation

POSTGRES_UP = Gauge("envoy_postgres_up", "Whether Envoy can read PostgreSQL database metrics")
POSTGRES_STATS = {
    "connections": Gauge(
        "envoy_postgres_database_connections", "Connections to the Envoy database"
    ),
    "size_bytes": Gauge(
        "envoy_postgres_database_size_bytes", "Disk space used by the Envoy database"
    ),
    "cache_hit_ratio": Gauge(
        "envoy_postgres_database_cache_hit_ratio",
        "Fraction of block reads served by PostgreSQL cache",
    ),
}
for gauge in (POSTGRES_UP, *POSTGRES_STATS.values()):
    gauge.set(float("nan"))

DATABASE_STATS = text("""
    SELECT numbackends AS connections,
           pg_database_size(datname) AS size_bytes,
           blks_hit::double precision / NULLIF(blks_hit + blks_read, 0) AS cache_hit_ratio
    FROM pg_stat_database
    WHERE datname = current_database()
""").execution_options(envoy_metrics_scrape=True)


async def collect_postgres_metrics(engine: AsyncEngine) -> None:
    try:
        async with asyncio.timeout(2), engine.connect() as connection:
            values = dict((await connection.execute(DATABASE_STATS)).mappings().one())
    except OSError, SQLAlchemyError, TimeoutError:
        POSTGRES_UP.set(0)
        values = {}
    else:
        POSTGRES_UP.set(1)
    for key, gauge in POSTGRES_STATS.items():
        value = values.get(key)
        gauge.set(float("nan") if value is None else value)


def observe_postgres(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def before_cursor_execute(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        if not context.execution_options.get("envoy_metrics_scrape"):
            vars(context)["_envoy_started_at"] = perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def after_cursor_execute(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        finish(context, "ok")

    @event.listens_for(engine.sync_engine, "handle_error")
    def handle_error(error: ExceptionContext) -> None:
        finish(error.execution_context, "error")

    @event.listens_for(engine.sync_engine, "checkout")
    def checkout(connection: object, record: object, proxy: object) -> None:
        SQL_CONNECTIONS.inc()

    @event.listens_for(engine.sync_engine, "checkin")
    def checkin(connection: object, record: object) -> None:
        SQL_CONNECTIONS.dec()

    def finish(context: ExecutionContext | None, outcome: str) -> None:
        start = getattr(context, "_envoy_started_at", None)
        if start is not None:
            record_operation("postgres", "query", outcome, perf_counter() - start)
