from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.meeting_preferences import MeetingPreferenceOverrides
from envoy.domain.ids import OwnerId
from envoy.persistence.models import MeetingPreferencesRow


class PgMeetingPreferences:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, owner: OwnerId) -> MeetingPreferenceOverrides:
        async with self._sessions() as session:
            row = await session.get(MeetingPreferencesRow, owner)
            return {} if row is None else row.preferences

    async def update(self, owner: OwnerId, changes: MeetingPreferenceOverrides) -> None:
        if not changes:
            return
        statement = insert(MeetingPreferencesRow).values(owner_id=owner, preferences=changes)
        async with self._sessions.begin() as session:
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[MeetingPreferencesRow.owner_id],
                    set_={
                        "preferences": MeetingPreferencesRow.preferences.op("||")(
                            statement.excluded.preferences
                        )
                    },
                )
            )
