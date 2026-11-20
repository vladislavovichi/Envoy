from datetime import UTC, datetime

import pytest

from envoy.app.personal_calendar import CalendarUnavailable, YandexCalendar, parse_busy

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
