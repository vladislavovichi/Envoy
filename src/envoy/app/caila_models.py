from dataclasses import dataclass
from typing import Protocol


class CailaModelStore(Protocol):
    async def get(self) -> str | None: ...

    async def set(self, model: str) -> None: ...


class InMemoryCailaModelStore:
    def __init__(self) -> None:
        self._model: str | None = None

    async def get(self) -> str | None:
        return self._model

    async def set(self, model: str) -> None:
        self._model = model


@dataclass(frozen=True)
class CailaModels:
    store: CailaModelStore
    default: str
    available: tuple[str, ...]

    async def current(self) -> str:
        if len(self.available) > 1:
            selected = await self.store.get()
            if selected is not None and selected in self.available:
                return selected
        return self.default
