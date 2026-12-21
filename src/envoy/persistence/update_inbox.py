import json
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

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
                    "stop_candidate": item.stop_candidate,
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
                TelegramInboxRow.terminal.is_(False),
            )
            .order_by(TelegramInboxRow.position)
            .limit(100)
        )
        async with self._sessions() as db:
            rows = (await db.scalars(statement)).all()
        return [self._entry(row) for row in rows]

    def _entry(self, row: TelegramInboxRow) -> InboxEntry:
        assert row.payload is not None
        dialog = (
            (row.connection_id, row.chat_id)
            if row.connection_id is not None and row.chat_id is not None
            else None
        )
        payload = self._cipher.decrypt(self._key, row.payload, self._aad(row.bot_id, row.update_id))
        return InboxEntry(
            row.position,
            IncomingUpdate(row.update_id, json.loads(payload), dialog, row.stop_candidate),
            row.attempts,
            row.retry_at,
            row.failure,
            row.terminal,
        )

    async def ready(
        self, bot_id: int, now: datetime, *, priority: bool | None
    ) -> InboxEntry | None:
        row = TelegramInboxRow
        older = aliased(TelegramInboxRow)
        earlier = select(older.position).where(
            older.bot_id == bot_id,
            older.connection_id == row.connection_id,
            older.chat_id == row.chat_id,
            older.position < row.position,
            older.payload.is_not(None),
            older.terminal.is_(False),
        )
        if priority:
            earlier = earlier.where(older.stop_candidate.is_(True))
        statement = (
            select(row)
            .where(
                row.bot_id == bot_id,
                row.payload.is_not(None),
                row.terminal.is_(False),
                or_(row.retry_at.is_(None), row.retry_at <= now),
                or_(row.connection_id.is_(None), ~exists(earlier)),
            )
            .order_by(row.position)
            .limit(1)
        )
        if priority is not None:
            statement = statement.where(row.stop_candidate.is_(priority))
        async with self._sessions() as db:
            found = await db.scalar(statement)
            return self._entry(found) if found is not None else None

    async def current(self, bot_id: int, entry: InboxEntry) -> bool:
        async with self._sessions() as db:
            return (
                await db.scalar(
                    select(TelegramInboxRow.position).where(
                        TelegramInboxRow.bot_id == bot_id,
                        TelegramInboxRow.position == entry.position,
                        TelegramInboxRow.payload.is_not(None),
                        TelegramInboxRow.terminal.is_(False),
                    )
                )
                is not None
            )

    async def demote(self, bot_id: int, entry: InboxEntry) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(TelegramInboxRow)
                .where(
                    TelegramInboxRow.bot_id == bot_id,
                    TelegramInboxRow.position == entry.position,
                )
                .values(stop_candidate=False)
            )

    async def fail(
        self, bot_id: int, entry: InboxEntry, failure: str, retry_at: datetime | None
    ) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(TelegramInboxRow)
                .where(
                    TelegramInboxRow.bot_id == bot_id,
                    TelegramInboxRow.position == entry.position,
                    TelegramInboxRow.payload.is_not(None),
                    TelegramInboxRow.terminal.is_(False),
                    TelegramInboxRow.attempts == entry.attempts,
                )
                .values(
                    attempts=entry.attempts + 1,
                    retry_at=retry_at,
                    failure=failure,
                    terminal=retry_at is None,
                )
            )

    async def terminal(self, bot_id: int) -> list[tuple[int, int, str]]:
        async with self._sessions() as db:
            rows = await db.execute(
                select(
                    TelegramInboxRow.update_id,
                    TelegramInboxRow.attempts,
                    TelegramInboxRow.failure,
                )
                .where(TelegramInboxRow.bot_id == bot_id, TelegramInboxRow.terminal.is_(True))
                .order_by(TelegramInboxRow.position)
                .limit(32)
            )
            return [(update_id, attempts, failure or "") for update_id, attempts, failure in rows]

    async def replay(self, bot_id: int, update_id: int) -> bool:
        async with self._sessions.begin() as db:
            # Serialize insertion order with durable ingest.
            await db.execute(
                select(
                    func.pg_advisory_xact_lock(func.hashtextextended(f"telegram-inbox:{bot_id}", 0))
                )
            )
            position = await db.scalar(
                update(TelegramInboxRow)
                .where(
                    TelegramInboxRow.bot_id == bot_id,
                    TelegramInboxRow.update_id == update_id,
                    TelegramInboxRow.terminal.is_(True),
                )
                .values(
                    position=text("DEFAULT"),
                    terminal=False,
                    attempts=0,
                    retry_at=None,
                    failure=None,
                    received_at=func.now(),
                )
                .returning(TelegramInboxRow.position)
            )
            return position is not None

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
                    payload=None,
                    connection_id=None,
                    chat_id=None,
                    completed_at=func.now(),
                    terminal=False,
                    retry_at=None,
                    failure=None,
                )
            )
