from datetime import datetime

from sqlalchemy import String, cast, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.admin_invites import PAGE_SIZE, AccessRole, DirectoryUser
from envoy.persistence.models import (
    AdminInviteRow,
    BusinessConnectionRow,
    PersonalAdminRow,
    PersonalUserRow,
    SubscriptionRow,
)

# The directory may have been restored separately from roles and subscriptions.
_KNOWN_USERS = (
    select(PersonalUserRow.user_id)
    .union(
        select(PersonalAdminRow.user_id),
        select(SubscriptionRow.user_id),
        select(BusinessConnectionRow.owner_user_id).where(BusinessConnectionRow.enabled),
    )
    .subquery()
)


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
        self,
        granted: bool,
        query: str,
        exclude: frozenset[int],
        after: int,
        *,
        role: AccessRole = "admin",
    ) -> list[DirectoryUser]:
        user = PersonalUserRow
        uid = _KNOWN_USERS.c.user_id
        assigned = (
            user.app_access.is_(True)
            if role == "user"
            else uid.in_(select(PersonalAdminRow.user_id))
        )
        stmt = (
            select(uid, user.name, user.username)
            .outerjoin(user, user.user_id == uid)
            .where(uid > after, uid.not_in(exclude), assigned if granted else ~assigned)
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
            rows = await session.execute(stmt.order_by(uid).limit(PAGE_SIZE + 1))
            return [DirectoryUser(row.user_id, row.name, row.username) for row in rows]

    async def set_access(self, user_id: int, enabled: bool, *, role: AccessRole) -> bool:
        async with self._sessions.begin() as session:
            profile = await session.get(PersonalUserRow, user_id, with_for_update=True)
            if profile is None:
                uid = _KNOWN_USERS.c.user_id
                await session.execute(
                    insert(PersonalUserRow)
                    .from_select(["user_id"], select(uid).where(uid == user_id))
                    .on_conflict_do_nothing()
                )
                profile = await session.get(PersonalUserRow, user_id, with_for_update=True)
                if profile is None:
                    return False
            if role == "user":
                profile.app_access = enabled
            elif enabled:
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

    async def has_app_access(self, user_id: int) -> bool:
        async with self._sessions() as session:
            return bool(
                await session.scalar(
                    select(PersonalUserRow.app_access).where(PersonalUserRow.user_id == user_id)
                )
            )

    async def has_admin(self, user_id: int) -> bool:
        async with self._sessions() as session:
            return await session.get(PersonalAdminRow, user_id) is not None

    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None:
        async with self._sessions.begin() as session:
            session.add(AdminInviteRow(digest=digest, expires_at=expires_at, issuer_id=issuer))

    async def reset_invites(self) -> None:
        async with self._sessions.begin() as session:
            await session.execute(delete(AdminInviteRow))

    async def redeem(
        self, digest: bytes, user_id: int, now: datetime, *, role: AccessRole = "admin"
    ) -> bool:
        async with self._sessions.begin() as session:
            invite = await session.get(AdminInviteRow, digest, with_for_update=True)
            if invite is None or invite.expires_at <= now:
                return False
            if role == "user":
                granted = await session.scalar(
                    insert(PersonalUserRow)
                    .values(user_id=user_id, app_access=True)
                    .on_conflict_do_update(
                        index_elements=[PersonalUserRow.user_id],
                        set_={"app_access": True},
                        where=PersonalUserRow.app_access.is_(False),
                    )
                    .returning(PersonalUserRow.user_id)
                )
                if granted is None:
                    return False
                await session.delete(invite)
                return True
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
