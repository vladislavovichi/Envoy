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


WORK_STATS = {
    "inbox_depth": Gauge("envoy_telegram_inbox_depth", "Unfinished Telegram updates"),
    "inbox_age": Gauge(
        "envoy_telegram_inbox_oldest_age_seconds",
        "Age of the oldest unfinished Telegram update",
    ),
    "inbox_retries": Gauge("envoy_telegram_inbox_retries", "Telegram updates waiting for retry"),
    "inbox_terminal": Gauge("envoy_telegram_inbox_terminal", "Failed Telegram updates for review"),
    "job_age": Gauge("envoy_jobs_oldest_overdue_seconds", "Age of the oldest eligible overdue job"),
    "job_retries": Gauge("envoy_jobs_retries", "Scheduled jobs awaiting or paused during retry"),
    "job_terminal": Gauge("envoy_jobs_terminal", "Failed scheduled jobs for review"),
}
for gauge in WORK_STATS.values():
    gauge.set(float("nan"))

WORK_QUERY = text("""
    SELECT inbox.*, jobs.* FROM (
        SELECT count(*) FILTER (WHERE NOT terminal) AS inbox_depth,
               coalesce(extract(epoch FROM (now() - min(received_at)
                   FILTER (WHERE NOT terminal))), 0) AS inbox_age,
               count(*) FILTER (WHERE NOT terminal AND retry_at IS NOT NULL) AS inbox_retries,
               count(*) FILTER (WHERE terminal) AS inbox_terminal
        FROM telegram_inbox WHERE payload IS NOT NULL
            AND (CAST(:bot_id AS bigint) IS NULL OR bot_id = :bot_id)
    ) inbox CROSS JOIN (
        SELECT coalesce(extract(epoch FROM (now() - min(coalesce(retry_at, run_at))
                   FILTER (WHERE status = 'pending' AND coalesce(retry_at, run_at) <= now()))),
                   0) AS job_age,
               count(*) FILTER (WHERE status IN ('pending', 'paused') AND retry_at IS NOT NULL)
                   AS job_retries,
               count(*) FILTER (WHERE status = 'failed') AS job_terminal
        FROM scheduled_jobs WHERE status IN ('pending', 'paused', 'failed')
    ) jobs
""").execution_options(envoy_metrics_scrape=True)


async def collect_work_metrics(engine: AsyncEngine, bot_id: int | None = None) -> None:
    try:
        async with asyncio.timeout(2), engine.connect() as connection:
            values = (await connection.execute(WORK_QUERY, {"bot_id": bot_id})).mappings().one()
    except OSError, SQLAlchemyError, TimeoutError:
        for gauge in WORK_STATS.values():
            gauge.set(float("nan"))
    else:
        for key, gauge in WORK_STATS.items():
            gauge.set(float(values[key]))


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
