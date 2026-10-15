from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PersonalPlan:
    active_meetings: int


class PersonalPlans(Protocol):
    async def for_user(self, user_id: int) -> PersonalPlan: ...


class FreePersonalPlans:
    async def for_user(self, user_id: int) -> PersonalPlan:
        return PersonalPlan(active_meetings=1)
