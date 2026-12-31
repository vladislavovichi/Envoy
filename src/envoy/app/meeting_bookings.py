from datetime import UTC, datetime, timedelta
from typing import Protocol

from envoy.domain.ids import OwnerId, SessionId
from envoy.domain.offer import Offer

type Interval = tuple[datetime, datetime]
type Booking = tuple[OwnerId, SessionId]


def meeting_interval(offer: Offer) -> Interval | None:
    start = offer.values.get("time")
    end = offer.values.get("end")
    if not isinstance(start, datetime):
        return None
    start = start.astimezone(UTC)
    return start, end.astimezone(UTC) if isinstance(end, datetime) else start + timedelta(seconds=1)


def _utc(interval: Interval) -> Interval:
    return interval[0].astimezone(UTC), interval[1].astimezone(UTC)


def overlaps(first: Interval, second: Interval) -> bool:
    first, second = _utc(first), _utc(second)
    return first[0] < second[1] and second[0] < first[1]


class MeetingBookings(Protocol):
    async def busy(
        self, owner: OwnerId, window: Interval, session: SessionId | None
    ) -> tuple[Interval, ...]: ...

    async def reserve(self, owner: OwnerId, session: SessionId, interval: Interval) -> bool: ...

    async def reserve_pair(self, first: Booking, second: Booking, interval: Interval) -> bool: ...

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
        return await self._reserve(((owner, session),), interval)

    async def reserve_pair(self, first: Booking, second: Booking, interval: Interval) -> bool:
        return await self._reserve((first, second), interval)

    async def _reserve(self, bookings: tuple[Booking, ...], interval: Interval) -> bool:
        interval = _utc(interval)
        for owner, session in bookings:
            existing = self._bookings.get((owner, session))
            if existing is not None:
                if existing != interval:
                    return False
            elif await self.busy(owner, interval, session):
                return False
        for booking in bookings:
            self._bookings[booking] = interval
        return True

    async def release(self, owner: OwnerId, session: SessionId) -> None:
        self._bookings.pop((owner, session), None)
