from datetime import timedelta
from unittest.mock import call

from envoy.app.personal_calendar import CalendarUnavailable
from envoy.domain.events import Decided, Escalated, Outcome
from envoy.domain.session import SessionState
from envoy.domain.telegram import MessageUpdate
from envoy.llm.ports import LanguageModel, LanguageModelError
from envoy.llm.translator import IntentWire, WireValue
from envoy.security.authorizer import Authorizer, Deny
from tests.support.harness import OWNER_USER, build_harness, propose
from tests.support.mandates import SLOTS


def test_shared_meeting_only_normalizes_unambiguous_venues() -> None:
    from envoy.app.shared_meeting import _matching_place

    choices = ("Зал А", "ЗАЛ А", "Кафе")
    assert _matching_place("зал а", choices) is None
    assert _matching_place("ЗАЛ А", choices) == "ЗАЛ А"
    assert _matching_place(" кафе ", choices) == "Кафе"


async def prepared(**kwargs):
    harness = build_harness(**kwargs)
    await harness.connect()
    await harness.activate()
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    return harness


async def test_sender_not_called_when_authorizer_denies(mocker) -> None:
    harness = await prepared()
    authorizer = mocker.create_autospec(Authorizer, instance=True)
    authorizer.authorize.return_value = Deny("test_deny")
    harness.pipeline.steps.authorizer = authorizer
    await harness.owner_in_chat("/envoy")
    to_counterpart = harness.to_counterpart()
    assert len(to_counterpart) == 1
    assert "ИИ-агент" in to_counterpart[0]
    decisions = [event for event in await harness.events() if isinstance(event, Decided)]
    assert [(d.verdict, d.reason) for d in decisions] == [("deny", "test_deny")]
    assert any("test_deny" in text for text in harness.to_owner())


async def test_authorizer_called_before_sender(mocker) -> None:
    harness = await prepared()
    order = mocker.Mock()
    real_authorize = harness.pipeline.steps.authorizer.authorize
    real_send = harness.transport.send_message

    def authorize(*args, **kwargs):
        order.authorize()
        return real_authorize(*args, **kwargs)

    async def send(chat_id, text, **kwargs):
        if kwargs.get("business_connection_id") and "когда и где" in text.lower():
            order.send()
        return await real_send(chat_id, text, **kwargs)

    mocker.patch.object(harness.pipeline.steps.authorizer, "authorize", side_effect=authorize)
    mocker.patch.object(harness.transport, "send_message", side_effect=send)
    await harness.owner_in_chat("/envoy")
    assert order.mock_calls[:2] == [call.authorize(), call.send()]


async def test_llm_not_called_for_dropped_update(mocker) -> None:
    model = mocker.create_autospec(LanguageModel, instance=True)
    harness = build_harness(model=model)
    await harness.connect()
    await harness.activate()
    await harness.counterpart("x" * 5000)
    await harness.counterpart("от бота", is_bot=True)
    await harness.counterpart(None, content_kind="other")
    model.complete.assert_not_awaited()


async def test_disclosure_sent_before_opening_question() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    texts = harness.to_counterpart()
    assert "ИИ-агент" in texts[0]
    assert "когда и где" in texts[1].lower()


async def test_translation_failure_takes_no_action_and_notifies_owner(mocker) -> None:
    model = mocker.create_autospec(LanguageModel, instance=True)
    model.complete.side_effect = LanguageModelError("down")
    harness = build_harness(model=model)
    await harness.connect()
    await harness.activate()
    await harness.counterpart("привет")
    await harness.owner_in_chat("/envoy")
    before = len(harness.to_counterpart())
    await harness.counterpart("давай завтра")
    assert len(harness.to_counterpart()) == before
    events = await harness.events()
    assert isinstance(events[-1], Escalated)
    assert events[-1].reason == "translator_failed"
    assert any("не удалось разобрать" in text for text in harness.to_owner())


async def test_rejection_does_not_depend_on_calendar(mocker) -> None:
    calendar = mocker.AsyncMock()
    calendar.busy.return_value = set()
    links = mocker.AsyncMock()
    links.get.return_value = calendar
    harness = await prepared(calendar_links=links)
    await harness.owner_in_chat("/envoy")
    calendar.busy.reset_mock(side_effect=True)
    calendar.busy.side_effect = CalendarUnavailable

    await harness.counterpart("Встреча уже не нужна", IntentWire(kind="reject"))

    assert (await harness.view()).outcome is Outcome.rejected
    calendar.busy.assert_not_awaited()


async def test_reversed_interval_asks_for_end_before_negotiating() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    start = SLOTS[0]
    await harness.counterpart(
        "В офисе с 9 до 8:30",
        IntentWire(
            kind="propose",
            values=[
                WireValue(issue="time", value=start.isoformat()),
                WireValue(issue="end", value=(start - timedelta(minutes=30)).isoformat()),
                WireValue(issue="place", value="office"),
            ],
        ),
    )
    assert "окончание" in harness.to_counterpart()[-1]
    await harness.counterpart("До 9:30")
    assert (await harness.view()).last_incoming.values["time"] == start
    assert (await harness.view()).state is SessionState.AGREED


async def test_high_daily_token_usage_does_not_block_the_next_meeting() -> None:
    harness = await prepared()
    day = harness.clock.now().date()
    await harness.pipeline.stores.usage.add(day, 2_000_000)
    await harness.owner_in_chat("/envoy")
    await harness.counterpart("офис в 9", propose(SLOTS[0].isoformat(), "office"))
    assert (await harness.view()).state is SessionState.AGREED
    assert await harness.pipeline.stores.usage.add(day, 0) > 2_000_000


async def test_unclear_thrice_escalates_notify() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    before = len(harness.to_counterpart())
    for index in range(3):
        await harness.counterpart(f"хм {index}", IntentWire(kind="unclear", missing=["time"]))
    texts = harness.to_counterpart()[before:]
    assert len(texts) == 2
    assert all(text.startswith("Уточните") for text in texts)
    events = await harness.events()
    assert isinstance(events[-1], Escalated)
    assert events[-1].reason == "counterpart_unclear"
    assert any("трижды" in text for text in harness.to_owner())


async def test_topic_unavailable_falls_back_to_plain_chat() -> None:
    harness = await prepared(topics=False)
    await harness.owner_in_chat("/envoy")
    record = await harness.session()
    assert record.topic_id is None
    assert all(sent.thread_id is None for sent in harness.transport.sent)
    assert (await harness.view()).state is SessionState.NEGOTIATING


async def test_owner_stop_closes_rejected() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    await harness.owner_in_chat("/stop")
    view = await harness.view()
    assert (view.state, view.outcome) == (SessionState.CLOSED, Outcome.rejected)
    assert await harness.pipeline.stores.scheduler.pending((await harness.session()).id) == []


async def test_owner_own_message_never_triggers_negotiation(mocker) -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    requests = len(harness.llm.requests)
    before = len(harness.to_counterpart())
    await harness.owner_in_chat("привет, это я сам пишу")
    assert len(harness.llm.requests) == requests
    assert len(harness.to_counterpart()) == before


async def test_no_active_mandate_tells_owner_and_opens_nothing() -> None:
    harness = build_harness()
    await harness.connect()
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.owner_in_chat("/envoy")
    assert await harness.session() is None
    assert "Сохраните условия" in harness.to_owner()[-1]
    assert harness.to_counterpart() == []


async def test_cancelled_mandate_keeps_current_chat_but_blocks_the_next_session() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    session = await harness.session()
    assert await harness.pipeline.stores.mandates.cancel(session.owner_id, session.mandate_id)
    await harness.counterpart("когда?", IntentWire(kind="unclear", missing=["time"]))
    assert harness.to_counterpart()[-1].startswith("Уточните")
    await harness.owner_in_chat("/stop")
    await harness.owner_in_chat("/envoy")
    assert await harness.pipeline.stores.sessions.list_active() == []
    assert "Сохраните условия" in harness.to_owner()[-1]


async def test_second_envoy_in_same_chat_does_not_open_twice() -> None:
    harness = await prepared()
    await harness.owner_in_chat("/envoy")
    await harness.owner_in_chat("/envoy")
    assert len(await harness.pipeline.stores.sessions.list_active()) == 1
    assert "уже согласовывает встречу" in harness.to_owner()[-1]


async def test_start_routes_to_owner_or_personal_onboarding() -> None:
    harness = build_harness()
    await harness.private("/start")
    await harness.feed(MessageUpdate(harness.update_id(), 99, 99, text="/start"))
    owner, personal = harness.transport.sent
    assert owner.message.chat_id == OWNER_USER
    assert "Конфиденциальность" in owner.message.text
    assert personal.message.chat_id == 99
    assert personal.reply_markup.buttons[0][0].data == "personal:setup"


def test_meeting_duration_counts_elapsed_minutes_across_clock_changes() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from envoy.app.meeting_details import offer_minutes, with_offer_duration
    from envoy.domain.offer import Offer

    zone = ZoneInfo("Europe/Berlin")
    for month, day, hour in ((3, 29, 1), (10, 25, 2)):
        start = datetime(2026, month, day, hour, 30, tzinfo=zone)
        end = start.astimezone(UTC) + timedelta(hours=1)
        offer = Offer(values={"time": start})
        assert with_offer_duration(offer, 60).values["end"] == end
        assert offer_minutes(Offer(values={"time": start, "end": end.astimezone(zone)})) == 60
