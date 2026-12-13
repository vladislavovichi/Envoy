from datetime import datetime

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.meeting_bookings import Booking, Interval
from envoy.domain.ids import OwnerId, SessionId
from envoy.persistence.models import MeetingBookingRow


def _overlapping(owner: OwnerId, window: Interval) -> Select[datetime, datetime]:
    start, end = window
    return select(MeetingBookingRow.starts_at, MeetingBookingRow.ends_at).where(
        MeetingBookingRow.owner_id == owner,
        MeetingBookingRow.starts_at < end,
        MeetingBookingRow.ends_at > start,
    )


class PgMeetingBookings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def busy(
        self, owner: OwnerId, window: Interval, session: SessionId | None
    ) -> tuple[Interval, ...]:
        query = _overlapping(owner, window)
        if session is not None:
            query = query.where(MeetingBookingRow.session_id != session)
        async with self._sessions() as db:
            return tuple((start, end) for start, end in await db.execute(query))

    async def reserve(self, owner: OwnerId, session: SessionId, interval: Interval) -> bool:
        return await self._reserve(((owner, session),), interval)

    async def reserve_pair(self, first: Booking, second: Booking, interval: Interval) -> bool:
        return await self._reserve((first, second), interval)

    async def _reserve(self, bookings: tuple[Booking, ...], interval: Interval) -> bool:
        async with self._sessions.begin() as db:
            for owner, _ in sorted(bookings):
                await db.execute(
                    select(func.pg_advisory_xact_lock(func.hashtextextended(str(owner), 0)))
                )
            pending = []
            for owner, session in bookings:
                existing = await db.get(MeetingBookingRow, (owner, session))
                if existing is not None:
                    if (existing.starts_at, existing.ends_at) != interval:
                        return False
                    continue
                if await db.scalar(_overlapping(owner, interval).limit(1)) is not None:
                    return False
                pending.append(
                    MeetingBookingRow(
                        owner_id=owner,
                        session_id=session,
                        starts_at=interval[0],
                        ends_at=interval[1],
                    )
                )
            db.add_all(pending)
        return True

    async def release(self, owner: OwnerId, session: SessionId) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                delete(MeetingBookingRow).where(
                    MeetingBookingRow.owner_id == owner, MeetingBookingRow.session_id == session
                )
            )
