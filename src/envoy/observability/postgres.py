from time import perf_counter

from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext, ExecutionContext
from sqlalchemy.ext.asyncio import AsyncEngine

from envoy.observability.metrics import SQL_CONNECTIONS, record_operation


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
