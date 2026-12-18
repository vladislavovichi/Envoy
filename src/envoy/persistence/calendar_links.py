import json

from sqlalchemy import delete, select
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
            owners = await session.scalars(select(CalendarLinkRow.owner_id))
            return tuple(OwnerId(owner) for owner in owners)

    async def get(self, owner: OwnerId) -> YandexCalendar | None:
        async with self._sessions() as session:
            row = await session.get(CalendarLinkRow, owner)
            if row is None:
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
            statement = insert(CalendarLinkRow).values(owner_id=owner, credentials=credentials)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=["owner_id"],
                    set_={"credentials": statement.excluded.credentials},
                )
            )

    @staticmethod
    def _aad(owner: OwnerId) -> bytes:
        return b"envoy-yandex-calendar:" + owner.bytes
