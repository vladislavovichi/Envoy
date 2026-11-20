import asyncio
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit
from xml.etree import ElementTree

import aiohttp
from pydantic import TypeAdapter

from envoy.app.meeting_bookings import Interval, MeetingBookings, overlaps
from envoy.domain.ids import OwnerId, SessionId
from envoy.mandate.compiler import CompiledMandate, Constraints
from envoy.mandate.schema import Cmp, DatetimeIssue, Mandate

_SECOND = timedelta(seconds=1)
_ICAL_TIME = "%Y%m%dT%H%M%SZ"
_DURATION = TypeAdapter(timedelta)
_RESPONSE = "{DAV:}response"


class CalendarUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class YandexCalendar:
    url: str
    login: str
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        url = urlsplit(self.url)
        if (
            url.scheme != "https"
            or url.netloc != "caldav.yandex.ru"
            or not re.fullmatch(r"/calendars/[\w.@%+\-]+/events-[\w-]+/?", url.path, re.ASCII)
            or url.query
            or url.fragment
            or not self.login
            or ":" in self.login
            or not self.password
        ):
            raise ValueError("Invalid Yandex Calendar credentials")

    async def busy(
        self, slots: tuple[datetime, ...], ends: dict[datetime, datetime] | None = None
    ) -> frozenset[datetime]:
        if not slots:
            return frozenset()
        intervals = {slot: (slot, (ends or {}).get(slot, slot + _SECOND)) for slot in slots}
        start, end = min(slots), max(finish for _, finish in intervals.values())
        timeout = aiohttp.ClientTimeout(total=8)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as client:
                body = (
                    '<c:free-busy-query xmlns:c="urn:ietf:params:xml:ns:caldav">'
                    f"{_range(start, end)}</c:free-busy-query>"
                )
                status, result = await self._report(client, body)
                if status == 200:
                    occupied = parse_busy(result)
                    return frozenset(
                        slot
                        for slot, interval in intervals.items()
                        if any(overlaps(interval, event) for event in occupied)
                    )
                if status in (400, 403, 405, 501):
                    async with asyncio.timeout(12):
                        return await self._busy_by_slot(client, intervals)
        except aiohttp.ClientError, TimeoutError, UnicodeError:
            raise CalendarUnavailable from None
        raise CalendarUnavailable

    async def _report(self, client: aiohttp.ClientSession, body: str) -> tuple[int, str]:
        async with client.request(
            "REPORT",
            self.url,
            data=body.encode(),
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            auth=aiohttp.BasicAuth(self.login, self.password, encoding="utf-8"),
            allow_redirects=False,
        ) as response:
            if response.status not in (200, 207):
                return response.status, ""
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    raise CalendarUnavailable
            return response.status, data.decode("utf-8-sig")

    async def _busy_by_slot(
        self, client: aiohttp.ClientSession, intervals: dict[datetime, Interval]
    ) -> frozenset[datetime]:
        limit = asyncio.Semaphore(4)

        async def occupied(interval: Interval) -> bool:
            body = (
                '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                "<d:prop><d:getetag/></d:prop><c:filter>"
                '<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                f"{_range(*interval)}</c:comp-filter></c:comp-filter>"
                "</c:filter></c:calendar-query>"
            )
            async with limit:
                status, result = await self._report(client, body)
            if status != 207:
                raise CalendarUnavailable
            return has_calendar_matches(result)

        pending = [asyncio.create_task(occupied(interval)) for interval in intervals.values()]
        try:
            matches = await asyncio.gather(*pending)
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        return frozenset(slot for slot, match in zip(intervals, matches, strict=True) if match)


def _range(start: datetime, end: datetime) -> str:
    return (
        f'<c:time-range start="{start.astimezone(UTC):{_ICAL_TIME}}" '
        f'end="{end.astimezone(UTC):{_ICAL_TIME}}"/>'
    )


def _parse_time(value: str) -> datetime:
    return datetime.strptime(value, _ICAL_TIME).replace(tzinfo=UTC)


def _period(value: str) -> tuple[datetime, datetime]:
    start, end = value.split("/")
    begin = _parse_time(start)
    if end.startswith("P"):
        finish = begin + _DURATION.validate_python(end)
    else:
        finish = _parse_time(end)
    if finish <= begin:
        raise ValueError
    return begin, finish


def parse_busy(raw: str) -> tuple[tuple[datetime, datetime], ...]:
    lines = re.sub(r"\r?\n[ \t]", "", raw).strip().splitlines()
    if (
        lines[:1] != ["BEGIN:VCALENDAR"]
        or lines[-1:] != ["END:VCALENDAR"]
        or lines.count("BEGIN:VFREEBUSY") != 1
        or lines.count("END:VFREEBUSY") != 1
    ):
        raise CalendarUnavailable
    first, last = lines.index("BEGIN:VFREEBUSY"), lines.index("END:VFREEBUSY")
    if last < first or any(
        line.startswith("BEGIN:")
        for line in lines[1:first] + lines[first + 1 : last] + lines[last + 1 :]
    ):
        raise CalendarUnavailable
    intervals: list[tuple[datetime, datetime]] = []
    try:
        for line in lines[first + 1 : last]:
            field, _, value = line.partition(":")
            name, *params = field.upper().split(";")
            if name == "FREEBUSY" and "FBTYPE=FREE" not in params:
                intervals.extend(_period(item) for item in value.split(","))
    except ValueError, OverflowError:
        raise CalendarUnavailable from None
    return tuple(intervals)


def has_calendar_matches(raw: str) -> bool:
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise CalendarUnavailable from None
    if root.tag != "{DAV:}multistatus":
        raise CalendarUnavailable
    matches = root.findall(_RESPONSE)
    for response in matches:
        statuses = response.findall("{DAV:}status") + response.findall(
            "{DAV:}propstat/{DAV:}status"
        )
        if not any((status.text or "").split()[1:2] == ["200"] for status in statuses):
            raise CalendarUnavailable
    return bool(matches)


class CalendarLinks(Protocol):
    async def get(self, owner: OwnerId) -> YandexCalendar | None: ...
    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None: ...


class InMemoryCalendarLinks:
    def __init__(self) -> None:
        self._links: dict[OwnerId, YandexCalendar] = {}

    async def get(self, owner: OwnerId) -> YandexCalendar | None:
        return self._links.get(owner)

    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None:
        if calendar is None:
            self._links.pop(owner, None)
        else:
            self._links[owner] = calendar


async def with_calendar(
    links: CalendarLinks | None,
    owner: OwnerId,
    mandate: Mandate,
    compiled: CompiledMandate,
    *,
    now: datetime | None = None,
    bookings: MeetingBookings | None = None,
    session: SessionId | None = None,
) -> CompiledMandate:
    time = next((issue for issue in compiled.grid.issues if isinstance(issue, DatetimeIssue)), None)
    if compiled.template != "meeting" or time is None:
        return compiled
    busy = {slot for slot in time.choices if now is not None and slot <= now}
    ends = {slot: end for slot, end in time.end_times().items() if end is not None}
    intervals = {
        slot: (slot, ends.get(slot, slot + _SECOND)) for slot in time.choices if slot not in busy
    }
    if bookings is not None and intervals:
        window = min(intervals), max(end for _, end in intervals.values())
        reserved = await bookings.busy(owner, window, session)
        busy.update(
            slot
            for slot, interval in intervals.items()
            if any(overlaps(interval, item) for item in reserved)
        )
    remaining = tuple(slot for slot in intervals if slot not in busy)
    if links is not None and remaining:
        calendar = await links.get(owner)
        if calendar is not None:
            busy.update(
                await calendar.busy(remaining, ends) if ends else await calendar.busy(remaining)
            )
    if not busy:
        return compiled
    predicate = Cmp(
        kind="cmp", issue=time.id, op="not_in", value=[slot.isoformat() for slot in sorted(busy)]
    )
    return replace(
        compiled,
        constraints=Constraints(
            compiled.grid, [*mandate.hard_constraints, *mandate.reservation.constraints, predicate]
        ),
    )
