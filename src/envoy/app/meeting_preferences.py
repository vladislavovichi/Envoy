from typing import Protocol, TypedDict

from envoy.domain.ids import OwnerId
from envoy.domain.meeting import MeetingMinutes


class MeetingPreferenceOverrides(TypedDict, total=False):
    auto_meeting_title: bool
    confirm_before_agreeing: bool
    private_calendar: bool
    keep_across_weeks: bool
    default_duration_minutes: MeetingMinutes


class MeetingPreferenceStore(Protocol):
    async def get(self, owner: OwnerId) -> MeetingPreferenceOverrides: ...
    async def update(self, owner: OwnerId, changes: MeetingPreferenceOverrides) -> None: ...


class InMemoryMeetingPreferences:
    def __init__(self) -> None:
        self._preferences: dict[OwnerId, MeetingPreferenceOverrides] = {}

    async def get(self, owner: OwnerId) -> MeetingPreferenceOverrides:
        return self._preferences.get(owner, {}).copy()

    async def update(self, owner: OwnerId, changes: MeetingPreferenceOverrides) -> None:
        self._preferences.setdefault(owner, {}).update(changes)
