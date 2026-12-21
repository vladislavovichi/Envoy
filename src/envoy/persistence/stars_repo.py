from dataclasses import asdict
from typing import Literal

from pydantic import TypeAdapter
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.payments.stars import (
    GiftIntent,
    GiftState,
    StarsCharge,
    StarsChargeState,
    valid_transition,
)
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

    async def insert_charge(self, charge: StarsCharge) -> bool:
        statement = insert(StarsChargeRow).values(**asdict(charge)).on_conflict_do_nothing()
        async with self._sessions.begin() as db:
            return await db.scalar(statement.returning(StarsChargeRow.id)) is not None

    async def replace_charge(self, before: StarsCharge, after: StarsCharge) -> bool:
        if not valid_transition(before, after):
            return False
        statement = (
            update(StarsChargeRow)
            .where(
                StarsChargeRow.id == before.id,
                StarsChargeRow.payer == before.payer,
                StarsChargeRow.amount == before.amount,
                StarsChargeRow.state == before.state,
                StarsChargeRow.telegram_charge_id.is_not_distinct_from(before.telegram_charge_id),
            )
            .values(state=after.state, telegram_charge_id=after.telegram_charge_id)
            .returning(StarsChargeRow.id)
        )
        try:
            async with self._sessions.begin() as db:
                return await db.scalar(statement) is not None
        except IntegrityError:
            return False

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

    async def insert_gift(self, intent: GiftIntent) -> bool:
        statement = insert(StarsGiftRow).values(**asdict(intent)).on_conflict_do_nothing()
        async with self._sessions.begin() as db:
            return await db.scalar(statement.returning(StarsGiftRow.key)) is not None

    async def finish_gift(self, key: str, state: Literal["sent", "failed"]) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(StarsGiftRow)
                .where(StarsGiftRow.key == key, StarsGiftRow.state == "sending")
                .values(state=state)
            )
