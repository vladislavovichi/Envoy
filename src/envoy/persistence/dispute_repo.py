from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.dispute_ports import DisputeCase, StaleCase, decode_case, encode_case
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import SessionId
from envoy.persistence.models import DisputeRow

type Sessions = async_sessionmaker[AsyncSession]


class PgDisputeRepository:
    def __init__(self, sessions: Sessions, cipher: ContentCipher, master_key: bytes) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._key = master_key

    def _decode(self, row: DisputeRow) -> DisputeCase:
        aad = b"dispute" + row.session_id.bytes
        return decode_case(self._cipher.decrypt(self._key, row.body_ciphertext, aad))

    async def get(self, sid: SessionId) -> DisputeCase | None:
        async with self._sessions() as db:
            row = await db.get(DisputeRow, sid)
            return None if row is None else self._decode(row)

    async def by_claim(self, claim_hash: bytes) -> DisputeCase | None:
        async with self._sessions() as db:
            row = await db.scalar(select(DisputeRow).where(DisputeRow.claim_hash == claim_hash))
            return None if row is None else self._decode(row)

    async def save(self, case: DisputeCase) -> DisputeCase:
        saved = replace(case, version=case.version + 1)
        aad = b"dispute" + saved.sid.bytes
        values = {
            "claim_hash": saved.claim_hash,
            "version": saved.version,
            "body_ciphertext": self._cipher.encrypt(self._key, encode_case(saved), aad),
        }
        try:
            async with self._sessions.begin() as db:
                row = await db.get(DisputeRow, saved.sid, with_for_update=True)
                if (0 if row is None else row.version) != case.version:
                    raise StaleCase(str(case.sid))
                if row is None:
                    db.add(DisputeRow(session_id=saved.sid, **values))
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
        except IntegrityError:
            raise StaleCase(str(case.sid)) from None
        return saved
