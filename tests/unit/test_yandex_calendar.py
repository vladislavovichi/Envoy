from base64 import b64decode
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from aiohttp import web

from envoy.app.personal_calendar import (
    CalendarSync,
    CalendarUnavailable,
    InMemoryCalendarLinks,
    YandexCalendar,
    parse_busy,
    parse_event_intervals,
    resolve_calendar_mandate,
    with_calendar,
    working_intervals,
)
from envoy.domain.ids import owner_for_user
from envoy.llm.translator import MandateDraftWire, build_meeting_mandate
from envoy.mandate.compiler import compile_mandate
from envoy.mandate.ports import InMemoryMandateStore
from envoy.mandate.schema import CalendarSchedule
from envoy.ports.clock import FixedClock
from envoy.ports.ids import SequentialIdGenerator

RAW_REPORT = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VFREEBUSY
DTSTART:20270101T000000Z
DTEND:20270102T000000Z
FREEBUSY;FBTYPE=FREE:20270101T040000Z/20270101T060000Z
FREEBUSY:20270101T060000Z/PT1H,
 20270101T080000Z/20270101T090000Z
END:VFREEBUSY
END:VCALENDAR
"""


def test_freebusy_rejects_a_report_that_only_covers_part_of_the_query() -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    with pytest.raises(CalendarUnavailable):
        parse_busy(RAW_REPORT, (start, start + timedelta(days=7)))


async def test_exact_calendar_sync_reads_only_event_time_properties(mocker) -> None:
    raw = """<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
    <d:response><d:propstat><d:prop><c:calendar-data>BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART:20270101T080000Z
DTEND:20270101T090000Z
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=Europe/Moscow:20270101T130000
DURATION:PT30M
END:VEVENT
BEGIN:VEVENT
DTSTART:20270101T120000Z
DTEND:20270101T130000Z
TRANSP:TRANSPARENT
END:VEVENT
END:VCALENDAR
    </c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
    </d:multistatus>"""
    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    reports = mocker.patch.object(YandexCalendar, "_report", side_effect=[(403, ""), (207, raw)])
    start = datetime(2027, 1, 1, 7, tzinfo=UTC)
    availability = await calendar.availability({start: start.replace(hour=14)}, exact=True)
    assert availability.occupied == (
        (start.replace(hour=8), start.replace(hour=9)),
        (start.replace(hour=10), start.replace(hour=10, minute=30)),
    )
    query = reports.await_args.args[1]
    assert "calendar-data" in query
    assert "expand" in query
    assert "SUMMARY" not in query
    assert "DESCRIPTION" not in query


@pytest.mark.parametrize(
    "change",
    [
        lambda body: body.replace(
            "</d:multistatus>",
            "<d:response><d:status>HTTP/1.1 507 Insufficient Storage</d:status>"
            "</d:response></d:multistatus>",
        ),
        lambda body: body.replace("DTSTART:20270101T080000Z", "DTSTART:20270101T080000"),
        lambda body: body.replace(
            "DTSTART:20270101T080000Z", "DTSTART:20270101T080000Z\nRRULE:FREQ=DAILY"
        ),
    ],
    ids=["partial-response", "unknown-event-timezone", "unexpanded-recurrence"],
)
def test_event_intervals_reject_incomplete_calendar_data(change) -> None:
    raw = """<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
    <d:response><d:propstat><d:prop><c:calendar-data>BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART:20270101T080000Z
DTEND:20270101T090000Z
END:VEVENT
END:VCALENDAR
    </c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
    </d:multistatus>"""
    start = datetime(2027, 1, 1, tzinfo=UTC)
    with pytest.raises(CalendarUnavailable):
        parse_event_intervals(change(raw), (start, start + timedelta(days=1)))


@pytest.mark.parametrize(
    "now", [datetime(2027, 3, 14, tzinfo=UTC), datetime(2027, 11, 7, tzinfo=UTC)]
)
def test_working_intervals_skip_ambiguous_wall_clock_endpoints(now: datetime) -> None:
    timezone = ZoneInfo("America/New_York")
    schedule = CalendarSchedule(
        weekdays=(6,), start_minute=120 if now.month == 3 else 60, end_minute=240
    )
    assert working_intervals(schedule, timezone, now) == ()


async def test_calendar_policy_resolves_fresh_rolling_working_hours(mocker) -> None:
    now = datetime(2026, 12, 21, 6, tzinfo=UTC)
    owner = owner_for_user(1)
    links = InMemoryCalendarLinks()
    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    await links.set(owner, calendar)
    mandate = build_meeting_mandate(
        MandateDraftWire(
            template="meeting", time_slots=["2000-01-03T00:00:00Z"], places=["office"]
        ),
        "Europe/Moscow",
    ).model_copy(
        update={
            "calendar_schedule": CalendarSchedule(
                weekdays=(0, 4), start_minute=540, end_minute=1080
            ),
            "meeting_timezone": "Europe/Moscow",
        }
    )
    assert not compile_mandate(mandate).constraints.mask().any()
    busy = (
        "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\n"
        "FREEBUSY:20261221T090000Z/20261221T100000Z\nEND:VFREEBUSY\nEND:VCALENDAR"
    )
    empty = "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\nEND:VFREEBUSY\nEND:VCALENDAR"
    mocker.patch.object(YandexCalendar, "_report", side_effect=[(200, busy), (200, empty)])
    first = await resolve_calendar_mandate(links, owner, mandate, now)
    second = await resolve_calendar_mandate(links, owner, mandate, now + timedelta(days=7))
    assert first.calendar_schedule is None
    assert first.issues[0].end_times() == {
        now + timedelta(minutes=1): now.replace(hour=9),
        now.replace(hour=10): now.replace(hour=15),
        now + timedelta(days=4): now.replace(hour=15) + timedelta(days=4),
    }
    assert min(second.issues[0].values()) == now + timedelta(days=7, minutes=1)
    await links.set_enabled(owner, False)
    with pytest.raises(CalendarUnavailable):
        await resolve_calendar_mandate(links, owner, mandate, now)


def test_reads_only_busy_intervals() -> None:
    def at(hour: int) -> datetime:
        return datetime(2027, 1, 1, hour, tzinfo=UTC)

    assert parse_busy(RAW_REPORT) == ((at(6), at(7)), (at(8), at(9)))
    with pytest.raises(CalendarUnavailable):
        parse_busy(RAW_REPORT.replace("PT1H", "garbled"))
    with pytest.raises(CalendarUnavailable):
        parse_busy("BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VEVENT\nEND:VCALENDAR")


@pytest.mark.parametrize(
    "unsafe",
    [
        "https://caldav.yandex.ru.example.org/calendars/1",
        "https://caldav.yandex.ru@localhost/calendars/1",
        "http://caldav.yandex.ru/calendars/1",
        "https://caldav.yandex.ru/calendars/1?secret=yes",
    ],
)
def test_rejects_non_calendar_urls(unsafe: str) -> None:
    with pytest.raises(ValueError, match="Invalid Yandex Calendar credentials"):
        YandexCalendar(unsafe, "user@yandex.ru", "app-password")


async def test_calendars_without_free_busy_return_only_presence(mocker) -> None:
    empty = '<d:multistatus xmlns:d="DAV:"/>'
    occupied = """<d:multistatus xmlns:d="DAV:"><d:response><d:propstat>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>"""
    bodies: list[str] = []

    async def report(_client, body: str) -> tuple[int, str]:
        bodies.append(body)
        if "free-busy-query" in body:
            return 403, ""
        return 207, occupied if "20270101T080000Z" in body else empty

    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    mocker.patch.object(YandexCalendar, "_report", side_effect=report)
    busy = datetime(2027, 1, 1, 8, tzinfo=UTC)
    free = datetime(2027, 1, 1, 9, tzinfo=UTC)
    assert await calendar.busy((busy, free)) == {busy}
    assert len(bodies) == 3
    assert all("calendar-data" not in request for request in bodies)


@pytest.mark.parametrize(
    ("status", "headers", "attempts"),
    [(503, {}, 2), (503, {"Retry-After": "30"}, 1), (401, {}, 1)],
)
async def test_calendar_retries_only_temporary_report_failures(
    aiohttp_server, mocker, status, headers, attempts
) -> None:
    reports = []

    async def report(request):
        scheme, credentials = request.headers["Authorization"].split(" ", 1)
        assert scheme == "Basic"
        assert b64decode(credentials).decode("utf-8") == "user@yandex.ru:пароль"
        reports.append(await request.text())
        if len(reports) == 1:
            return web.Response(status=status, headers=headers)
        return web.Response(text=RAW_REPORT)

    app = web.Application()
    app.router.add_route("REPORT", "/", report)
    endpoint = await aiohttp_server(app)
    request = aiohttp.ClientSession.request

    def local_report(client, method, _url, **kwargs):
        return request(client, method, endpoint, **kwargs)

    mocker.patch.object(aiohttp.ClientSession, "request", autospec=True, side_effect=local_report)
    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "пароль",
    )
    start = datetime(2027, 1, 1, 6, tzinfo=UTC)
    if attempts == 2:
        assert await calendar.busy((start,)) == {start}
    else:
        with pytest.raises(CalendarUnavailable):
            await calendar.busy((start,))
    assert len(reports) == attempts
    assert len(set(reports)) == 1


@pytest.mark.parametrize("fallback", [False, True])
async def test_busy_event_after_meeting_start_blocks_whole_interval(mocker, fallback) -> None:
    async def report(_client, body: str) -> tuple[int, str]:
        if "free-busy-query" in body:
            return (403, "") if fallback else (200, RAW_REPORT)
        assert any(
            f'start="20270101T050000Z" end="20270101T{hour:02d}0000Z"' in body for hour in (6, 7)
        )
        if 'end="20270101T070000Z"' in body:
            return 207, (
                '<d:multistatus xmlns:d="DAV:"><d:response>'
                "<d:status>HTTP/1.1 200 OK</d:status></d:response></d:multistatus>"
            )
        return 207, '<d:multistatus xmlns:d="DAV:"/>'

    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    mocker.patch.object(YandexCalendar, "_report", side_effect=report)
    start = datetime(2027, 1, 1, 5, tzinfo=UTC)
    assert await calendar.busy((start,), {start: start.replace(hour=7)}) == {start}
    assert await calendar.busy((start,), {start: start.replace(hour=6)}) == set()


async def test_sync_refreshes_busy_intervals_and_expires_cached_availability(mocker) -> None:
    start = datetime(2027, 1, 1, 5, tzinfo=UTC)
    clock = FixedClock(start - timedelta(hours=1))
    mandates = InMemoryMandateStore(SequentialIdGenerator(), clock)
    sync = CalendarSync(InMemoryCalendarLinks(), mandates, clock)
    owner = owner_for_user(1)
    calendar = YandexCalendar(
        "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
        "user@yandex.ru",
        "app-password",
    )
    mandate = build_meeting_mandate(
        MandateDraftWire(
            template="meeting",
            time_slots=[f"{start.isoformat()}/{start.replace(hour=9).isoformat()}"],
            places=["office"],
        ),
        "UTC",
    )
    stored = await mandates.save_draft(owner, mandate, b"m" * 32)
    await mandates.activate(stored.id, b"signature")
    await sync.set(owner, calendar)
    blank = "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\nEND:VFREEBUSY\nEND:VCALENDAR"
    weekly_report = RAW_REPORT.replace("DTEND:20270102T000000Z", "DTEND:20270108T040000Z")
    reports = mocker.patch.object(
        YandexCalendar,
        "_report",
        side_effect=[(200, weekly_report), (200, blank), (200, RAW_REPORT)],
    )

    await sync.refresh_all()
    snapshot = sync.snapshot(owner, calendar)
    assert snapshot is not None
    assert snapshot.blocked_slots == {start}
    assert snapshot.busy_intervals == parse_busy(RAW_REPORT)
    compiled = compile_mandate(mandate)
    assert compiled.constraints.mask().any()
    filtered = await with_calendar(
        sync, owner, mandate, compiled, now=clock.now(), use_snapshot=True
    )
    assert not filtered.constraints.mask().any()
    assert await sync.busy(owner, calendar, (start,), {start: start.replace(hour=6)}) == set()
    assert await sync.busy(owner, calendar, (start,), {start: start.replace(hour=7)}) == {start}
    assert reports.await_count == 1

    clock.advance(timedelta(minutes=1))
    await sync.sync(owner)
    assert sync.checked_at(owner, calendar) == clock.now()
    filtered = await with_calendar(
        sync, owner, mandate, compiled, now=clock.now(), use_snapshot=True
    )
    assert filtered.constraints.mask().any()
    assert await sync.busy(owner, calendar, (start,), {start: start.replace(hour=7)}) == set()
    assert reports.await_count == 2

    clock.advance(timedelta(minutes=5))
    assert await sync.busy(owner, calendar, (start,), {start: start.replace(hour=7)}) == {start}
    assert reports.await_count == 3
    reports.side_effect = CalendarUnavailable
    with pytest.raises(CalendarUnavailable):
        await sync.sync(owner)
    assert sync.checked_at(owner, calendar) is None
    await sync.set(owner, None)
    await sync.refresh_all()
    assert sync.checked_at(owner, calendar) is None
    assert reports.await_count == 4
