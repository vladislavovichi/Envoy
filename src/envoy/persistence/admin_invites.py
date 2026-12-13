from datetime import datetime

from sqlalchemy import String, cast, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.admin_invites import PAGE_SIZE, DirectoryUser
from envoy.persistence.models import AdminInviteRow, PersonalAdminRow, PersonalUserRow


class PgAdminInvites:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def remember(self, user_id: int, name: str | None, username: str | None) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                insert(PersonalUserRow)
                .values(user_id=user_id, name=name, username=username)
                .on_conflict_do_update(
                    index_elements=[PersonalUserRow.user_id],
                    set_={"name": name, "username": username},
                )
            )

    async def users(
        self, admins: bool, query: str, exclude: frozenset[int], after: int
    ) -> list[DirectoryUser]:
        user = PersonalUserRow
        uid = user.user_id
        is_admin = uid.in_(select(PersonalAdminRow.user_id))
        stmt = select(user).where(
            uid > after, uid.not_in(exclude), is_admin if admins else ~is_admin
        )
        if query:
            stmt = stmt.where(
                or_(
                    user.name.icontains(query, autoescape=True),
                    user.username.icontains(query, autoescape=True),
                    cast(uid, String).contains(query, autoescape=True),
                )
            )
        async with self._sessions() as session:
            rows = await session.scalars(stmt.order_by(uid).limit(PAGE_SIZE + 1))
            return [DirectoryUser(row.user_id, row.name, row.username) for row in rows]

    async def set_admin(self, user_id: int, enabled: bool) -> bool:
        async with self._sessions.begin() as session:
            if await session.get(PersonalUserRow, user_id, with_for_update=True) is None:
                return False
            if enabled:
                await session.execute(
                    insert(PersonalAdminRow).values(user_id=user_id).on_conflict_do_nothing()
                )
            else:
                await session.execute(
                    delete(PersonalAdminRow).where(PersonalAdminRow.user_id == user_id)
                )
                await session.execute(
                    delete(AdminInviteRow).where(AdminInviteRow.issuer_id == user_id)
                )
            return True

    async def has_admin(self, user_id: int) -> bool:
        async with self._sessions() as session:
            return await session.get(PersonalAdminRow, user_id) is not None

    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None:
        async with self._sessions.begin() as session:
            session.add(AdminInviteRow(digest=digest, expires_at=expires_at, issuer_id=issuer))

    async def reset_invites(self) -> None:
        async with self._sessions.begin() as session:
            await session.execute(delete(AdminInviteRow))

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
            await session.execute(
                insert(PersonalUserRow).values(user_id=user_id).on_conflict_do_nothing()
            )
            await session.delete(invite)
            return True
