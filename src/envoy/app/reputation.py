from datetime import datetime
from typing import Protocol

from envoy.domain.ids import SessionId
from envoy.execution.reputation import (
    ReputationEvent,
    ReputationKind,
    ReputationPolicy,
    describe,
)
from envoy.ports.clock import Clock


class ReputationRepository(Protocol):
    async def record(
        self, counterpart: str, sid: SessionId, kind: ReputationKind, at: datetime
    ) -> None: ...
    async def history(self, counterpart: str) -> list[ReputationEvent]: ...


class InMemoryReputationRepository:
    def __init__(self) -> None:
        self._events: dict[tuple[str, SessionId, ReputationKind], datetime] = {}

    async def record(
        self, counterpart: str, sid: SessionId, kind: ReputationKind, at: datetime
    ) -> None:
        self._events.setdefault((counterpart, sid, kind), at)

    async def history(self, counterpart: str) -> list[ReputationEvent]:
        return [
            ReputationEvent(kind, at)
            for (who, _, kind), at in sorted(self._events.items(), key=lambda item: item[1])
            if who == counterpart
        ]


def agent_counterpart(agent_key: bytes) -> str:
    return f"agent:{agent_key.hex()}"


class ReputationBook:
    def __init__(self, repo: ReputationRepository, policy: ReputationPolicy, clock: Clock) -> None:
        self._repo = repo
        self._policy = policy
        self._clock = clock

    async def record(self, counterpart: str, sid: SessionId, kind: ReputationKind) -> None:
        await self._repo.record(counterpart, sid, kind, self._clock.now())

    async def describe(self, counterpart: str) -> str:
        history = await self._repo.history(counterpart)
        return describe(self._policy.score(history, self._clock.now()))
