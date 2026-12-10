from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.summary_settings import SummaryOverrides
from envoy.persistence.models import SummarySettingsRow


class PgSummarySettings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self) -> SummaryOverrides:
        async with self._sessions() as session:
            row = await session.get(SummarySettingsRow, 1)
            overrides: SummaryOverrides = {}
            if row is not None:
                if row.summary_hour is not None:
                    overrides["summary_hour"] = row.summary_hour
                if row.summary_enabled is not None:
                    overrides["summary_enabled"] = row.summary_enabled
            return overrides

    async def update(self, changes: SummaryOverrides) -> None:
        if not changes:
            return
        statement = insert(SummarySettingsRow).values(id=1, **changes)
        async with self._sessions.begin() as session:
            await session.execute(
                statement.on_conflict_do_update(index_elements=["id"], set_=changes)
            )
