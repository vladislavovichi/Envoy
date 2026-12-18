from typing import Annotated, Protocol, TypedDict

from pydantic import Field

from envoy.domain.ids import OwnerId
from envoy.domain.meeting import DEFAULT_MEETING_MINUTES, MeetingMinutes

DEFAULT_MINIMUM_DURATION_MINUTES = 15
DEFAULT_CONFIRMATION_TIMEOUT_MINUTES = 2880


class MeetingPreferenceOverrides(TypedDict, total=False):
    auto_meeting_title: bool
    confirm_before_agreeing: bool
    private_calendar: bool
    keep_across_weeks: bool
    default_duration_minutes: MeetingMinutes
    minimum_duration_minutes: MeetingMinutes
    confirmation_timeout_minutes: Annotated[int, Field(strict=True, ge=1, le=10080)]


def minimum_duration(preferences: MeetingPreferenceOverrides) -> int:
    return preferences.get(
        "minimum_duration_minutes",
        min(
            preferences.get("default_duration_minutes", DEFAULT_MEETING_MINUTES),
            DEFAULT_MINIMUM_DURATION_MINUTES,
        ),
    )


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
