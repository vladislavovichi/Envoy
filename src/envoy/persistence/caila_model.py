from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.persistence.models import CailaModelRow


class PgCailaModelStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self) -> str | None:
        async with self._sessions() as session:
            row = await session.get(CailaModelRow, 1)
            return None if row is None else row.model

    async def set(self, model: str) -> None:
        statement = insert(CailaModelRow).values(id=1, model=model)
        async with self._sessions.begin() as session:
            await session.execute(
                statement.on_conflict_do_update(index_elements=["id"], set_={"model": model})
            )
