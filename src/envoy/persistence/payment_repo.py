from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.deposit_ports import DepositRecord, StaleDeposit, decode_record, encode_record
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import SessionId
from envoy.execution.deposit import next_due
from envoy.persistence.models import DepositRow, PaymentEventRow

type Sessions = async_sessionmaker[AsyncSession]


class PgDepositRepository:
    def __init__(self, sessions: Sessions, cipher: ContentCipher, master_key: bytes) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._key = master_key

    @staticmethod
    def _aad(sid: SessionId, payer: int) -> bytes:
        return sid.bytes + payer.to_bytes(8, "big", signed=True)

    def _decode(self, row: DepositRow) -> DepositRecord:
        aad = self._aad(SessionId(row.session_id), row.payer)
        return decode_record(self._cipher.decrypt(self._key, row.body_ciphertext, aad))

    async def get(self, sid: SessionId, payer: int) -> DepositRecord | None:
        async with self._sessions() as db:
            row = await db.get(DepositRow, (sid, payer))
            return None if row is None else self._decode(row)

    async def by_charge(self, charge_id: str) -> DepositRecord | None:
        async with self._sessions() as db:
            row = await db.scalar(select(DepositRow).where(DepositRow.charge_id == charge_id))
            return None if row is None else self._decode(row)

    async def for_session(self, sid: SessionId) -> list[DepositRecord]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(DepositRow).where(DepositRow.session_id == sid).order_by(DepositRow.payer)
            )
            return [self._decode(row) for row in rows]

    async def due(self, now: datetime) -> list[DepositRecord]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(DepositRow)
                .where(DepositRow.next_due.is_not(None), DepositRow.next_due <= now)
                .order_by(DepositRow.next_due, DepositRow.session_id, DepositRow.payer)
            )
            return [self._decode(row) for row in rows]

    async def unreported(self) -> list[DepositRecord]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(DepositRow)
                .where(DepositRow.unreported.is_(True))
                .order_by(DepositRow.session_id, DepositRow.payer)
            )
            return [self._decode(row) for row in rows]

    async def event_seen(self, event_id: str) -> bool:
        async with self._sessions() as db:
            return await db.get(PaymentEventRow, event_id) is not None

    async def save(self, record: DepositRecord, *, event_id: str | None = None) -> DepositRecord:
        saved = replace(record, version=record.version + 1)
        payer = saved.deposit.payer
        body = self._cipher.encrypt(self._key, encode_record(saved), self._aad(saved.sid, payer))
        values = {
            "charge_id": saved.charge_id,
            "unreported": saved.unreported,
            "next_due": next_due(saved.deposit),
            "version": saved.version,
            "body_ciphertext": body,
        }
        try:
            async with self._sessions.begin() as db:
                row = await db.get(DepositRow, (saved.sid, payer), with_for_update=True)
                if (0 if row is None else row.version) != record.version:
                    raise StaleDeposit(str(record.sid))
                if row is None:
                    db.add(DepositRow(session_id=saved.sid, payer=payer, **values))
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
                if event_id is not None:
                    await db.execute(
                        insert(PaymentEventRow)
                        .values(provider_event_id=event_id, session_id=saved.sid)
                        .on_conflict_do_nothing()
                    )
        except IntegrityError:
            raise StaleDeposit(str(record.sid)) from None
        return saved
