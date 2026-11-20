import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from envoy.domain.ids import SessionId, owner_for_user
from envoy.persistence.meeting_bookings import PgMeetingBookings


async def test_owner_cannot_book_overlaps_concurrently(pg_session_factory) -> None:
    bookings = PgMeetingBookings(pg_session_factory)
    owner = owner_for_user(1)
    first, second = SessionId(uuid4()), SessionId(uuid4())
    start = datetime(2027, 1, 1, 10, tzinfo=UTC)
    end = start + timedelta(hours=1)
    interval = start, end

    results = await asyncio.gather(
        bookings.reserve(owner, first, interval),
        bookings.reserve(owner, second, interval),
    )
    assert results.count(True) == 1
    winner, loser = (first, second) if results[0] else (second, first)
    assert await bookings.reserve(owner, winner, interval)
    assert not await bookings.busy(owner, interval, winner)
    assert await bookings.busy(owner, interval, loser) == (interval,)

    assert await bookings.reserve(owner, loser, (end, end + timedelta(hours=1)))
    assert await bookings.reserve(owner_for_user(2), first, interval)
    await bookings.release(owner, winner)
    assert not await bookings.busy(owner, interval, None)
