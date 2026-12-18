import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from time import monotonic

import structlog
from pydantic import BaseModel, Field

from envoy.llm.ports import LanguageModel, StructuredRequest
from envoy.observability.metrics import SYSTEM_CHECK

logger = structlog.get_logger()

type Evidence = tuple[str, str]


class Diagnosis(BaseModel):
    summary: str = Field(min_length=1, max_length=400)
    likely_cause: str = Field(min_length=1, max_length=600)
    next_steps: list[str] = Field(min_length=1, max_length=3)


class IncidentDiagnostics:
    def __init__(self, model: LanguageModel | None) -> None:
        self._model = model
        self._incident: dict[str, object] | None = None
        self._next_attempt = 0.0

    @property
    def incident(self) -> dict[str, object] | None:
        return self._incident

    async def monitor(
        self, sample: Callable[[], Awaitable[dict[Evidence, bool]]], *, interval: float = 15
    ) -> None:
        previous: frozenset[Evidence] = frozenset()
        active: frozenset[Evidence] = frozenset()
        pending: asyncio.Task[None] | None = None
        async with asyncio.TaskGroup() as tasks:
            while True:
                checks = await sample()
                for (service, check), healthy in checks.items():
                    SYSTEM_CHECK.labels(service, check).set(int(healthy))
                failed = frozenset(key for key, healthy in checks.items() if not healthy)
                sustained = failed & previous
                previous = failed
                if sustained != active:
                    if sustained:
                        events = [
                            {"service": service, "check": check}
                            for service, check in sorted(sustained)
                        ]
                        if self._incident is not None and sustained & active:
                            self._incident["events"] = events
                        else:
                            self._incident = {
                                "started_at": datetime.now(UTC).isoformat(),
                                "events": events,
                                "active": True,
                                "state": "pending" if self._model is not None else "disabled",
                            }
                            logger.warning("system_incident_detected", events=events)
                    elif self._incident is not None:
                        self._incident["active"] = False
                        logger.info("system_incident_recovered")
                    active = sustained
                incident = self._incident
                if (
                    self._model is not None
                    and incident is not None
                    and sustained
                    and incident["state"] in ("pending", "unavailable")
                    and (pending is None or pending.done())
                    and monotonic() >= self._next_attempt
                ):
                    self._next_attempt = monotonic() + 300
                    pending = tasks.create_task(self._diagnose(self._model, incident))
                await asyncio.sleep(interval)

    @staticmethod
    async def _diagnose(model: LanguageModel, incident: dict[str, object]) -> None:
        try:
            async with asyncio.timeout(75):
                result = await model.complete(
                    StructuredRequest(
                        system=(
                            "Summarize these confirmed technical health check failures in Russian. "
                            "State the observed symptoms, likely cause, uncertainty and three "
                            "short read-only checks for the operator. Do not invent evidence."
                        ),
                        data=json.dumps(
                            {
                                "first_confirmed_at": incident["started_at"],
                                "consecutive_failed_samples": 2,
                                "checks": incident["events"],
                            }
                        ),
                        schema=Diagnosis,
                        max_tokens=450,
                    )
                )
                if any(len(step) > 350 for step in result.next_steps):
                    raise ValueError("Diagnosis step is too long")
        except Exception as error:
            logger.info("system_incident_diagnosis_failed", reason=type(error).__name__)
            incident["state"] = "unavailable"
        else:
            incident.update(state="ready", diagnosis=result.model_dump())
