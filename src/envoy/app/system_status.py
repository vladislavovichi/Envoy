import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

import structlog
from pydantic import TypeAdapter, ValidationError

from envoy.app.incident_diagnostics import Evidence, IncidentDiagnostics
from envoy.llm.ports import LanguageModel

logger = structlog.get_logger()
KUBERNETES_SERVICES = ("app", "caila", "migrate", "postgres", "redis", "status")
KUBERNETES_REASONS = (
    "crash_loop",
    "image_pull",
    "out_of_memory",
    "configuration_error",
)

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
    reason: NotRequired[str]


class ContainerSnapshot(TypedDict):
    checked_at: datetime
    containers: list[ContainerStatus]


type SnapshotReader = Callable[[], ContainerSnapshot | None]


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
        kubernetes: Path | None = None,
        caila: Probe | None = None,
        model: LanguageModel | None = None,
        local_docker: SnapshotReader | None = None,
    ) -> None:
        self._telegram = telegram
        self._postgres = postgres
        self._redis = redis
        self._containers = kubernetes if kubernetes is not None else containers
        self._kubernetes = kubernetes is not None
        self._local_docker = local_docker
        self._caila = caila
        self.diagnostics = (
            IncidentDiagnostics(model) if self._kubernetes or model is not None else None
        )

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

    async def _snapshot(self) -> ContainerSnapshot | None:
        if self._containers is not None:
            return await asyncio.to_thread(read_snapshot, self._containers)
        if self._local_docker is not None:
            return await asyncio.to_thread(self._local_docker)
        return None

    async def _services(self) -> dict[str, Availability]:
        probes = {"telegram": self._telegram, "postgres": self._postgres, "redis": self._redis}
        if self._caila is not None:
            probes["caila"] = self._caila
        states = await asyncio.gather(*(self._check(name, probe) for name, probe in probes.items()))
        return dict(zip(probes, states, strict=True))

    async def sample(self) -> dict[Evidence, bool]:
        services, snapshot = await asyncio.gather(self._services(), self._snapshot())
        checks = {
            (name, "probe"): state == "up"
            for name, state in services.items()
            if state != "disabled"
        }
        if self._kubernetes:
            checks["kubernetes", "snapshot"] = snapshot is not None
            for name in KUBERNETES_SERVICES:
                rows = (
                    []
                    if snapshot is None
                    else [item for item in snapshot["containers"] if item["service"] == name]
                )
                unhealthy = [
                    row
                    for row in rows
                    if not (
                        row["completed"]
                        or (row["state"] == "running" and row["health"] == "healthy")
                    )
                ]
                checks[name, "container"] = not unhealthy and (bool(rows) or snapshot is None)
                for reason in KUBERNETES_REASONS:
                    checks[name, reason] = all(row.get("reason") != reason for row in unhealthy)
        return checks

    async def check(self) -> dict[str, object]:
        services, snapshot = await asyncio.gather(self._services(), self._snapshot())
        containers: dict[str, object] = {"state": "disabled"}
        if self._containers is not None or self._local_docker is not None:
            containers["state"] = "unavailable"
        if snapshot is not None:
            containers = {
                "state": "available",
                "checked_at": snapshot["checked_at"].isoformat(),
                "items": snapshot["containers"],
            }
        if self._kubernetes:
            containers["source"] = "kubernetes"
        result: dict[str, object] = {
            "checked_at": datetime.now(UTC).isoformat(),
            "services": services,
            "containers": containers,
        }
        if self.diagnostics is not None:
            result["incident"] = self.diagnostics.incident
        return result
