from dataclasses import dataclass
from typing import Annotated, Protocol, TypedDict

from pydantic import Field


class SummaryOverrides(TypedDict, total=False):
    summary_enabled: bool
    summary_hour: Annotated[int, Field(ge=0, le=23)]


class SummarySettingsStore(Protocol):
    async def get(self) -> SummaryOverrides: ...
    async def update(self, changes: SummaryOverrides) -> None: ...


class InMemorySummarySettings:
    def __init__(self) -> None:
        self._overrides: SummaryOverrides = {}

    async def get(self) -> SummaryOverrides:
        return self._overrides.copy()

    async def update(self, changes: SummaryOverrides) -> None:
        self._overrides.update(changes)


@dataclass(frozen=True)
class SummarySettings:
    store: SummarySettingsStore
    hour: int
    enabled: bool = True

    async def get(self) -> tuple[bool, int]:
        overrides = await self.store.get()
        return (
            overrides.get("summary_enabled", self.enabled),
            overrides.get("summary_hour", self.hour),
        )
