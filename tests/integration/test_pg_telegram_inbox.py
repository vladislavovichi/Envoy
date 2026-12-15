from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from envoy.crypto.aead import ContentCipher
from envoy.persistence.models import TelegramInboxRow
from envoy.persistence.update_inbox import PgUpdateInbox
from envoy.ports.rng import SeededRng
from envoy.telegram.inbox import IncomingUpdate


async def test_inbox_replay_and_stop_survive_restart(
    pg_session_factory: async_sessionmaker,
) -> None:
    cipher = ContentCipher(SeededRng(42))
    key = bytes(32)
    inbox = PgUpdateInbox(pg_session_factory, cipher, key)
    dialog = ("conn", 71)
    private = {"text": "private business text"}
    await inbox.put(
        123,
        [
            IncomingUpdate(10, private, dialog),
            IncomingUpdate(11, {"text": "another chat"}, ("conn", 72)),
            IncomingUpdate(12, {"text": "/stop"}, dialog),
            IncomingUpdate(13, {"text": "/envoy"}, dialog),
        ],
    )
    await inbox.put(456, [IncomingUpdate(10, private, dialog)])
    async with pg_session_factory() as db:
        ciphertext = await db.scalar(
            select(TelegramInboxRow.payload).filter_by(bot_id=123, update_id=10)
        )
        assert ciphertext is not None
        assert b"private business text" not in ciphertext

    restarted = PgUpdateInbox(pg_session_factory, cipher, key)
    original, _, stop, _ = await restarted.pending(123, 0)
    assert original.update.payload == private
    await restarted.complete(123, stop, supersede=True)

    restarted = PgUpdateInbox(pg_session_factory, cipher, key)
    assert [entry.update.update_id for entry in await restarted.pending(123, 0)] == [11, 12, 13]
    await restarted.complete(123, stop)
    await restarted.put(123, [original.update, stop.update])
    assert [entry.update.update_id for entry in await restarted.pending(123, 0)] == [11, 13]
    assert [entry.update.update_id for entry in await restarted.pending(456, 0)] == [10]
    async with pg_session_factory() as db:
        rows = (await db.scalars(select(TelegramInboxRow).filter_by(bot_id=123))).all()
    assert {row.update_id for row in rows if row.payload is None} == {10, 12}
