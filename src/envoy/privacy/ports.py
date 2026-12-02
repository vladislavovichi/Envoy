from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from envoy.ports.rng import Rng

type PsiMode = Literal["intersection", "cardinality"]


class InvalidPsiMessage(ValueError):
    pass


@dataclass(frozen=True)
class PsiRequest:
    points: tuple[bytes, ...]


@dataclass(frozen=True)
class PsiResponse:
    doubled: tuple[bytes, ...]
    own: tuple[bytes, ...]


@dataclass(frozen=True)
class PsiOutcome:
    size: int
    items: frozenset[bytes]


class PsiSession(Protocol):
    @property
    def request(self) -> PsiRequest: ...


class SetIntersection(Protocol):
    def begin(self, items: Sequence[bytes], sid: UUID, mode: PsiMode, rng: Rng) -> PsiSession: ...
    def respond(
        self,
        request: PsiRequest,
        items: Sequence[bytes],
        sid: UUID,
        mode: PsiMode,
        rng: Rng,
    ) -> PsiResponse: ...
    def finish(self, session: PsiSession, response: PsiResponse) -> PsiOutcome: ...
