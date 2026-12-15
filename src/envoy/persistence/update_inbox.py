import json
from collections.abc import Sequence

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.crypto.aead import ContentCipher
from envoy.persistence.models import TelegramInboxRow
from envoy.telegram.inbox import InboxEntry, IncomingUpdate


class PgUpdateInbox:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], cipher: ContentCipher, key: bytes
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._key = key

    @staticmethod
    def _aad(bot_id: int, update_id: int) -> bytes:
        return f"telegram-inbox:{bot_id}:{update_id}".encode()

    async def put(self, bot_id: int, updates: Sequence[IncomingUpdate]) -> None:
        if not updates:
            return
        rows = []
        for item in updates:
            connection, chat = item.dialog or (None, None)
            rows.append(
                {
                    "bot_id": bot_id,
                    "update_id": item.update_id,
                    "connection_id": connection,
                    "chat_id": chat,
                    "payload": self._cipher.encrypt(
                        self._key,
                        json.dumps(item.payload).encode(),
                        self._aad(bot_id, item.update_id),
                    ),
                }
            )
        async with self._sessions.begin() as db:
            await db.execute(
                select(
                    func.pg_advisory_xact_lock(func.hashtextextended(f"telegram-inbox:{bot_id}", 0))
                )
            )
            await db.execute(insert(TelegramInboxRow).values(rows).on_conflict_do_nothing())
            await db.execute(
                text(
                    "DELETE FROM telegram_inbox WHERE bot_id = :bot_id "
                    "AND completed_at < now() - interval '2 days'"
                ),
                {"bot_id": bot_id},
            )

    async def pending(self, bot_id: int, after: int) -> list[InboxEntry]:
        statement = (
            select(TelegramInboxRow)
            .where(
                TelegramInboxRow.bot_id == bot_id,
                TelegramInboxRow.position > after,
                TelegramInboxRow.payload.is_not(None),
            )
            .order_by(TelegramInboxRow.position)
            .limit(100)
        )
        async with self._sessions() as db:
            rows = (await db.scalars(statement)).all()
        entries = []
        for row in rows:
            assert row.payload is not None
            dialog = (
                (row.connection_id, row.chat_id)
                if row.connection_id is not None and row.chat_id is not None
                else None
            )
            payload = self._cipher.decrypt(self._key, row.payload, self._aad(bot_id, row.update_id))
            entries.append(
                InboxEntry(row.position, IncomingUpdate(row.update_id, json.loads(payload), dialog))
            )
        return entries

    async def complete(self, bot_id: int, entry: InboxEntry, *, supersede: bool = False) -> None:
        statement = update(TelegramInboxRow).where(
            TelegramInboxRow.bot_id == bot_id, TelegramInboxRow.payload.is_not(None)
        )
        if supersede:
            assert entry.update.dialog is not None
            connection, chat = entry.update.dialog
            statement = statement.where(
                TelegramInboxRow.position < entry.position,
                TelegramInboxRow.connection_id == connection,
                TelegramInboxRow.chat_id == chat,
            )
        else:
            statement = statement.where(TelegramInboxRow.position == entry.position)
        async with self._sessions.begin() as db:
            await db.execute(
                statement.values(
                    payload=None, connection_id=None, chat_id=None, completed_at=func.now()
                )
            )
