from datetime import datetime, timedelta
from typing import Protocol

from envoy.domain.ids import OwnerId, SessionId
from envoy.domain.offer import Offer

type Interval = tuple[datetime, datetime]


def meeting_interval(offer: Offer) -> Interval | None:
    start = offer.values.get("time")
    end = offer.values.get("end")
    if not isinstance(start, datetime):
        return None
    return start, end if isinstance(end, datetime) else start + timedelta(seconds=1)


def overlaps(first: Interval, second: Interval) -> bool:
    return first[0] < second[1] and second[0] < first[1]


class MeetingBookings(Protocol):
    async def busy(
        self, owner: OwnerId, window: Interval, session: SessionId | None
    ) -> tuple[Interval, ...]: ...

    async def reserve(self, owner: OwnerId, session: SessionId, interval: Interval) -> bool: ...

    async def release(self, owner: OwnerId, session: SessionId) -> None: ...


class InMemoryMeetingBookings:
    def __init__(self) -> None:
        self._bookings: dict[tuple[OwnerId, SessionId], Interval] = {}

    async def busy(
        self, owner: OwnerId, window: Interval, session: SessionId | None
    ) -> tuple[Interval, ...]:
        return tuple(
            interval
            for (booked_owner, booked_session), interval in self._bookings.items()
            if booked_owner == owner and booked_session != session and overlaps(interval, window)
        )

    async def reserve(self, owner: OwnerId, session: SessionId, interval: Interval) -> bool:
        key = owner, session
        if key in self._bookings:
            return self._bookings[key] == interval
        if await self.busy(owner, interval, session):
            return False
        self._bookings[key] = interval
        return True

    async def release(self, owner: OwnerId, session: SessionId) -> None:
        self._bookings.pop((owner, session), None)
