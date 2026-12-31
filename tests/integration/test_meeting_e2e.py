import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web

from envoy.app.bootstrap import build_application, default_registries
from envoy.app.personal_calendar import YandexCalendar
from envoy.app.session_flow import session_id_for
from envoy.app.settings import Settings
from envoy.domain.events import OwnerResolved
from envoy.domain.ids import owner_for_user
from envoy.domain.session import SessionState, fold
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessConnectionUpdate,
    BusinessMessageUpdate,
    CallbackUpdate,
    MessageUpdate,
    WidgetQueryUpdate,
)
from envoy.llm.translator import (
    IntentWire,
    MandateDraftWire,
    SharedMeetingProposal,
    SharedMeetingTerms,
    WireValue,
    build_meeting_mandate,
)
from envoy.mandate.schema import CalendarSchedule, Cmp, Requires
from envoy.ports.clock import FixedClock
from envoy.ports.registry import Registry
from envoy.telegram.memory import FakeTransport
from tests.support.caila import tool_response
from tests.support.harness import MEETING_START, message_is
from tests.support.mandates import meeting_mandate
from tests.support.scripted_llm import ScriptedLanguageModel

OWNER, COUNTERPART, CONNECTION = 1, 2, "conn"
PHASE1_EVENTS = [
    "SessionOpened",
    "MandateAttested",
    "Disclosed",
    "Decided",
    "Delivered",
    "IntentParsed",
    "Decided",
    "Delivered",
    "IntentParsed",
    "Decided",
    "Delivered",
    "IntentParsed",
    "Decided",
    "Escalated",
    "OwnerResolved",
    "Decided",
    "Delivered",
]


def settings(**kwargs) -> Settings:
    return Settings(
        _env_file=None,
        agent_key="11" * 32,
        master_key="22" * 32,
        global_rate=10000,
        per_chat_rate=10000,
        owner_ids=frozenset({OWNER}),
        default_timezone="UTC",
        **kwargs,
    )


class Driver:
    def __init__(self, app, transport: FakeTransport) -> None:
        self.app = app
        self.transport = transport
        self.update = 500

    async def feed(self, update) -> None:
        await self.app.pipeline.processor.process(update)

    def next_id(self) -> int:
        self.update += 1
        return self.update

    async def business(self, user: int, text: str | None = None, **extra) -> None:
        identity = self.next_id()
        await self.feed(
            BusinessMessageUpdate(
                identity, CONNECTION, COUNTERPART, user, message_id=identity, text=text, **extra
            )
        )

    async def callback(self, data: str) -> None:
        await self.feed(CallbackUpdate(self.next_id(), f"cb{self.update}", OWNER, OWNER, 1, data))

    async def widget(self, data: str, message_id: int) -> None:
        identity = self.next_id()
        await self.feed(
            WidgetQueryUpdate(
                identity, f"wq{identity}", OWNER, OWNER, message_id, data, datetime.now(UTC)
            )
        )

    async def approve(self, owner_view: str) -> None:
        if owner_view == "text":
            card = next(r for r in reversed(self.transport.sent) if r.reply_markup and r.thread_id)
            await self.callback(card.reply_markup.buttons[0][0].data)
            return
        card = next(r for r in self.transport.widgets.values() if r.allow_queries)
        cause = json.loads(card.state)["cause"]
        await self.widget(f"a:{cause}", card.message.message_id)
        assert self.transport.widget_answers[-1][1] == "ok"

    def counterpart_texts(self) -> list[str]:
        return [r.message.text for r in self.transport.sent if r.business_connection_id]


def build(model=None, *, start: datetime | None = None, transport=None, **kwargs):
    kwargs.setdefault("journal_store", "memory")
    kwargs.setdefault("miniapp_url", None)
    transport = FakeTransport() if transport is None else transport
    registries = default_registries()
    if start is not None:
        registries = replace(registries, clocks=Registry())
        registries.clocks.register("system", lambda: FixedClock(start))
    registries.senders.register("memory-transport", lambda **_: transport)
    registries.sources.register("memory-transport", lambda sender: sender)
    registries.surfaces.register("memory-transport", lambda sender: sender)
    registries.widgets.register("memory-transport", lambda sender: sender)
    app = build_application(
        settings(telegram_transport="memory-transport", **kwargs),
        registries=registries,
        model=model,
    )
    return Driver(app, transport)


@pytest.mark.parametrize("owner_view", ["text", None], ids=["text", "default-widget"])
async def test_meeting_scenario_confirms_without_a_checklist(owner_view, unused_tcp_port) -> None:
    llm = ScriptedLanguageModel()
    expected_view = owner_view or "widget"
    driver = build(
        start=MEETING_START,
        model=llm,
        **({"owner_view": owner_view} if owner_view is not None else {}),
        miniapp_url="https://envoy.example/app/?lang=ru#draft",
        miniapp_port=unused_tcp_port,
        bot_token="123456:TEST",
    )
    mandate = build_meeting_mandate(
        MandateDraftWire(
            template="meeting",
            time_slots=["2026-12-03T10:00:00+00:00", "2026-12-03T12:00:00+00:00"],
            places=["офис", "кафе"],
            excluded_places=["вокзал"],
            max_rounds=4,
            confirm_before_agreeing=True,
        ),
        "UTC",
    )
    llm.add(message_is("Здравствуйте"), IntentWire(kind="unclear"))
    llm.add(
        message_is("Давайте в кафе в 12"),
        IntentWire(
            kind="propose",
            meeting_title="Обсуждение проекта",
            values=[
                WireValue(issue="time", value="2026-12-03T12:00:00+00:00"),
                WireValue(issue="place", value="кафе"),
            ],
        ),
    )
    llm.add(message_is("Ладно, согласен на ваш вариант"), IntentWire(kind="accept"))
    try:
        await driver.feed(MessageUpdate(driver.next_id(), OWNER, OWNER, text="/start"))
        assert driver.transport.sent[-1].reply_markup.buttons[0][0].web_app_url
        store = driver.app.pipeline.stores.mandates
        owner = owner_for_user(OWNER)
        draft = await store.save_draft(owner, mandate, b"s" * 32)
        await store.activate_signed(owner, draft.id, None, b"signature")
        await driver.feed(
            BusinessConnectionUpdate(driver.next_id(), BusinessConnection(CONNECTION, OWNER, OWNER))
        )
        await driver.business(COUNTERPART, "Здравствуйте")
        await driver.business(OWNER, "/envoy")
        assert "ИИ-агент" in driver.counterpart_texts()[0]
        assert "Сколько времени" in driver.counterpart_texts()[-1]
        await driver.business(COUNTERPART, "Давайте в кафе в 12")
        assert "Сколько времени" in driver.counterpart_texts()[-1]
        await driver.business(COUNTERPART, "45 минут")
        assert "Предложенное место не подходит" in driver.counterpart_texts()[-1]
        assert "Время — 03.12.2026 12:00" in driver.counterpart_texts()[-1]
        assert "Окончание — 03.12.2026 12:45" in driver.counterpart_texts()[-1]
        assert "Место — офис" in driver.counterpart_texts()[-1]
        await driver.business(COUNTERPART, "Ладно, согласен на ваш вариант")
        await driver.approve(expected_view)
        assert driver.counterpart_texts()[-1].startswith("Договорились")
        assert "Обсуждение проекта" in driver.counterpart_texts()[-1]
        assert not driver.transport.checklists
        notice = next(
            r for r in driver.transport.sent if r.message.text.startswith("Встреча согласована")
        )
        assert notice.reply_markup.rich
        assert "Почему выбран вариант — " in notice.message.text
        assert "полезности" in notice.message.text
        assert all("Почему выбран вариант" not in text for text in driver.counterpart_texts())
        assert not notice.reply_markup.allow_fallback
        assert (
            notice.reply_markup.buttons[0][0].web_app_url
            == "https://envoy.example/app/?lang=ru&view=meetings"
        )
        await driver.business(OWNER, content_kind="service", done_task_ids=(1,))
        await driver.business(COUNTERPART, content_kind="service", done_task_ids=(2,))
        sessions = driver.app.pipeline.stores.sessions
        record = await sessions.get(next(iter(sessions._records)))
        events = await driver.app.pipeline.stores.journal.events(record.id)
        view = fold(events)
        assert view.state is SessionState.AGREED
        assert view.agreed.values == {
            "time": datetime(2026, 12, 3, 12, tzinfo=UTC),
            "end": datetime(2026, 12, 3, 12, 45, tzinfo=UTC),
            "place": "офис",
        }
        assert not view.commitments_done
        resolved = [event for event in events if isinstance(event, OwnerResolved)]
        assert [event.resolution for event in resolved] == ["approved"]
        assert [type(event).__name__ for event in events] == PHASE1_EVENTS
        assert all(
            r.message.chat_id == COUNTERPART
            for r in driver.transport.sent
            if r.business_connection_id
        )
        assert all(r.message.chat_id == OWNER for r in driver.transport.widgets.values())
        assert bool(driver.transport.widgets) is (expected_view == "widget")
        confirmation = next(
            item for item in driver.transport.sent if item.message.text.startswith("Договорились")
        )
        assert "Длительность — 45 мин" in confirmation.message.text
        if expected_view == "widget":
            button = confirmation.reply_markup.buttons[0][0]
            code = button.url.split("?start=")[1]
            assert code == f"meeting_{record.id.hex}"
            command = f"/start {code}"
            before = len(driver.transport.widgets)
            await driver.feed(MessageUpdate(driver.next_id(), OWNER, OWNER, text=command))
            assert len(driver.transport.widgets) == before
            assert driver.transport.sent[-1].message.text == "Эта встреча больше недоступна."
            await driver.feed(
                MessageUpdate(driver.next_id(), COUNTERPART, COUNTERPART, text=command)
            )
            copy = next(
                widget
                for widget in driver.transport.widgets.values()
                if widget.message.chat_id == COUNTERPART
            )
            assert not copy.allow_queries
            assert copy.caption == confirmation.message.text
            assert "Место — офис" in json.loads(copy.state)["details"]
            driver.transport.widgets_available = False
            await driver.feed(
                MessageUpdate(driver.next_id(), COUNTERPART, COUNTERPART, text=command)
            )
            assert driver.transport.sent[-1].message.text == confirmation.message.text
        else:
            assert confirmation.reply_markup is None
        entries = await driver.app.reader.read(record.id)
        driver.app.verifier.verify(entries, {entries[0].author: driver.app.public_key})

        await driver.callback(notice.reply_markup.buttons[1][0].data)
        assert not await driver.app.pipeline.execution.upcoming(owner)
        assert not await driver.app.pipeline.stores.scheduler.pending(record.id)
        cancellation = next(
            item for item in reversed(driver.transport.sent) if item.message.chat_id == COUNTERPART
        )
        assert "отменена" in cancellation.message.text
        assert cancellation.business_connection_id is None
        if expected_view == "widget":
            await driver.feed(
                MessageUpdate(driver.next_id(), COUNTERPART, COUNTERPART, text=command)
            )
            assert driver.transport.sent[-1].message.text == "Эта встреча больше недоступна."
    finally:
        await driver.app.close()


async def test_application_uses_caila_for_counterpart_messages(
    aiohttp_server, monkeypatch, tmp_path
) -> None:
    calls = []

    async def messages(request: web.Request) -> web.Response:
        calls.append((request.headers["Authorization"], await request.json()))
        return web.json_response(
            tool_response(
                json.dumps(
                    {
                        "kind": "propose",
                        "values": [
                            {"issue": "place", "value": "cafe"},
                            {"issue": "time", "value": "2026-12-01T10:00:00+00:00"},
                        ],
                    }
                )
            )
        )

    app = web.Application()
    app.router.add_post("/chat/completions", messages)
    endpoint = f"{await aiohttp_server(app)}/chat/completions"
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envoy.toml").write_text(
        f'caila_endpoint = "{endpoint}"\ncaila_model = "test-model"\n', encoding="utf-8"
    )
    monkeypatch.setenv("ENVOY_CAILA_API_KEY", "test-key")
    driver = build(start=MEETING_START)
    try:
        owner = owner_for_user(OWNER)
        store = driver.app.pipeline.stores.mandates
        draft = await store.save_draft(owner, meeting_mandate(), b"s" * 32)
        await driver.callback(f"mandate_confirm:{draft.id}")
        await driver.feed(
            BusinessConnectionUpdate(driver.next_id(), BusinessConnection(CONNECTION, OWNER, OWNER))
        )
        await driver.business(COUNTERPART, "привет")
        await driver.business(OWNER, "/envoy")
        before = len(driver.counterpart_texts())
        await driver.business(COUNTERPART, "давай в кафе в 10")
        assert len(driver.counterpart_texts()[before:]) == 1
    finally:
        await driver.app.close()

    [(authorization, body)] = calls
    assert authorization == "test-key"
    assert body["model"] == "test-model"


async def test_widget_state_and_caption_exclude_mandate_canaries() -> None:
    import asyncio
    from dataclasses import asdict

    from structlog.testing import capture_logs

    from tests.support.harness import propose
    from tests.support.mandates import RESERVATION, SLOTS, WEIGHT_PLACE, WEIGHT_TIME

    llm = ScriptedLanguageModel()
    llm.add(message_is("привет"), IntentWire(kind="unclear"))
    llm.add(message_is("давай в парке"), propose(SLOTS[3].isoformat(), "park"))
    llm.add(message_is("согласен"), IntentWire(kind="accept"))
    driver = build(start=MEETING_START, model=llm, owner_view="widget")
    mandate = meeting_mandate(escalation={"always": ["accept_deal"]})
    try:
        with capture_logs() as logs:
            store = driver.app.pipeline.stores.mandates
            draft = await store.save_draft(owner_for_user(OWNER), mandate, b"s" * 32)
            await driver.callback(f"mandate_confirm:{draft.id}")
            await driver.feed(
                BusinessConnectionUpdate(
                    driver.next_id(), BusinessConnection(CONNECTION, OWNER, OWNER)
                )
            )
            await driver.business(COUNTERPART, "привет")
            await driver.business(OWNER, "/envoy")
            await driver.business(COUNTERPART, "давай в парке")
            await driver.business(COUNTERPART, "согласен")
            card = next(r for r in driver.transport.widgets.values() if r.allow_queries)
            cause = json.loads(card.state)["cause"]
            await asyncio.gather(
                driver.widget(f"a:{cause}", card.message.message_id),
                driver.callback(f"approve:{cause}"),
            )
        sessions = driver.app.pipeline.stores.sessions
        record = await sessions.get(next(iter(sessions._records)))
        events = await driver.app.pipeline.stores.journal.events(record.id)
        assert len([event for event in events if isinstance(event, OwnerResolved)]) == 1
        accepts = [text for text in driver.counterpart_texts() if text.startswith("Договорились")]
        assert len(accepts) == 1
        observed = [
            *(asdict(widget) | {"message": None} for widget in driver.transport.widgets.values()),
            *driver.transport.widget_states.values(),
            driver.transport.widget_answers,
            [asdict(sent) for sent in driver.transport.sent],
            driver.transport.callback_answers,
            logs,
        ]
        dumped = json.dumps(observed, ensure_ascii=False, default=str)
        assert "Подтверждение встречи" in dumped
        for canary in (str(RESERVATION), str(WEIGHT_TIME), str(WEIGHT_PLACE), "minimum_utility"):
            assert canary not in dumped
    finally:
        await driver.app.close()


async def test_agreed_interval_blocks_overlapping_meetings_in_other_chats() -> None:
    llm = ScriptedLanguageModel()
    driver = build(start=MEETING_START, model=llm)
    start = "2026-12-03T10:00:00+00:00"
    end = "2026-12-03T11:00:00+00:00"
    connection = BusinessConnection(CONNECTION, OWNER, OWNER)
    llm.add(
        message_is("Подходит с 10 до 11 в офисе"),
        IntentWire(
            kind="propose",
            values=[
                WireValue(issue="time", value=start),
                WireValue(issue="end", value=end),
                WireValue(issue="place", value="офис"),
            ],
        ),
    )
    try:
        pipeline = driver.app.pipeline
        owner = owner_for_user(OWNER)

        async def publish(interval: str) -> None:
            mandate = build_meeting_mandate(
                MandateDraftWire(
                    template="meeting",
                    time_slots=[interval],
                    places=["офис"],
                    confirm_before_agreeing=False,
                ),
                "UTC",
            )
            draft = await pipeline.stores.mandates.save_draft(owner, mandate, b"m" * 32)
            await pipeline.stores.mandates.activate(draft.id, b"signature")

        await publish(f"{start}/{end}")
        await driver.feed(BusinessConnectionUpdate(driver.next_id(), connection))
        await driver.business(COUNTERPART, "Здравствуйте")
        await driver.business(OWNER, "/envoy")
        await driver.business(COUNTERPART, "Подходит с 10 до 11 в офисе")
        assert "Окончание — 03.12.2026 11:00" in driver.counterpart_texts()[-1]
        assert driver.counterpart_texts()[-1].startswith("Договорились")

        await publish("2026-12-03T10:30:00+00:00/2026-12-03T11:00:00+00:00")
        assert await pipeline.session_flow.open(connection, 3, driver.next_id()) is None
        assert "Доступных вариантов времени больше нет" in driver.transport.sent[-1].message.text

        await publish("2026-12-03T10:30:00+00:00/2026-12-03T11:30:00+00:00")
        assert await pipeline.session_flow.open(connection, 3, driver.next_id()) is not None
    finally:
        await driver.app.close()


@pytest.mark.parametrize("confirm_before_agreeing", [False, True])
@pytest.mark.parametrize("calendar_managed", [False, True])
async def test_meetings_reuse_both_sides_of_a_partially_booked_window(
    confirm_before_agreeing: bool,
    calendar_managed: bool,
    mocker,
) -> None:
    llm = ScriptedLanguageModel()
    driver = build(start=MEETING_START, model=llm)
    owner = owner_for_user(OWNER)
    connection = BusinessConnection(CONNECTION, OWNER, OWNER)
    window_start = datetime.fromisoformat("2026-12-03T10:00:00+00:00")
    window_end = window_start + timedelta(hours=2)
    intervals = [(30, 60), (0, 30), (45, 75), (60, 90)]
    try:
        stores = driver.app.pipeline.stores
        mandate = build_meeting_mandate(
            MandateDraftWire(
                template="meeting",
                time_slots=(
                    ["2000-01-03T00:00:00+00:00/2000-01-03T00:01:00+00:00"]
                    if calendar_managed
                    else [f"{window_start.isoformat()}/{window_end.isoformat()}"]
                ),
                places=["офис"],
                confirm_before_agreeing=confirm_before_agreeing,
            ),
            "UTC",
        )
        if calendar_managed:
            mandate = mandate.model_copy(
                update={
                    "calendar_schedule": CalendarSchedule(
                        weekdays=(3,), start_minute=600, end_minute=720
                    ),
                    "meeting_timezone": "UTC",
                }
            )
            flow = driver.app.pipeline.processor._shared_meetings
            assert flow is not None
            assert flow._calendar_links is not None
            await flow._calendar_links.set(
                owner,
                YandexCalendar(
                    "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
                    "user@yandex.ru",
                    "app-password",
                ),
            )
            calendar_reports = mocker.patch.object(
                YandexCalendar,
                "_report",
                return_value=(
                    200,
                    "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\nEND:VFREEBUSY\nEND:VCALENDAR",
                ),
            )
        draft = await stores.mandates.save_draft(owner, mandate, b"m" * 32)
        await stores.mandates.activate(draft.id, b"signature")
        await driver.feed(BusinessConnectionUpdate(driver.next_id(), connection))
        for chat, (begin, finish) in enumerate(intervals, start=2):
            start = window_start + timedelta(minutes=begin)
            end = window_start + timedelta(minutes=finish)
            message = f"Встреча {begin}–{finish}"
            llm.add(
                message_is(message),
                IntentWire(
                    kind="propose",
                    values=[
                        WireValue(issue="time", value=start.isoformat()),
                        WireValue(issue="end", value=end.isoformat()),
                        WireValue(issue="place", value="офис"),
                    ],
                ),
            )
            for sender, text in ((chat, "Привет"), (OWNER, "/envoy"), (chat, message)):
                identity = driver.next_id()
                await driver.feed(
                    BusinessMessageUpdate(
                        identity, CONNECTION, chat, sender, message_id=identity, text=text
                    )
                )
            if confirm_before_agreeing and begin != 45:
                card = next(
                    item
                    for item in reversed(driver.transport.widgets.values())
                    if item.allow_queries
                )
                if calendar_managed and begin == 30:
                    empty_calendar = calendar_reports.return_value
                    calendar_reports.return_value = (
                        200,
                        "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\n"
                        "FREEBUSY:20261203T103000Z/20261203T110000Z\n"
                        "END:VFREEBUSY\nEND:VCALENDAR",
                    )
                    await driver.widget(
                        f"a:{json.loads(card.state)['cause']}", card.message.message_id
                    )
                    assert not await stores.meeting_bookings.busy(owner, (start, end), None)
                    record = await stores.sessions.find_active(CONNECTION, chat)
                    assert record is not None
                    assert (await driver.app.pipeline.steps.load(record)).view.pending is not None
                    calendar_reports.return_value = empty_calendar
                    card = next(
                        item
                        for item in reversed(driver.transport.widgets.values())
                        if item.allow_queries
                    )
                await driver.widget(f"a:{json.loads(card.state)['cause']}", card.message.message_id)
                assert driver.transport.widget_answers[-1][1] == "ok"
            booked = await stores.meeting_bookings.busy(owner, (window_start, window_end), None)
            if begin == 45:
                assert not driver.counterpart_texts()[-1].startswith("Договорились")
                assert (start, end) not in booked
            else:
                assert driver.counterpart_texts()[-1].startswith("Договорились")
                assert (start, end) in booked
        assert not await stores.meeting_bookings.busy(
            owner, (window_start + timedelta(minutes=90), window_end), None
        )
    finally:
        await driver.app.close()


@pytest.mark.parametrize(
    "scenario",
    [
        "mirror_first",
        "owner_first",
        "recent_peer_chat",
        "peer_connection_late",
        "expired_peer_chat",
        "unshared_chat",
        "paused_peer",
        "paused_at_confirmation",
        "confirm",
        "no_common",
        "overlapping_windows",
        "model_proposes_inside_window",
        "model_proposes_busy_time",
        "booked_prefix",
        "calendar_busy_prefix",
        "calendar_busy_prefix_fallback",
        "calendar_managed",
        "private_windows",
        "auto_duration",
        "compromise_duration",
        "short_preferred_duration",
        "fallback_duration",
        "counter_terms",
        "alternative_place",
        "occupied",
        "shorter",
        "expand_dates",
        "expired",
        "minimum_duration",
        "auto_title",
        "cancel_review",
        "miniapp_cancel",
    ],
)
async def test_shared_business_meeting(scenario: str, mocker) -> None:
    model = ScriptedLanguageModel()
    if scenario in {
        "auto_duration",
        "no_common",
        "model_proposes_inside_window",
        "model_proposes_busy_time",
        "calendar_busy_prefix",
        "calendar_busy_prefix_fallback",
        "calendar_managed",
    }:
        start = (
            "2026-12-03T11:15:00+00:00"
            if scenario.startswith(("model_proposes", "calendar_busy_prefix"))
            or scenario == "calendar_managed"
            else "2026-12-03T10:00:00+00:00"
        )
        model.add(
            lambda data: "participants" in json.loads(data),
            SharedMeetingProposal(
                meeting=SharedMeetingTerms(
                    start=datetime.fromisoformat(start),
                    duration_minutes=60 if scenario == "auto_duration" else 30,
                    place="офис",
                )
            ),
        )
    if scenario in {"calendar_busy_prefix", "calendar_managed"}:
        mocker.patch.object(
            YandexCalendar,
            "_report",
            return_value=(
                200,
                "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\n"
                "FREEBUSY:20261203T104500Z/20261203T120000Z\n"
                "END:VFREEBUSY\nEND:VCALENDAR",
            ),
        )
    elif scenario == "calendar_busy_prefix_fallback":
        from xml.etree import ElementTree

        async def report(_client, body: str) -> tuple[int, str]:
            if "free-busy-query" in body:
                return 403, ""
            interval = ElementTree.fromstring(body).find(
                ".//{urn:ietf:params:xml:ns:caldav}time-range"
            )
            assert interval is not None
            start, end = interval.attrib["start"], interval.attrib["end"]
            if start < "20261203T120000Z" and end > "20261203T104500Z":
                return 207, (
                    '<d:multistatus xmlns:d="DAV:"><d:response>'
                    "<d:status>HTTP/1.1 200 OK</d:status></d:response></d:multistatus>"
                )
            return 207, '<d:multistatus xmlns:d="DAV:"/>'

        mocker.patch.object(YandexCalendar, "_report", side_effect=report)
    await shared_business_meeting(build(start=MEETING_START, model=model), scenario)
    if scenario == "private_windows":
        assert all("participants" not in request.data for request in model.requests)
    if scenario in {"auto_duration", "compromise_duration"}:
        [selection] = [
            data
            for request in model.requests
            if "participants" in (data := json.loads(request.data))
        ]
        assert [side["preferred_minutes"] for side in selection["participants"]] == [60, 30]
        assert selection["minimum_minutes"] == 15
        assert "options" not in selection


class SharedConfirmationCrash(BaseException):
    pass


@pytest.mark.parametrize("boundary", [None, "first_record", "first_notification"])
async def test_shared_business_meeting_uses_postgres(
    pg_url, pg_session_factory, mocker, boundary
) -> None:
    def start(at, transport=None):
        return build(
            start=at,
            model=ScriptedLanguageModel(),
            journal_store="postgres",
            database_url=pg_url,
            transport=transport,
        )

    async def commit(driver):
        pipeline = driver.app.pipeline
        shared = pipeline.processor._shared_meetings
        assert shared is not None
        if boundary == "first_record":
            record = shared._record

            async def fail(*args):
                await record(*args)
                raise SharedConfirmationCrash

            patch = mocker.patch.object(shared, "_record", side_effect=fail)
        elif boundary == "first_notification":
            confirm = pipeline.execution.confirm

            async def fail(*args, **kwargs):
                await confirm(*args, **kwargs)
                raise SharedConfirmationCrash

            patch = mocker.patch.object(pipeline.execution, "confirm", side_effect=fail)
        else:
            await driver.app.runtime.run_due_jobs()
            return driver
        with pytest.raises(SharedConfirmationCrash):
            await driver.app.runtime.run_due_jobs()
        mocker.stop(patch)
        records = await pipeline.stores.sessions.list_active()
        assert len(records) == (1 if boundary == "first_record" else 2)
        assert all(
            (record.agreed_at is not None) == (boundary == "first_notification")
            for record in records
        )
        clock = pipeline.steps.clock
        await driver.app.close()
        restarted = start(clock.now(), driver.transport)
        restarted.update = driver.update
        await restarted.app.runtime._recovery.resume()
        await restarted.app.runtime._recovery.resume()
        return restarted

    await shared_business_meeting(start(MEETING_START), "confirm", commit=commit)


async def shared_business_meeting(driver: Driver, scenario: str, *, commit=None) -> None:
    peer_connection = "peer-connection"
    start = "2026-12-03T10:00:00+00:00"
    end = "2026-12-03T13:00:00+00:00"
    overlap = "2026-12-03T10:45:00+00:00"
    staggered = scenario in {
        "overlapping_windows",
        "model_proposes_inside_window",
        "model_proposes_busy_time",
        "booked_prefix",
        "calendar_busy_prefix",
        "calendar_busy_prefix_fallback",
        "calendar_managed",
        "private_windows",
    }
    try:
        pipeline = driver.app.pipeline
        stores = pipeline.stores
        clock = pipeline.steps.clock
        assert isinstance(clock, FixedClock)
        peer = BusinessConnection(peer_connection, COUNTERPART, COUNTERPART)
        extra_start = "2026-12-03T14:00:00+00:00"
        extra_end = "2026-12-03T17:00:00+00:00"
        reviewing = scenario in {
            "confirm",
            "paused_at_confirmation",
            "counter_terms",
            "alternative_place",
            "occupied",
            "shorter",
            "expand_dates",
            "expired",
        }
        slots = [f"{start}/{end}"]
        if scenario in {"counter_terms", "alternative_place", "occupied"}:
            slots.append(f"{extra_start}/{extra_end}")
        if scenario in {"counter_terms", "alternative_place"}:
            slots.extend(["2026-12-03T18:00:00+00:00", "2026-12-03T19:00:00+00:00"])
        limited_duration = {
            "short_preferred_duration": 30,
            "fallback_duration": 25,
            "minimum_duration": 29,
        }.get(scenario)
        if limited_duration is not None:
            slot_end = datetime.fromisoformat(start) + timedelta(minutes=limited_duration)
            slots = [f"{start}/{slot_end.isoformat()}"]

        async def card_click(owner: int, label: str) -> None:
            current = card(owner)
            button = next(b for row in current.reply_markup.buttons for b in row if b.text == label)
            await driver.feed(
                CallbackUpdate(
                    driver.next_id(),
                    label,
                    owner,
                    owner,
                    current.message.message_id,
                    button.data,
                )
            )

        def card(owner: int):
            return next(
                item
                for item in reversed(driver.transport.sent)
                if item.message.chat_id == owner
                and "Часовой пояс —" in item.message.text
                and item.business_connection_id is None
            )

        for user, connection, places in (
            (OWNER, CONNECTION, ["библиотека", "офис"]),
            (
                COUNTERPART,
                peer_connection,
                ["кафе"] if scenario == "no_common" else ["кафе", "офис"],
            ),
        ):
            mandate = build_meeting_mandate(
                MandateDraftWire(
                    template="meeting",
                    time_slots=(
                        ["2000-01-03T00:00:00+00:00/2000-01-03T00:01:00+00:00"]
                        if scenario == "calendar_managed" and user == OWNER
                        else [f"{overlap}/{end}"] if staggered and user == COUNTERPART else slots
                    ),
                    places=(
                        [*places, "переговорная"]
                        if scenario in {"counter_terms", "alternative_place"}
                        else ["кафе", "ОФИС"] if staggered and user == COUNTERPART else places
                    ),
                    confirm_before_agreeing=reviewing,
                ),
                "UTC",
            )
            if scenario == "calendar_managed" and user == OWNER:
                mandate = mandate.model_copy(
                    update={
                        "calendar_schedule": CalendarSchedule(
                            weekdays=(3,), start_minute=600, end_minute=780
                        ),
                        "meeting_timezone": "UTC",
                    }
                )
            if scenario in {"counter_terms", "alternative_place", "occupied"}:
                mandate = mandate.model_copy(
                    update={
                        "reservation": mandate.reservation.model_copy(
                            update={"minimum_utility": 0.0}
                        )
                    }
                )
            if scenario == "alternative_place":
                mandate = mandate.model_copy(
                    update={
                        "hard_constraints": (
                            Requires(
                                kind="requires",
                                condition=Cmp(issue="time", op=">=", value=extra_start),
                                consequence=Cmp(issue="place", op="in", value=["переговорная"]),
                            ),
                        ),
                    }
                )
            draft = await stores.mandates.save_draft(owner_for_user(user), mandate, b"m" * 32)
            await stores.mandates.activate(draft.id, b"signature")
            if (
                scenario.startswith("calendar_busy_prefix")
                and user == COUNTERPART
                or scenario == "calendar_managed"
                and user == OWNER
            ):
                flow = pipeline.processor._shared_meetings
                assert flow is not None
                assert flow._calendar_links is not None
                await flow._calendar_links.set(
                    owner_for_user(user),
                    YandexCalendar(
                        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
                        "user@yandex.ru",
                        "app-password",
                    ),
                )
            if scenario == "private_windows" and user == COUNTERPART:
                await stores.meeting_preferences.update(
                    owner_for_user(user), {"private_calendar": True}
                )
            if scenario == "confirm":
                await stores.meeting_preferences.update(
                    owner_for_user(user), {"default_duration_minutes": 180}
                )
            if scenario in {
                "auto_duration",
                "compromise_duration",
                "short_preferred_duration",
                "fallback_duration",
                "minimum_duration",
            }:
                await stores.meeting_preferences.update(
                    owner_for_user(user),
                    {"default_duration_minutes": 60 if user == OWNER else 30},
                )
            if scenario == "auto_title" and user == OWNER:
                await stores.meeting_preferences.update(
                    owner_for_user(user), {"auto_meeting_title": True}
                )
            if scenario == "shorter":
                await stores.meeting_preferences.update(
                    owner_for_user(user),
                    {
                        "default_duration_minutes": 45,
                        "minimum_duration_minutes": 30,
                    },
                )
            if scenario == "minimum_duration" and user == COUNTERPART:
                await stores.meeting_preferences.update(
                    owner_for_user(user), {"minimum_duration_minutes": 30}
                )
            if scenario == "expired":
                await stores.meeting_preferences.update(
                    owner_for_user(user),
                    {
                        "confirmation_timeout_minutes": 1 if user == COUNTERPART else 60,
                    },
                )
            if scenario != "peer_connection_late" or user == OWNER:
                await driver.feed(
                    BusinessConnectionUpdate(
                        driver.next_id(), BusinessConnection(connection, user, user)
                    )
                )
        await driver.feed(
            CallbackUpdate(
                driver.next_id(), "pay-shared", COUNTERPART, COUNTERPART, 1, "personal:pay"
            )
        )

        command = BusinessMessageUpdate(
            driver.next_id(),
            CONNECTION,
            COUNTERPART,
            OWNER,
            chat_username="meeting_peer",
            text=(
                "/envoy"
                if scenario in ("confirm", "owner_first", "cancel_review", "auto_title")
                else "/envoy Обсуждение проекта"
            ),
        )
        mirror = BusinessMessageUpdate(
            driver.next_id(),
            peer_connection,
            OWNER,
            OWNER,
            text="/envoy",
            chat_username="host_user",
        )
        if scenario in ("unshared_chat", "expired_peer_chat"):
            if scenario == "expired_peer_chat":
                await stores.connections.touch_chat(
                    peer_connection, OWNER, clock.now() - timedelta(hours=25)
                )
            await driver.business(COUNTERPART, "Привет")
            await driver.feed(command)
        elif scenario in ("recent_peer_chat", "paused_peer"):
            await driver.feed(replace(mirror, text="Привет"))
            clock.advance(timedelta(minutes=1))
            if scenario == "paused_peer":
                driver.transport.paused_business_chats.add((peer_connection, OWNER))
                await driver.business(COUNTERPART, "Привет")
            await driver.feed(command)
        elif scenario == "peer_connection_late":
            await driver.feed(command)
            await driver.feed(BusinessConnectionUpdate(driver.next_id(), peer))
            await driver.feed(mirror)
        else:
            for update in (mirror, command) if scenario == "mirror_first" else (command, mirror):
                await driver.feed(update)
        await driver.feed(command)
        assert not driver.counterpart_texts()

        if scenario in {"model_proposes_busy_time", "booked_prefix"}:
            assert await stores.meeting_bookings.reserve(
                owner_for_user(COUNTERPART),
                session_id_for("other-meeting", COUNTERPART, 1),
                (
                    datetime.fromisoformat(
                        overlap if scenario == "booked_prefix" else "2026-12-03T11:15:00+00:00"
                    ),
                    datetime.fromisoformat("2026-12-03T12:00:00+00:00"),
                ),
            )
        clock.advance(timedelta(seconds=4))
        await driver.app.runtime.run_due_jobs()
        await driver.app.runtime.run_due_jobs()

        first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
        second = await stores.sessions.find_active(peer_connection, OWNER)
        if scenario == "paused_at_confirmation":
            await driver.business(COUNTERPART, "Привет")
            await card_click(OWNER, "Подтвердить")
            await card_click(COUNTERPART, "Подтвердить")
            driver.transport.paused_business_chats.add((peer_connection, OWNER))
            await driver.app.runtime.run_due_jobs()
            first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
            second = await stores.sessions.find_active(peer_connection, OWNER)
        if scenario in (
            "unshared_chat",
            "expired_peer_chat",
            "paused_peer",
            "paused_at_confirmation",
        ):
            assert first is not None
            assert first.shared_with is None
            assert second is None
            assert any("Когда и где" in text for text in driver.counterpart_texts())
            if scenario == "paused_peer":
                await driver.business(OWNER, "/stop")
                driver.transport.paused_business_chats.remove((peer_connection, OWNER))
                await driver.feed(replace(mirror, update_id=driver.next_id()))
                await driver.feed(replace(command, update_id=driver.next_id()))
                clock.advance(timedelta(seconds=4))
                await driver.app.runtime.run_due_jobs()
                await driver.app.runtime.run_due_jobs()
                resumed = await stores.sessions.find_active(CONNECTION, COUNTERPART)
                assert resumed is not None
                assert resumed.shared_with is not None
            return
        if scenario in {"no_common", "minimum_duration"}:
            assert first is None
            assert second is None
            assert not driver.counterpart_texts()
            assert "Не удалось найти вариант" in driver.transport.sent[-1].message.text
            return
        if scenario == "cancel_review":
            assert first is second is None
            owner_card = card(OWNER)
            assert owner_card.reply_markup.rich
            assert "/meeting" not in owner_card.message.text
            await card_click(OWNER, "Назвать встречу")
            await card_click(OWNER, "Отменить встречу")
            await driver.feed(MessageUpdate(driver.next_id(), OWNER, OWNER, text="Старое название"))
            assert "больше недоступно" in driver.transport.sent[-1].message.text
            await driver.app.runtime.run_due_jobs()
            assert await stores.sessions.find_active(CONNECTION, COUNTERPART) is None
            assert await stores.sessions.find_active(peer_connection, OWNER) is None
            return
        expected_end = "2026-12-03T10:30:00+00:00"
        if scenario == "owner_first":
            assert first is second is None
            text = card(OWNER).message.text
            assert "Добавьте название встречи" in text
            assert card(COUNTERPART).message.text.startswith("Ждём собеседника")
            assert all(field in text for field in ("Время —", "Окончание —", "Место —"))
            await driver.feed(
                MessageUpdate(
                    driver.next_id(),
                    OWNER,
                    OWNER,
                    text=f"/meeting {COUNTERPART} {command.update_id} title Обсуждение проекта",
                )
            )
            await driver.app.runtime.run_due_jobs()
            first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
            second = await stores.sessions.find_active(peer_connection, OWNER)
        if scenario == "auto_duration":
            expected_end = "2026-12-03T11:00:00+00:00"
        elif scenario == "compromise_duration":
            expected_end = "2026-12-03T10:45:00+00:00"
        elif scenario == "fallback_duration":
            expected_end = "2026-12-03T10:25:00+00:00"
        elif staggered:
            start = {
                "model_proposes_inside_window": "2026-12-03T11:15:00+00:00",
                "booked_prefix": "2026-12-03T12:00:00+00:00",
                "calendar_busy_prefix": "2026-12-03T12:00:00+00:00",
                "calendar_busy_prefix_fallback": "2026-12-03T12:00:00+00:00",
                "calendar_managed": "2026-12-03T12:00:00+00:00",
            }.get(scenario, overlap)
            expected_end = (datetime.fromisoformat(start) + timedelta(minutes=30)).isoformat()
        if scenario == "confirm":
            assert first is second is None
            assert "Длительность — 180 мин" in driver.transport.sent[-1].message.text
            revision = command.update_id
            sent_count = len(driver.transport.sent)
            await driver.callback(f"meeting:{COUNTERPART}:{revision}:cancel:bad:extra")
            await driver.callback(f"meeting:{COUNTERPART}:+{revision}:cancel")
            await driver.callback(f"meeting:{COUNTERPART}:{revision}:name")
            assert driver.transport.callback_answers[-1][1] == "Введите название встречи."
            assert len(driver.transport.sent) == sent_count
            await driver.feed(
                MessageUpdate(
                    driver.next_id(),
                    OWNER,
                    OWNER,
                    text="Обсуждение проекта",
                )
            )
            assert any(
                "Обсуждение проекта" in notice.message.text
                and "Длительность — 180 мин" in notice.message.text
                and notice.message.chat_id == COUNTERPART
                for notice in driver.transport.sent
            )
            original_cards = [card(owner).message.message_id for owner in (OWNER, COUNTERPART)]
            await card_click(OWNER, "Подтвердить")
            assert card(OWNER).message.text.startswith("Ждём собеседника")
            assert (
                len(
                    [
                        item
                        for item in driver.transport.sent
                        if "Часовой пояс —" in item.message.text
                    ]
                )
                == 2
            )
            await driver.feed(
                CallbackUpdate(
                    driver.next_id(),
                    "edit-peer",
                    COUNTERPART,
                    COUNTERPART,
                    1,
                    f"meeting:{OWNER}:{revision}:edit",
                )
            )
            assert "Укажите длительность" in driver.transport.sent[-1].message.text
            await driver.feed(
                MessageUpdate(driver.next_id(), COUNTERPART, COUNTERPART, text="3 часа")
            )
            assert "Подтверждения сохранены" in driver.transport.sent[-1].message.text
            assert card(OWNER).message.text.startswith("Ждём собеседника")
            assert "Срок согласования" in card(OWNER).message.text
            await driver.feed(
                MessageUpdate(
                    driver.next_id(),
                    COUNTERPART,
                    COUNTERPART,
                    text="6 часов",
                )
            )
            assert "нет общего свободного времени" in driver.transport.sent[-1].message.text
            change = driver.next_id()
            await driver.feed(
                MessageUpdate(
                    change,
                    COUNTERPART,
                    COUNTERPART,
                    text="45 минут",
                )
            )
            await driver.feed(
                CallbackUpdate(
                    driver.next_id(),
                    "old-keep",
                    OWNER,
                    OWNER,
                    original_cards[0],
                    f"meeting:{COUNTERPART}:{revision}:keep",
                )
            )
            assert driver.transport.callback_answers[-1][1] == "Открыто актуальное предложение"
            assert card(OWNER).message.text.startswith("Подтвердите встречу")
            assert "Длительность изменилась с 180 на 45 мин." in card(OWNER).message.text
            assert [
                card(owner).message.message_id for owner in (OWNER, COUNTERPART)
            ] == original_cards
            await driver.feed(
                CallbackUpdate(
                    driver.next_id(),
                    "keep-peer",
                    COUNTERPART,
                    COUNTERPART,
                    1,
                    f"meeting:{OWNER}:{change}:keep",
                )
            )
            await driver.app.runtime.run_due_jobs()
            assert await stores.sessions.find_active(CONNECTION, COUNTERPART) is None
            await driver.callback(f"meeting:{COUNTERPART}:{change}:keep")
            if commit is None:
                await driver.app.runtime.run_due_jobs()
            else:
                driver = await commit(driver)
                pipeline = driver.app.pipeline
                stores = pipeline.stores
            first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
            second = await stores.sessions.find_active(peer_connection, OWNER)
            expected_end = "2026-12-03T10:45:00+00:00"
        expected_place = "офис"
        expected_title = "Встреча · офис" if scenario == "auto_title" else "Обсуждение проекта"
        if scenario in {"counter_terms", "alternative_place"}:
            assert first is second is None
            place_change = "Место изменилось с «офис» на «переговорная»."
            if scenario == "counter_terms":
                await card_click(OWNER, "Другое место")
                assert place_change in card(OWNER).message.text
            await card_click(OWNER, "Другое время")
            if scenario == "alternative_place":
                assert place_change in card(OWNER).message.text
                assert place_change not in card(COUNTERPART).message.text
            assert card(OWNER).message.text.startswith("Выберите новое время")
            assert all(f"Вариант {index}" in card(OWNER).message.text for index in (1, 2, 3))
            assert "03.12.2026 14:00 — 03.12.2026 14:30 · 30 мин" in card(OWNER).message.text
            assert "Выберите новое время" not in card(COUNTERPART).message.text
            await card_click(OWNER, "Выбрать вариант 1")
            difference = "Начало · 03.12.2026 10:00 → 03.12.2026 14:00."
            assert difference in card(OWNER).message.text
            await card_click(OWNER, "Подтвердить")
            await card_click(COUNTERPART, "Подтвердить")
            await driver.app.runtime.run_due_jobs()
            first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
            second = await stores.sessions.find_active(peer_connection, OWNER)
            expected_place = "переговорная"
            start = extra_start
            expected_end = "2026-12-03T14:30:00+00:00"
        if scenario == "expired":
            deadline = (clock.now() + timedelta(minutes=1)).strftime("%d.%m.%Y %H:%M")
            assert all(
                f"Подтвердите до {deadline}" in card(user).message.text
                for user in (OWNER, COUNTERPART)
            )
            clock.advance(timedelta(minutes=1))
            await driver.app.runtime.run_due_jobs()
            await driver.app.runtime.run_due_jobs()
            for user in (OWNER, COUNTERPART):
                assert card(user).reply_markup is None
                assert card(user).message.text.startswith("Срок подтверждения истёк.")
                notices = [
                    item
                    for item in driver.transport.sent
                    if item.message.chat_id == user
                    and item.message.text
                    == "Срок подтверждения истёк. Встреча «Обсуждение проекта»."
                ]
                assert len(notices) == 1
            assert not driver.counterpart_texts()
            return
        if scenario in {"occupied", "shorter", "expand_dates"}:
            await card_click(OWNER, "Подтвердить")
            busy_start = "2026-12-03T10:30:00+00:00" if scenario == "shorter" else start
            assert await stores.meeting_bookings.reserve(
                owner_for_user(COUNTERPART),
                session_id_for("other-meeting", COUNTERPART, 1),
                (datetime.fromisoformat(busy_start), datetime.fromisoformat(end)),
            )
            await card_click(COUNTERPART, "Подтвердить")
            await driver.app.runtime.run_due_jobs()
            assert await stores.sessions.find_active(CONNECTION, COUNTERPART) is None
            if scenario == "shorter":
                await card_click(OWNER, "Сократить встречу")
                assert "Длительность изменилась с 45 на 30 мин." in card(COUNTERPART).message.text
            elif scenario == "expand_dates":
                for user in (OWNER, COUNTERPART):
                    mandate = build_meeting_mandate(
                        MandateDraftWire(
                            template="meeting",
                            time_slots=[f"{extra_start}/{extra_end}"],
                            places=["офис"],
                            confirm_before_agreeing=True,
                        ),
                        "UTC",
                    )
                    draft = await stores.mandates.save_draft(
                        owner_for_user(user), mandate, b"m" * 32
                    )
                    await stores.mandates.activate(draft.id, b"signature")
                await card_click(OWNER, "Добавить даты")
            if scenario != "shorter":
                assert "Начало ·" in card(COUNTERPART).message.text
                start = extra_start
                expected_end = "2026-12-03T14:30:00+00:00"
            for user in (OWNER, COUNTERPART):
                assert "Название — Обсуждение проекта" in card(user).message.text
                assert "Место — офис" in card(user).message.text
                await card_click(user, "Подтвердить")
            await driver.app.runtime.run_due_jobs()
            first = await stores.sessions.find_active(CONNECTION, COUNTERPART)
            second = await stores.sessions.find_active(peer_connection, OWNER)
        assert first is not None
        assert second is not None
        assert first.shared_with == second.id
        assert second.shared_with == first.id
        left = await pipeline.execution.upcoming(owner_for_user(OWNER))
        right = await pipeline.execution.upcoming(owner_for_user(COUNTERPART))
        assert len(left) == len(right) == 1
        assert (left[0]["chat_id"], left[0]["username"]) == (COUNTERPART, "meeting_peer")
        assert (right[0]["chat_id"], right[0]["username"]) == (OWNER, "host_user")
        assert left[0]["place"] == right[0]["place"] == expected_place
        assert left[0]["start"] == right[0]["start"] == start
        assert left[0]["end"] == right[0]["end"] == expected_end
        assert left[0]["title"] == right[0]["title"] == expected_title
        if commit is not None:
            for owner, record in ((OWNER, first), (COUNTERPART, second)):
                notices = [
                    item
                    for item in driver.transport.sent
                    if item.message.chat_id == owner
                    and item.reply_markup is not None
                    and any(
                        button.data == f"meeting:cancel:{record.id.hex}"
                        for row in item.reply_markup.buttons
                        for button in row
                    )
                ]
                assert len(notices) == 1
                jobs = await stores.scheduler.pending(record.id)
                assert [job.kind for job in jobs].count("commitment_reminder") == 1
                interval = (datetime.fromisoformat(start), datetime.fromisoformat(expected_end))
                assert not await stores.meeting_bookings.reserve(
                    record.owner_id, session_id_for("collision", owner, 1), interval
                )
        assert len(driver.counterpart_texts()) == 1
        assert "Договорились" in driver.counterpart_texts()[0]
        assert "библиотека" not in driver.counterpart_texts()[0]
        assert "кафе" not in driver.counterpart_texts()[0]

        if scenario == "mirror_first":
            await driver.feed(
                BusinessMessageUpdate(
                    driver.next_id(), peer_connection, OWNER, COUNTERPART, text="/stop"
                )
            )
        elif scenario == "miniapp_cancel":
            processor = pipeline.processor
            right_reminder = right[0]["reminder"]
            assert right_reminder is not None
            assert await processor.set_meeting_reminder(first.owner_id, first.id, False) == {
                "reminder": None
            }
            assert (await pipeline.execution.upcoming(first.owner_id))[0]["reminder"] is None
            assert (await pipeline.execution.upcoming(second.owner_id))[0][
                "reminder"
            ] == right_reminder
            assert await processor.cancel_meeting(second.owner_id, second.id)
            assert any(
                notice.message.chat_id == OWNER
                and "отменена" in notice.message.text
                and notice.business_connection_id is None
                for notice in driver.transport.sent
            )
        else:
            await driver.callback(f"meeting:cancel:{second.id.hex}")
            assert len(await pipeline.execution.upcoming(owner_for_user(OWNER))) == 1
            card = next(
                notice
                for notice in reversed(driver.transport.sent)
                if notice.message.chat_id == COUNTERPART
                and notice.message.text.startswith("Встреча согласована")
            )
            button = card.reply_markup.buttons[-1][0]
            callback = CallbackUpdate(
                driver.next_id(), "cancel-peer", COUNTERPART, COUNTERPART, 1, button.data
            )
            await driver.feed(callback)
            sent = len(driver.transport.sent)
            await driver.feed(replace(callback, update_id=driver.next_id()))
            assert len(driver.transport.sent) == sent
        interval = (datetime.fromisoformat(start), datetime.fromisoformat(expected_end))
        for record in (first, second):
            assert await pipeline.execution.upcoming(record.owner_id) == []
            assert not await stores.scheduler.pending(record.id, include_paused=True)
            assert not await stores.meeting_bookings.busy(record.owner_id, interval, None)
    finally:
        await driver.app.close()
