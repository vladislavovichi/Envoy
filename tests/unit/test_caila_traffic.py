import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import time_machine
from aiohttp import web

from envoy.caila_service import create_caila_app
from envoy.llm.caila_traffic import CailaTraffic

NOW = datetime(2026, 12, 13, tzinfo=UTC)


def stored_requests(path: Path) -> list[bytes]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT request FROM exchanges ORDER BY id")]


def test_caila_traffic_removes_expired_records_on_startup(tmp_path: Path) -> None:
    traffic = CailaTraffic(tmp_path / "caila.sqlite3")
    cutoff = NOW - timedelta(days=15)
    with time_machine.travel(cutoff - timedelta(microseconds=1), tick=False) as traveller:
        traffic.initialize()
        traffic.start(b"expired")
        traveller.move_to(cutoff)
        current = traffic.start(b"at boundary")
        traffic.finish(current, 42, 200, b"answer", None)
        traveller.move_to(NOW)
        traffic.start(b"pending")

        assert stored_requests(traffic.path) == [b"expired", b"at boundary", b"pending"]
        rows = [json.loads(row) for row in traffic.export()]
        assert [(row["request"], row["response"]) for row in rows] == [
            ("at boundary", "answer"),
            ("pending", None),
        ]

        traffic.initialize()
        assert stored_requests(traffic.path) == [b"at boundary", b"pending"]


async def test_caila_prunes_expired_records_while_idle(tmp_path: Path, monkeypatch) -> None:
    traffic = CailaTraffic(tmp_path / "caila.sqlite3")
    traffic.initialize()
    with time_machine.travel(NOW - timedelta(days=16), tick=False):
        traffic.start(b"expired")
    with time_machine.travel(NOW, tick=False):
        traffic.start(b"fresh")
        monkeypatch.setattr("envoy.caila_service._TRAFFIC_CLEANUP_INTERVAL", 0.01)
        completed = asyncio.Event()
        loop = asyncio.get_running_loop()
        prune = traffic.prune

        def prune_and_notify() -> None:
            prune()
            loop.call_soon_threadsafe(completed.set)

        monkeypatch.setattr(traffic, "prune", prune_and_notify)
        runner = web.AppRunner(create_caila_app("http://unused", "unused", traffic))
        await runner.setup()
        try:
            await asyncio.wait_for(completed.wait(), timeout=2)
            assert stored_requests(traffic.path) == [b"fresh"]
        finally:
            await runner.cleanup()
