from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from envoy.app.meeting_bookings import InMemoryMeetingBookings, meeting_interval, overlaps
from envoy.domain.ids import SessionId, owner_for_user
from envoy.domain.offer import Offer

ZONE = ZoneInfo("Europe/Berlin")
EARLY = datetime(2026, 10, 25, 2, 45, tzinfo=ZONE)
LATE = datetime(2026, 10, 25, 2, 15, tzinfo=ZONE, fold=1)


async def test_repeated_hour_is_not_an_idempotent_reservation() -> None:
    first = (LATE.replace(fold=0), EARLY)
    second = (LATE, EARLY.replace(fold=1))
    assert not overlaps(first, second)
    assert overlaps((EARLY, LATE), (EARLY, LATE))
    store = InMemoryMeetingBookings()
    owner = owner_for_user(1)
    session = SessionId(UUID(int=1))
    assert await store.reserve(owner, session, first)
    assert not await store.reserve(owner, session, second)
    assert await store.reserve(owner, SessionId(UUID(int=2)), second)


def test_point_booking_in_second_hour_lasts_one_second() -> None:
    interval = meeting_interval(Offer(values={"time": LATE}))
    assert interval is not None
    assert interval[1].timestamp() - interval[0].timestamp() == 1
