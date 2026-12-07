from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.persistence.models import AdminInviteRow, PersonalAdminRow


class PgAdminInvites:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def has_admin(self, user_id: int) -> bool:
        async with self._sessions() as session:
            return await session.get(PersonalAdminRow, user_id) is not None

    async def issue(self, digest: bytes, expires_at: datetime) -> None:
        async with self._sessions.begin() as session:
            session.add(AdminInviteRow(digest=digest, expires_at=expires_at))

    async def redeem(self, digest: bytes, user_id: int, now: datetime) -> bool:
        async with self._sessions.begin() as session:
            invite = await session.get(AdminInviteRow, digest, with_for_update=True)
            if invite is None or invite.expires_at <= now:
                return False
            granted = await session.scalar(
                insert(PersonalAdminRow)
                .values(user_id=user_id)
                .on_conflict_do_nothing()
                .returning(PersonalAdminRow.user_id)
            )
            if granted is None:
                return False
            await session.delete(invite)
            return True
