import asyncio
import json

from envoy.domain.ids import owner_for_user
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessConnectionUpdate,
    CallbackUpdate,
    MessageUpdate,
)
from tests.support.harness import MandateDraftWire, build_harness
from tests.support.mandates import SLOTS, meeting_mandate

USER = 42


async def private(harness, text, user=USER, chat=None):
    await harness.feed(MessageUpdate(harness.update_id(), chat or user, user, text=text))


async def callback(harness, data, user=USER, chat=None):
    await harness.feed(CallbackUpdate(harness.update_id(), "cb", user, chat or user, 1, data))


async def connect(harness, user=USER, enabled=True):
    await harness.feed(
        BusinessConnectionUpdate(
            harness.update_id(),
            BusinessConnection(f"personal-{user}", user, user, enabled=enabled),
        )
    )


async def test_personal_start_guides_connection_and_preferences() -> None:
    harness = build_harness()
    await private(harness, "/start", chat=-100)
    assert harness.transport.sent == []
    await private(harness, "/start")
    welcome = harness.transport.sent[-1]
    assert welcome.message.chat_id == USER
    assert welcome.reply_markup.buttons[0][0].text == "Как подключить Envoy"
    await callback(harness, welcome.reply_markup.buttons[0][0].data)
    assert "Чат-боты" in harness.transport.messages[-1].text

    text = "Завтра в 12:00 в кафе"
    harness.llm.add(
        lambda data: json.loads(data).get("text") == text,
        MandateDraftWire(template="meeting", time_slots=[SLOTS[0].isoformat()], places=["cafe"]),
    )
    await private(harness, text)
    assert not harness.llm.requests
    await connect(harness)
    await private(harness, "/start")
    assert harness.transport.sent[-1].reply_markup.buttons[0][0].text == "Задать время и место"
    await private(harness, text)
    draft = harness.transport.sent[-1].reply_markup.buttons[0][0].data
    await callback(harness, draft)
    assert await harness.pipeline.stores.mandates.active(owner_for_user(USER)) is not None


async def test_personal_access_keeps_operator_routes_and_foreign_drafts_private(mocker) -> None:
    harness = build_harness()
    managed = mocker.AsyncMock()
    harness.pipeline.processor.managed = managed
    await connect(harness)
    await connect(harness, USER + 1)
    await private(harness, "/mybot")
    managed.request.assert_not_awaited()
    assert not harness.llm.requests

    mandates = harness.pipeline.stores.mandates
    draft = await mandates.save_draft(owner_for_user(USER), meeting_mandate(), b"s")
    action = f"mandate_confirm:{draft.id}"
    await callback(harness, action, USER + 1)
    await callback(harness, action, chat=-100)
    assert (await mandates.get(draft.id)).status == "draft"
    await connect(harness, enabled=False)
    await callback(harness, action)
    assert (await mandates.get(draft.id)).status == "draft"


async def test_personal_limit_holds_across_chats_and_stop_frees_a_place() -> None:
    harness = build_harness()
    await connect(harness)
    mandates = harness.pipeline.stores.mandates
    draft = await mandates.save_draft(owner_for_user(USER), meeting_mandate(), b"s")
    await callback(harness, f"mandate_confirm:{draft.id}")

    def command(chat, text="/envoy"):
        return harness.business(USER, text, chat_id=chat, connection_id=f"personal-{USER}")

    await asyncio.gather(harness.feed(command(10)), harness.feed(command(11)))
    sessions = harness.pipeline.stores.sessions
    active = await sessions.list_active()
    assert len(active) == 1
    assert any("Одна активная встреча" in text for text in harness.to_owner())
    await harness.feed(command(active[0].counterpart_chat_id, "/stop"))
    await harness.feed(command(12))
    assert [record.counterpart_chat_id for record in await sessions.list_active()] == [12]
