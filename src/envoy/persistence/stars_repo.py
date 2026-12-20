from dataclasses import asdict

from pydantic import TypeAdapter
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.payments.stars import GiftIntent, GiftState, StarsCharge, StarsChargeState
from envoy.persistence.models import StarsChargeRow, StarsGiftRow

type Sessions = async_sessionmaker[AsyncSession]

_CHARGE_STATE: TypeAdapter[StarsChargeState] = TypeAdapter(StarsChargeState)
_GIFT_STATE: TypeAdapter[GiftState] = TypeAdapter(GiftState)


class PgStarsStore:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def charge(self, charge_id: str) -> StarsCharge | None:
        async with self._sessions() as db:
            row = await db.get(StarsChargeRow, charge_id)
            if row is None:
                return None
            return StarsCharge(
                row.id,
                row.payer,
                row.amount,
                _CHARGE_STATE.validate_python(row.state),
                row.telegram_charge_id,
            )

    async def save_charge(self, charge: StarsCharge) -> None:
        values = asdict(charge)
        statement = insert(StarsChargeRow).values(**values)
        async with self._sessions.begin() as db:
            await db.execute(
                statement.on_conflict_do_update(index_elements=[StarsChargeRow.id], set_=values)
            )

    async def gift(self, key: str) -> GiftIntent | None:
        async with self._sessions() as db:
            row = await db.get(StarsGiftRow, key)
            if row is None:
                return None
            return GiftIntent(
                row.key,
                row.recipient,
                row.gift_id,
                row.star_count,
                _GIFT_STATE.validate_python(row.state),
                row.at,
            )

    async def save_gift(self, intent: GiftIntent) -> None:
        values = asdict(intent)
        statement = insert(StarsGiftRow).values(**values)
        async with self._sessions.begin() as db:
            await db.execute(
                statement.on_conflict_do_update(index_elements=[StarsGiftRow.key], set_=values)
            )
