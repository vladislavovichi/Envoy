import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, TypedDict

import structlog
from pydantic import TypeAdapter, ValidationError

logger = structlog.get_logger()

type Probe = Callable[[], Awaitable[bool]]
type Availability = Literal["up", "down", "disabled"]


class ContainerStatus(TypedDict):
    name: str
    service: str
    state: Literal[
        "created", "running", "paused", "restarting", "exited", "dead", "removing", "unknown"
    ]
    health: Literal["healthy", "unhealthy", "starting"] | None
    completed: bool


class ContainerSnapshot(TypedDict):
    checked_at: datetime
    containers: list[ContainerStatus]


SNAPSHOT = TypeAdapter(ContainerSnapshot)


def read_snapshot(path: Path) -> ContainerSnapshot | None:
    try:
        snapshot = SNAPSHOT.validate_json(path.read_bytes())
        age = datetime.now(UTC) - snapshot["checked_at"]
    except OSError, ValidationError, TypeError:
        return None
    return snapshot if timedelta(0) <= age <= timedelta(seconds=45) else None


class SystemStatus:
    def __init__(
        self,
        *,
        telegram: Probe | None,
        postgres: Probe | None,
        redis: Probe | None,
        containers: Path | None,
    ) -> None:
        self._telegram = telegram
        self._postgres = postgres
        self._redis = redis
        self._containers = containers

    @staticmethod
    async def _check(name: str, probe: Probe | None) -> Availability:
        if probe is None:
            return "disabled"
        try:
            async with asyncio.timeout(3):
                return "up" if await probe() else "down"
        except Exception as error:
            logger.info("system_status_probe_failed", service=name, reason=type(error).__name__)
            return "down"

    async def _snapshot(self) -> dict[str, object]:
        if self._containers is None:
            return {"state": "disabled"}
        snapshot = await asyncio.to_thread(read_snapshot, self._containers)
        if snapshot is None:
            return {"state": "unavailable"}
        return {
            "state": "available",
            "checked_at": snapshot["checked_at"].isoformat(),
            "items": snapshot["containers"],
        }

    async def check(self) -> dict[str, object]:
        telegram, postgres, redis, containers = await asyncio.gather(
            self._check("telegram", self._telegram),
            self._check("postgres", self._postgres),
            self._check("redis", self._redis),
            self._snapshot(),
        )
        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "services": {"telegram": telegram, "postgres": postgres, "redis": redis},
            "containers": containers,
        }
