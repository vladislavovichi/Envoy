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


async def test_retry_order_and_terminal_replay_after_restart(pg_session_factory) -> None:
    from datetime import UTC, datetime, timedelta

    cipher = ContentCipher(SeededRng(42))
    key = bytes(32)
    now = datetime.now(UTC)
    inbox = PgUpdateInbox(pg_session_factory, cipher, key)
    entries = [
        IncomingUpdate(1, {"update_id": 1}, ("conn", 1)),
        IncomingUpdate(2, {"update_id": 2}, ("conn", 1)),
        IncomingUpdate(3, {"update_id": 3}, ("conn", 2)),
    ]
    await inbox.put(123, entries)
    first = await inbox.ready(123, now, priority=False)
    assert first is not None
    assert first.update.update_id == 1
    await inbox.fail(123, first, "TransientSendError", now + timedelta(seconds=2))

    inbox = PgUpdateInbox(pg_session_factory, cipher, key)
    other = await inbox.ready(123, now, priority=False)
    assert other is not None
    assert other.update.update_id == 3
    await inbox.fail(123, other, "ValueError", None)
    assert await inbox.terminal(123) == [(3, 1, "ValueError")]
    assert await inbox.ready(123, now, priority=False) is None
    await inbox.put(123, entries)
    retry = await inbox.ready(123, now + timedelta(seconds=3), priority=False)
    assert retry is not None
    assert (retry.update.update_id, retry.attempts) == (1, 1)
    await inbox.complete(123, retry)
    assert await inbox.replay(123, 3)
    second = await inbox.ready(123, now, priority=False)
    assert second is not None
    assert second.update.update_id == 2
    await inbox.complete(123, second)
    replayed = await inbox.ready(123, now, priority=False)
    assert replayed is not None
    assert (replayed.update.update_id, replayed.attempts) == (3, 0)
