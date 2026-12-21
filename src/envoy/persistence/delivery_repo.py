from pydantic import TypeAdapter
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.delivery import Delivery, DeliveryState
from envoy.persistence.models import TelegramDeliveryRow

_STATE: TypeAdapter[DeliveryState] = TypeAdapter(DeliveryState)


class PgDeliveryStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def ensure(self, key: str) -> Delivery:
        async with self._sessions.begin() as db:
            await db.execute(
                insert(TelegramDeliveryRow)
                .values(key=key, state="pending", message_id=0)
                .on_conflict_do_nothing()
            )
            row = await db.get(TelegramDeliveryRow, key)
            assert row is not None
            return Delivery(_STATE.validate_python(row.state), row.message_id)

    async def claim(self, key: str, expected: DeliveryState) -> bool:
        async with self._sessions.begin() as db:
            return (
                await db.scalar(
                    update(TelegramDeliveryRow)
                    .where(TelegramDeliveryRow.key == key, TelegramDeliveryRow.state == expected)
                    .values(state="sending")
                    .returning(TelegramDeliveryRow.key)
                )
                is not None
            )

    async def resolve(self, key: str, delivery: Delivery) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(TelegramDeliveryRow)
                .where(TelegramDeliveryRow.key == key, TelegramDeliveryRow.state == "sending")
                .values(state=delivery.state, message_id=delivery.message_id)
            )
