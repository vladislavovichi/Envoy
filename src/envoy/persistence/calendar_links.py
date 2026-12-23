import json

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.personal_calendar import CalendarUnavailable, YandexCalendar
from envoy.crypto.aead import ContentCipher
from envoy.domain.errors import DecryptionFailed
from envoy.domain.ids import OwnerId
from envoy.persistence.models import CalendarLinkRow


class PgCalendarLinks:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], cipher: ContentCipher, key: bytes
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._key = key

    async def owners(self) -> tuple[OwnerId, ...]:
        async with self._sessions() as session:
            owners = await session.scalars(
                select(CalendarLinkRow.owner_id).where(CalendarLinkRow.enabled)
            )
            return tuple(OwnerId(owner) for owner in owners)

    async def get(self, owner: OwnerId) -> YandexCalendar | None:
        async with self._sessions() as session:
            row = await session.get(CalendarLinkRow, owner)
            if row is None or not row.enabled:
                return None
            try:
                payload = self._cipher.decrypt(self._key, row.credentials, self._aad(owner))
                return YandexCalendar(*json.loads(payload))
            except DecryptionFailed, ValueError, TypeError:
                raise CalendarUnavailable from None

    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None:
        async with self._sessions.begin() as session:
            if calendar is None:
                await session.execute(
                    delete(CalendarLinkRow).where(CalendarLinkRow.owner_id == owner)
                )
                return
            payload = json.dumps([calendar.url, calendar.login, calendar.password]).encode()
            credentials = self._cipher.encrypt(self._key, payload, self._aad(owner))
            statement = insert(CalendarLinkRow).values(
                owner_id=owner, credentials=credentials, enabled=True
            )
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=["owner_id"],
                    set_={"credentials": statement.excluded.credentials, "enabled": True},
                )
            )

    async def configured(self, owner: OwnerId) -> bool:
        async with self._sessions() as session:
            return await session.get(CalendarLinkRow, owner) is not None

    async def set_enabled(self, owner: OwnerId, enabled: bool) -> bool:
        async with self._sessions.begin() as session:
            result = await session.scalar(
                update(CalendarLinkRow)
                .where(CalendarLinkRow.owner_id == owner)
                .values(enabled=enabled)
                .returning(CalendarLinkRow.owner_id)
            )
            return result is not None

    @staticmethod
    def _aad(owner: OwnerId) -> bytes:
        return b"envoy-yandex-calendar:" + owner.bytes
