from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol

from envoy.locale import tr

type ReputationKind = Literal["fulfilled", "breached", "disputed"]

DISPUTE_WEIGHT = 0.5


@dataclass(frozen=True)
class ReputationEvent:
    kind: ReputationKind
    at: datetime


@dataclass(frozen=True)
class ReputationScore:
    fulfilled: float
    breached: float
    disputed: float
    counts: tuple[int, int, int]

    @property
    def known(self) -> bool:
        return any(self.counts)

    @property
    def value(self) -> float:
        against = self.breached + DISPUTE_WEIGHT * self.disputed
        return (self.fulfilled + 1) / (self.fulfilled + against + 2)


class ReputationPolicy(Protocol):
    def score(self, events: Sequence[ReputationEvent], now: datetime) -> ReputationScore: ...


class DecayingCounters:
    def __init__(self, half_life: timedelta) -> None:
        if half_life <= timedelta(0):
            raise ValueError("half_life must be positive")
        self._half_life = half_life

    def _weight(self, event: ReputationEvent, now: datetime) -> float:
        age = max(now - event.at, timedelta(0))
        return float(0.5 ** (age / self._half_life))

    def score(self, events: Sequence[ReputationEvent], now: datetime) -> ReputationScore:
        totals = {"fulfilled": 0.0, "breached": 0.0, "disputed": 0.0}
        counts = {"fulfilled": 0, "breached": 0, "disputed": 0}
        for event in events:
            totals[event.kind] += self._weight(event, now)
            counts[event.kind] += 1
        return ReputationScore(
            totals["fulfilled"],
            totals["breached"],
            totals["disputed"],
            (counts["fulfilled"], counts["breached"], counts["disputed"]),
        )


def describe(score: ReputationScore) -> str:
    if not score.known:
        return tr("reputation.new_peer")
    fulfilled, breached, disputed = score.counts
    return tr(
        "reputation.score",
        fulfilled=fulfilled,
        breached=breached,
        disputed=disputed,
        value=score.value,
    )
