import json
import os
import sqlite3
from base64 import b64encode
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

_RETENTION = timedelta(days=15)


def _cutoff() -> str:
    return (datetime.now(UTC) - _RETENTION).isoformat()


class CailaTraffic:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            yield connection

    def initialize(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._transaction() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("""CREATE TABLE IF NOT EXISTS exchanges (
                       id INTEGER PRIMARY KEY,
                       started_at TEXT NOT NULL,
                       duration_ms INTEGER,
                       status INTEGER,
                       error TEXT,
                       request BLOB NOT NULL,
                       response BLOB
                   )""")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS exchanges_started_at ON exchanges (started_at)"
            )
        self.prune()

    def prune(self) -> None:
        with self._transaction() as connection:
            connection.execute("DELETE FROM exchanges WHERE started_at < ?", (_cutoff(),))

    def start(self, body: bytes) -> int:
        with self._transaction() as connection:
            cursor = connection.execute(
                "INSERT INTO exchanges (started_at, request) VALUES (?, ?)",
                (datetime.now(UTC).isoformat(), body),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def finish(
        self,
        exchange_id: int,
        duration_ms: int,
        status: int | None,
        body: bytes | None,
        error: str | None,
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE exchanges SET duration_ms = ?, status = ?, response = ?, error = ?"
                " WHERE id = ?",
                (duration_ms, status, body, error, exchange_id),
            )

    def export(self) -> Iterator[str]:
        if not self.path.exists():
            return
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            for row in connection.execute(
                "SELECT * FROM exchanges WHERE started_at >= ? ORDER BY id", (_cutoff(),)
            ):
                exchange = dict(row)
                exchange["request"] = _payload(row["request"])
                exchange["response"] = _payload(row["response"])
                yield json.dumps(exchange, ensure_ascii=False)


def _payload(body: bytes | None) -> object:
    if body is None:
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return {"base64": b64encode(body).decode("ascii")}
