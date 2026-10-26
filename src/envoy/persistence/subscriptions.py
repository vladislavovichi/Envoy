from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.personal_plan import Subscription
from envoy.persistence.models import SubscriptionRow


class PgSubscriptions:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, user_id: int) -> Subscription:
        async with self._sessions() as session:
            row = await session.get(SubscriptionRow, user_id)
            return Subscription() if row is None else Subscription(row.expires_at, row.balance)

    async def pay(self, user_id: int, now: datetime) -> Subscription:
        async with self._sessions.begin() as session:
            await session.execute(
                insert(SubscriptionRow).values(user_id=user_id, balance=0).on_conflict_do_nothing()
            )
            row = await session.get_one(SubscriptionRow, user_id, with_for_update=True)
            subscription = Subscription(row.expires_at, row.balance).pay(now)
            row.expires_at = subscription.expires_at
            row.balance = subscription.balance
            return subscription
