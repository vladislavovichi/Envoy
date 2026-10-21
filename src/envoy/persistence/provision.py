from contextlib import aclosing

from alembic import command
from sqlalchemy import URL, Connection, make_url, text
from sqlalchemy.exc import ArgumentError, DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from envoy.persistence.migrations import migration_config


async def create_database(url: URL, database: str) -> None:
    engine = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text("SELECT pg_advisory_lock(hashtext('envoy:create-db'), hashtext(:database))"),
                {"database": database},
            )
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :database"), {"database": database}
            )
            if not exists:
                identifier = engine.dialect.identifier_preparer.quote_identifier(database)
                await connection.exec_driver_sql(f"CREATE DATABASE {identifier}")
    finally:
        await engine.dispose()


def upgrade_database(connection: Connection) -> None:
    connection.exec_driver_sql("SELECT pg_advisory_xact_lock(hashtext('envoy:init-db'))")
    command.upgrade(migration_config(connection), "head")


async def prepare_database(database_url: str) -> None:
    try:
        url = make_url(database_url)
    except ArgumentError, ValueError:
        raise ValueError("Enter a valid PostgreSQL URL with a database name.") from None
    database = url.database
    if url.drivername != "postgresql+asyncpg" or not database or "database" in url.query:
        raise ValueError("Enter a PostgreSQL URL with the database name in the path.")

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        try:
            connection = await engine.connect()
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != "3D000":
                raise
            await create_database(url, database)
            connection = await engine.connect()
        async with aclosing(connection), connection.begin():
            await connection.run_sync(upgrade_database)
    finally:
        await engine.dispose()
