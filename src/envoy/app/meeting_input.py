from time import monotonic
from typing import Literal, Protocol

from pydantic import BaseModel


class MeetingInput(BaseModel):
    peer: int
    revision: int
    field: Literal["title", "duration"]


class MeetingInputStore(Protocol):
    async def get_input(self, owner: int) -> MeetingInput | None: ...

    async def set_input(self, owner: int, state: MeetingInput, ttl: int) -> None: ...

    async def clear_input(self, owner: int) -> None: ...


class MemoryMeetingInputStore:
    def __init__(self) -> None:
        self._states: dict[int, tuple[MeetingInput, float]] = {}

    async def get_input(self, owner: int) -> MeetingInput | None:
        if (entry := self._states.get(owner)) is not None:
            state, expires = entry
            if monotonic() < expires:
                return state
            await self.clear_input(owner)
        return None

    async def set_input(self, owner: int, state: MeetingInput, ttl: int) -> None:
        self._states[owner] = (state, monotonic() + ttl)

    async def clear_input(self, owner: int) -> None:
        self._states.pop(owner, None)
