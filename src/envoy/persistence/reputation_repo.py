from datetime import datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.domain.ids import SessionId
from envoy.execution.reputation import ReputationEvent, ReputationKind
from envoy.persistence.models import ReputationRow

type Sessions = async_sessionmaker[AsyncSession]


class PgReputationRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def record(
        self, counterpart: str, sid: SessionId, kind: ReputationKind, at: datetime
    ) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                insert(ReputationRow)
                .values(counterpart=counterpart, session_id=sid, kind=kind, at=at)
                .on_conflict_do_nothing()
            )

    async def history(self, counterpart: str) -> list[ReputationEvent]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(ReputationRow)
                .where(ReputationRow.counterpart == counterpart)
                .order_by(ReputationRow.at)
            )
            return [ReputationEvent(cast(ReputationKind, row.kind), row.at) for row in rows]
