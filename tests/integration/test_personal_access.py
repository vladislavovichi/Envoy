import asyncio
import json
from datetime import timedelta

import pytest

from envoy.app.personal_calendar import CalendarUnavailable, InMemoryCalendarLinks, YandexCalendar
from envoy.domain.ids import owner_for_user
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessConnectionUpdate,
    CallbackUpdate,
    MessageUpdate,
    TextEntity,
)
from envoy.llm.translator import IntentWire
from tests.support.harness import MandateDraftWire, build_harness, propose
from tests.support.mandates import SLOTS, meeting_mandate
from tests.support.widgets import ESCALATION

USER = 42


async def private(harness, text, user=USER, chat=None):
    await harness.feed(MessageUpdate(harness.update_id(), chat or user, user, text=text))


async def callback(harness, data, user=USER, chat=None, *, message_id=1):
    await harness.feed(
        CallbackUpdate(harness.update_id(), "cb", user, chat or user, message_id, data)
    )


async def connect(harness, user=USER, enabled=True, *, connection_id=None, rights=None):
    await harness.feed(
        BusinessConnectionUpdate(
            harness.update_id(),
            BusinessConnection(
                connection_id or f"personal-{user}", user, user, rights or {}, enabled
            ),
        )
    )


async def test_personal_start_guides_connection_and_preferences() -> None:
    harness = build_harness()
    await private(harness, "/start", chat=-100)
    assert harness.transport.sent == []
    await private(harness, "/start")
    welcome = harness.transport.sent[-1]
    assert welcome.message.chat_id == USER
    assert welcome.reply_markup.buttons[0][0].text == "Подключить Envoy"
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
    await callback(
        harness, "personal:meetings", message_id=harness.transport.sent[-1].message.message_id
    )
    assert harness.transport.sent[-1].reply_markup.buttons[0][0].text == "Задать время и место"
    await private(harness, text)
    draft = harness.transport.sent[-1].reply_markup.buttons[0][0].data
    await callback(harness, draft)
    assert await harness.pipeline.stores.mandates.active(owner_for_user(USER)) is not None
    await private(harness, "/start")
    await callback(
        harness, "personal:meetings", message_id=harness.transport.sent[-1].message.message_id
    )
    assert harness.transport.sent[-1].reply_markup.buttons[0][0].text == "Изменить время и место"


async def test_personal_cabinet_navigates_without_new_messages() -> None:
    harness = build_harness()
    await connect(harness)
    await private(harness, "/menu")
    home = harness.transport.sent[-1]
    assert [button.data for row in home.reply_markup.buttons for button in row] == [
        "personal:meetings",
        "personal:settings",
    ]

    for action, title in (
        ("meetings", "Встречи"),
        ("preferences", "Условия встречи"),
        ("meetings", "Встречи"),
        ("home", "Личный кабинет"),
        ("settings", "Настройки"),
        ("setup", "Подключение"),
        ("home", "Личный кабинет"),
    ):
        await callback(harness, f"personal:{action}")
        assert len(harness.transport.messages) == 1
        assert harness.transport.messages[0].message_id == home.message.message_id
        assert harness.transport.messages[0].text.startswith(title)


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


@pytest.mark.parametrize("view", ["text", "widget"])
async def test_personal_user_can_confirm_a_meeting_and_receive_a_confirmation(view) -> None:
    harness = build_harness(owner_view=view)
    await connect(harness)
    mandate = meeting_mandate(escalation={"always": ["accept_deal"]})
    draft = await harness.pipeline.stores.mandates.save_draft(owner_for_user(USER), mandate, b"s")
    await callback(harness, f"mandate_confirm:{draft.id}")

    connection = {"connection_id": f"personal-{USER}", "chat_id": 10}
    await harness.counterpart("Привет", **connection)
    await harness.feed(harness.business(USER, "/envoy", **connection))
    await harness.counterpart(
        "офис в девять", propose(SLOTS[0].isoformat(), "office"), **connection
    )
    if view == "text":
        card = harness.transport.sent[-1]
        assert card.message.chat_id == USER
        assert card.reply_markup.buttons[0][0].text == "Подтвердить встречу"
        assert harness.transport.message_entities[card.message.message_id][0].type == "bold"
        await callback(harness, card.reply_markup.buttons[0][0].data)
    else:
        card = harness.widgets_of(ESCALATION)[0]
        cause = json.loads(card.state)["cause"]
        await harness.widget_query(f"a:{cause}", card.message.message_id, user_id=USER)
        assert harness.widget_answers()[-1] == "ok"
    assert not harness.transport.checklists
    assert [
        r.message.chat_id
        for r in harness.transport.sent
        if r.message.text.startswith("Договорились")
    ] == [10]


async def test_read_only_connection_cannot_start_a_meeting_and_disconnect_frees_slot() -> None:
    harness = build_harness()
    await connect(harness, rights={"can_reply": False})
    await private(harness, "/start")
    assert "разрешение отвечать" in harness.transport.messages[-1].text
    mandates = harness.pipeline.stores.mandates
    draft = await mandates.save_draft(owner_for_user(USER), meeting_mandate(), b"s")
    await callback(harness, f"mandate_confirm:{draft.id}")

    def command(chat, connection_id):
        return harness.business(USER, "/envoy", chat_id=chat, connection_id=connection_id)

    sessions = harness.pipeline.stores.sessions
    old_connection = f"personal-{USER}"
    await harness.feed(command(10, old_connection))
    assert await sessions.count_active(owner_for_user(USER)) == 0
    await connect(harness)
    await harness.feed(command(10, old_connection))
    assert await sessions.count_active(owner_for_user(USER)) == 1
    await connect(harness, enabled=False)
    await connect(harness, connection_id="replacement")
    await harness.feed(command(11, "replacement"))
    assert [record.connection_id for record in await sessions.list_active()] == ["replacement"]


async def test_subscription_unlocks_personal_bot_and_expires() -> None:
    miniapp_url = "https://envoy.example.org/app/"
    harness = build_harness(paid=True, owner_ids=frozenset({USER + 1}), miniapp_url=miniapp_url)
    await connect(harness)
    await private(harness, "/start")
    assert "199 ₽" in harness.transport.messages[-1].text
    await private(harness, "Завтра в 12:00 в кафе")
    assert not harness.llm.requests

    message_id = harness.transport.messages[-1].message_id
    await asyncio.gather(
        callback(harness, "personal:pay", message_id=message_id),
        callback(harness, "personal:pay", message_id=message_id),
    )
    assert "Подписка активна" in harness.transport.messages[-1].text
    assert "Баланс — 0 ₽" in harness.transport.messages[-1].text
    await callback(harness, "personal:meetings", message_id=message_id)
    assert harness.transport.messages[-1].text.startswith("Встречи")
    mandates = harness.pipeline.stores.mandates
    text = "Завтра в 12:00 в кафе"
    harness.llm.add(
        lambda data: json.loads(data).get("text") == text,
        MandateDraftWire(template="meeting", time_slots=[SLOTS[0].isoformat()], places=["cafe"]),
    )
    await private(harness, text)
    await callback(harness, harness.transport.sent[-1].reply_markup.buttons[0][0].data)
    assert await mandates.active(owner_for_user(USER)) is not None
    await private(harness, "/draft")
    assert (
        harness.transport.sent[-1].reply_markup.buttons[0][0].web_app_url == miniapp_url + "#draft"
    )
    await harness.feed(
        harness.business(USER, "/envoy", chat_id=10, connection_id=f"personal-{USER}")
    )
    assert [
        record.counterpart_chat_id
        for record in await harness.pipeline.stores.sessions.list_active()
    ] == [10]
    await harness.feed(
        harness.business(USER, "/invite", chat_id=10, connection_id=f"personal-{USER}")
    )
    assert any(
        item.message.chat_id == 10 and "/authorize" in item.message.text
        for item in harness.transport.sent
    )
    await harness.feed(
        harness.business(USER, "/stop", chat_id=10, connection_id=f"personal-{USER}")
    )

    harness.clock.advance(timedelta(days=32))
    await harness.feed(
        harness.business(USER, "/envoy", chat_id=11, connection_id=f"personal-{USER}")
    )
    assert await harness.pipeline.stores.sessions.list_active() == []
    message_id = harness.transport.messages[-1].message_id
    await callback(harness, "personal:meetings", message_id=message_id)
    assert "199 ₽" in harness.transport.messages[-1].text
    assert "Оплатить" in harness.transport.sent[-1].reply_markup.buttons[0][0].text
    await callback(harness, "personal:subscription", USER + 1)
    assert "Доступ администратора" in harness.transport.messages[-1].text


async def test_admin_can_issue_a_private_single_use_invitation() -> None:
    admin = USER + 1
    harness = build_harness(paid=True, owner_ids=frozenset({admin}))
    await private(harness, "/menu", admin)
    admin_menu_id = harness.transport.messages[-1].message_id
    await callback(
        harness,
        "personal:settings",
        admin,
        message_id=admin_menu_id,
    )
    buttons = harness.transport.sent[-1].reply_markup.buttons
    invite = next(button for row in buttons for button in row if "Админ-приглашение" in button.text)
    await callback(harness, invite.data, admin, chat=-100)
    assert "/start admin_" not in harness.transport.messages[-1].text
    await callback(harness, invite.data, admin, message_id=admin_menu_id)
    command = next(
        line
        for line in harness.transport.messages[-1].text.splitlines()
        if line.startswith("/start admin_")
    )
    await private(harness, command, USER, chat=-100)
    code = command.split()[1]
    copy = f"/start\t{code}"

    async def redeem(user):
        await harness.feed(
            MessageUpdate(
                harness.update_id(),
                user,
                user,
                text=copy,
                entities=(TextEntity("bank_card_number", len("/start\t"), len(code)),),
            )
        )

    await asyncio.gather(redeem(USER), redeem(USER + 2))
    for user in (USER, USER + 2):
        await private(harness, "/menu", user)
    responses = [message.text for message in harness.transport.messages[-2:]]
    assert sum(text.startswith("Личный кабинет") for text in responses) == 1
    assert sum(text.startswith("Подписка Envoy") for text in responses) == 1
    subscriber = harness.transport.messages[-2 if responses[0].startswith("Подписка") else -1]
    await callback(harness, "personal:pay", subscriber.chat_id, message_id=subscriber.message_id)
    await callback(harness, invite.data, subscriber.chat_id, message_id=subscriber.message_id)
    assert "/start admin_" not in harness.transport.messages[-1].text

    await callback(harness, invite.data, admin, message_id=admin_menu_id)
    expired = next(
        line
        for line in harness.transport.messages[admin_menu_id - 1].text.splitlines()
        if line.startswith("/start admin_")
    )
    harness.clock.advance(timedelta(days=1))
    await private(harness, expired, USER + 3)
    await private(harness, "/menu", USER + 3)
    assert harness.transport.messages[-1].text.startswith("Подписка Envoy")


async def test_calendar_excludes_busy_slots_and_rechecks_after_offer(mocker) -> None:
    links = InMemoryCalendarLinks()
    harness = build_harness(calendar_links=links)
    await connect(harness)
    owner = owner_for_user(USER)
    calendars = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    busy = mocker.patch.object(
        YandexCalendar, "busy", side_effect=[set(), {SLOTS[0]}, {SLOTS[0], SLOTS[1]}]
    )
    await links.set(owner, calendars)
    mandates = harness.pipeline.stores.mandates
    draft = await mandates.save_draft(owner, meeting_mandate(), b"s")
    await callback(harness, f"mandate_confirm:{draft.id}")
    connection = {"connection_id": f"personal-{USER}", "chat_id": 10}
    await harness.counterpart("Привет", **connection)
    await harness.feed(harness.business(USER, "/envoy", **connection))
    await harness.counterpart(
        "офис в девять", propose(SLOTS[0].isoformat(), "office"), **connection
    )
    first = (await harness.view()).last_outgoing
    assert first is not None
    assert first.values["time"] == SLOTS[1]

    await harness.counterpart("Подходит", IntentWire(kind="accept"), **connection)
    view = await harness.view()
    assert view.last_outgoing is not None
    assert view.last_outgoing.values["time"] == SLOTS[2]
    assert not harness.transport.checklists
    assert busy.await_count == 3


async def test_calendar_timeout_does_not_consume_approval(mocker) -> None:
    links = InMemoryCalendarLinks()
    harness = build_harness(calendar_links=links)
    await connect(harness)
    owner = owner_for_user(USER)
    await links.set(
        owner,
        YandexCalendar(
            "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
            "user@yandex.ru",
            "app-password",
        ),
    )
    mocker.patch.object(
        YandexCalendar, "busy", side_effect=[set(), set(), CalendarUnavailable(), set()]
    )
    mandates = harness.pipeline.stores.mandates
    draft = await mandates.save_draft(
        owner, meeting_mandate(escalation={"always": ["accept_deal"]}), b"s"
    )
    await callback(harness, f"mandate_confirm:{draft.id}")
    connection = {"connection_id": f"personal-{USER}", "chat_id": 10}
    await harness.counterpart("Привет", **connection)
    await harness.feed(harness.business(USER, "/envoy", **connection))
    await harness.counterpart(
        "офис в девять", propose(SLOTS[0].isoformat(), "office"), **connection
    )
    pending = (await harness.view()).pending
    assert pending is not None

    await callback(harness, f"approve:{pending.cause}")
    assert (await harness.view()).pending == pending
    assert not harness.transport.checklists

    await callback(harness, f"approve:{pending.cause}")
    assert (await harness.view()).pending is None
    assert (await harness.view()).agreed is not None
    assert not harness.transport.checklists


@pytest.mark.parametrize("invited", [False, True])
async def test_admin_can_open_the_personal_cabinet_and_create_a_meeting_draft(invited) -> None:
    first_admin = USER + 1 if invited else USER
    editor_url = "https://envoy.example.org/app/"
    harness = build_harness(paid=True, owner_ids=frozenset({first_admin}), miniapp_url=editor_url)
    if invited:
        await callback(harness, "personal:admin_invite", first_admin)
        command = harness.transport.messages[-1].text.splitlines()[-1]
        await private(harness, command)
    await connect(harness)
    await private(harness, "/start")
    cabinet = harness.transport.sent[-1]
    assert cabinet.message.text.startswith("Личный кабинет")
    assert any(
        button.data == "personal:meetings" for row in cabinet.reply_markup.buttons for button in row
    )

    await private(harness, "/draft")
    assert (
        harness.transport.sent[-1].reply_markup.buttons[0][0].web_app_url == editor_url + "#draft"
    )
    text = "Завтра в 12:00 в кафе"
    harness.llm.add(
        lambda data: json.loads(data).get("text") == text,
        MandateDraftWire(template="meeting", time_slots=[SLOTS[0].isoformat()], places=["cafe"]),
    )
    await private(harness, text)
    await callback(harness, harness.transport.sent[-1].reply_markup.buttons[0][0].data)
    await harness.feed(
        harness.business(USER, "/envoy", chat_id=10, connection_id=f"personal-{USER}")
    )
    assert [
        record.counterpart_chat_id
        for record in await harness.pipeline.stores.sessions.list_active()
    ] == [10]
    await harness.feed(
        harness.business(USER, "/stop", chat_id=10, connection_id=f"personal-{USER}")
    )
    assert await harness.pipeline.stores.sessions.list_active() == []
