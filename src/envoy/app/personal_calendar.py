import asyncio
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit
from xml.etree import ElementTree

import aiohttp
import structlog
from pydantic import TypeAdapter
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from envoy.app.meeting_bookings import Interval, MeetingBookings, overlaps
from envoy.domain.ids import OwnerId, SessionId
from envoy.mandate.compiler import CompiledMandate, Constraints
from envoy.mandate.ports import MandateStore
from envoy.mandate.schema import Cmp, DatetimeIssue, Mandate
from envoy.ports.clock import Clock

_SECOND = timedelta(seconds=1)
_ICAL_TIME = "%Y%m%dT%H%M%SZ"
_DURATION = TypeAdapter(timedelta)
_RESPONSE = "{DAV:}response"
_REPORT_RETRY_STATUSES = frozenset({502, 503, 504})
SYNC_INTERVAL = timedelta(minutes=5)
logger = structlog.get_logger()


class CalendarUnavailable(RuntimeError):
    pass


class _RetryableReportError(CalendarUnavailable):
    pass


def _retry_report(error: BaseException) -> bool:
    if isinstance(error, aiohttp.ClientSSLError | aiohttp.ClientConnectorDNSError):
        return False
    return isinstance(error, _RetryableReportError | aiohttp.ClientConnectionError | TimeoutError)


@dataclass(frozen=True)
class CalendarAvailability:
    window: Interval
    occupied: tuple[Interval, ...] | None = None
    checked_ends: dict[datetime, datetime] = field(default_factory=dict)
    busy_slots: frozenset[datetime] = frozenset()

    def busy(self, ends: dict[datetime, datetime]) -> frozenset[datetime] | None:
        occupied = self.occupied
        if occupied is not None:
            start, end = self.window
            if all(start <= slot and finish <= end for slot, finish in ends.items()):
                return frozenset(
                    slot
                    for slot, finish in ends.items()
                    if any(overlaps((slot, finish), event) for event in occupied)
                )
        elif ends.items() <= self.checked_ends.items():
            return self.busy_slots.intersection(ends)
        return None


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
        checked = {slot: (ends or {}).get(slot, slot + _SECOND) for slot in slots}
        result = (await self.availability(checked)).busy(checked)
        assert result is not None
        return result

    async def availability(
        self, ends: dict[datetime, datetime], *, window: Interval | None = None
    ) -> CalendarAvailability:
        window = window or (min(ends), max(ends.values()))
        timeout = aiohttp.ClientTimeout(total=8, connect=3)
        try:
            async with asyncio.timeout(20), aiohttp.ClientSession(timeout=timeout) as client:
                body = (
                    '<c:free-busy-query xmlns:c="urn:ietf:params:xml:ns:caldav">'
                    f"{_range(*window)}</c:free-busy-query>"
                )
                status, result = await self._report(client, body)
                if status == 200:
                    return CalendarAvailability(window, occupied=parse_busy(result))
                if status in (400, 403, 405, 501):
                    async with asyncio.timeout(12):
                        intervals = {slot: (slot, end) for slot, end in ends.items()}
                        busy = await self._busy_by_slot(client, intervals)
                    return CalendarAvailability(window, checked_ends=ends, busy_slots=busy)
        except aiohttp.ClientError, TimeoutError, UnicodeError:
            raise CalendarUnavailable from None
        raise CalendarUnavailable

    async def _report(self, client: aiohttp.ClientSession, body: str) -> tuple[int, str]:
        return await AsyncRetrying(
            retry=retry_if_exception(_retry_report),
            stop=stop_after_attempt(2),
            wait=wait_random_exponential(multiplier=0.25, max=0.25),
            reraise=True,
        )(self._report_once, client, body)

    async def _report_once(self, client: aiohttp.ClientSession, body: str) -> tuple[int, str]:
        async with client.request(
            "REPORT",
            self.url,
            data=body.encode(),
            headers={
                "Authorization": aiohttp.encode_basic_auth(self.login, self.password),
                "Depth": "1",
                "Content-Type": "application/xml; charset=utf-8",
            },
            allow_redirects=False,
        ) as response:
            if response.status in _REPORT_RETRY_STATUSES:
                if "Retry-After" in response.headers:
                    raise CalendarUnavailable
                raise _RetryableReportError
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
    async def owners(self) -> tuple[OwnerId, ...]: ...
    async def get(self, owner: OwnerId) -> YandexCalendar | None: ...
    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None: ...
    async def configured(self, owner: OwnerId) -> bool: ...
    async def set_enabled(self, owner: OwnerId, enabled: bool) -> bool: ...


class InMemoryCalendarLinks:
    def __init__(self) -> None:
        self._links: dict[OwnerId, YandexCalendar] = {}
        self._disabled: set[OwnerId] = set()

    async def owners(self) -> tuple[OwnerId, ...]:
        return tuple(owner for owner in self._links if owner not in self._disabled)

    async def get(self, owner: OwnerId) -> YandexCalendar | None:
        return self._links.get(owner) if owner not in self._disabled else None

    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None:
        self._disabled.discard(owner)
        if calendar is None:
            self._links.pop(owner, None)
        else:
            self._links[owner] = calendar

    async def configured(self, owner: OwnerId) -> bool:
        return owner in self._links

    async def set_enabled(self, owner: OwnerId, enabled: bool) -> bool:
        if owner not in self._links:
            return False
        if enabled:
            self._disabled.discard(owner)
        else:
            self._disabled.add(owner)
        return True


@dataclass(frozen=True)
class CalendarSnapshot:
    calendar: YandexCalendar
    checked_at: datetime
    availability: CalendarAvailability
    blocked_slots: frozenset[datetime] = frozenset()
    busy_intervals: tuple[Interval, ...] = ()


class CalendarSync:
    def __init__(self, links: CalendarLinks, mandates: MandateStore, clock: Clock) -> None:
        self._links = links
        self._mandates = mandates
        self._clock = clock
        self._snapshots: dict[OwnerId, CalendarSnapshot] = {}
        self._pending: dict[OwnerId, asyncio.Task[CalendarSnapshot | None]] = {}
        self._worker: asyncio.Task[None] | None = None

    async def owners(self) -> tuple[OwnerId, ...]:
        return await self._links.owners()

    async def get(self, owner: OwnerId) -> YandexCalendar | None:
        return await self._links.get(owner)

    async def set(self, owner: OwnerId, calendar: YandexCalendar | None) -> None:
        await self._links.set(owner, calendar)
        self._snapshots.pop(owner, None)

    async def configured(self, owner: OwnerId) -> bool:
        return await self._links.configured(owner)

    async def set_enabled(self, owner: OwnerId, enabled: bool) -> bool:
        changed = await self._links.set_enabled(owner, enabled)
        self._snapshots.pop(owner, None)
        return changed

    def snapshot(self, owner: OwnerId, calendar: YandexCalendar) -> CalendarSnapshot | None:
        snapshot = self._snapshots.get(owner)
        return snapshot if snapshot is not None and snapshot.calendar == calendar else None

    def checked_at(self, owner: OwnerId, calendar: YandexCalendar) -> datetime | None:
        snapshot = self.snapshot(owner, calendar)
        return snapshot.checked_at if snapshot is not None else None

    async def busy(
        self,
        owner: OwnerId,
        calendar: YandexCalendar,
        slots: tuple[datetime, ...],
        ends: dict[datetime, datetime],
    ) -> frozenset[datetime]:
        snapshot = self._snapshots.get(owner)
        if (
            snapshot is not None
            and snapshot.calendar == calendar
            and self._clock.now() - snapshot.checked_at < SYNC_INTERVAL
        ):
            checked = {slot: ends.get(slot, slot + _SECOND) for slot in slots}
            busy = snapshot.availability.busy(checked)
            if busy is not None:
                return busy
        return await calendar.busy(slots, ends) if ends else await calendar.busy(slots)

    async def sync(self, owner: OwnerId) -> CalendarSnapshot | None:
        task = self._pending.get(owner)
        if task is None:
            task = asyncio.create_task(self._sync(owner))
            self._pending[owner] = task
        return await task

    async def _sync(self, owner: OwnerId) -> CalendarSnapshot | None:
        self._snapshots.pop(owner, None)
        try:
            calendar = await self.get(owner)
            if calendar is None:
                return None
            now = self._clock.now()
            stored = await self._mandates.active(owner)
            time = (
                next(
                    (
                        issue
                        for issue in stored.mandate.issues
                        if isinstance(issue, DatetimeIssue) and issue.id == "time"
                    ),
                    None,
                )
                if stored is not None and stored.mandate.template == "meeting"
                else None
            )
            intervals = {
                start: end or start + _SECOND
                for start, end in (time.end_times().items() if time is not None else ())
                if start > now
            }
            window = now, (
                max(now + timedelta(days=7), *intervals.values())
                if intervals
                else now + timedelta(days=7)
            )
            availability = await calendar.availability(
                intervals or {now: now + _SECOND}, window=window
            )
            if await self.get(owner) != calendar:
                return None
            blocked = availability.busy(intervals) if intervals else frozenset()
            assert blocked is not None
            busy_intervals = availability.occupied
            if busy_intervals is None:
                busy_intervals = tuple((start, intervals[start]) for start in sorted(blocked))
            snapshot = CalendarSnapshot(
                calendar, self._clock.now(), availability, blocked, busy_intervals
            )
            self._snapshots[owner] = snapshot
            return snapshot
        finally:
            self._pending.pop(owner, None)

    async def refresh_all(self) -> None:
        limit = asyncio.Semaphore(4)

        async def refresh(owner: OwnerId) -> None:
            async with limit:
                try:
                    await self.sync(owner)
                except CalendarUnavailable:
                    logger.warning("yandex_calendar_sync_failed")

        async with asyncio.TaskGroup() as group:
            for owner in await self.owners():
                group.create_task(refresh(owner))

    async def _run(self) -> None:
        while True:
            started = asyncio.get_running_loop().time()
            try:
                await self.refresh_all()
            except Exception:
                logger.warning("yandex_calendar_poll_failed")
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0, SYNC_INTERVAL.total_seconds() - elapsed))

    async def start(self) -> None:
        self._worker = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)


async def calendar_meeting_starts(
    links: CalendarLinks | None,
    owner: OwnerId,
    windows: dict[datetime, datetime | None],
    now: datetime,
    *,
    fresh: bool = False,
) -> tuple[datetime, ...] | None:
    ends: dict[datetime, datetime] = {}
    for start, end in windows.items():
        if end is not None and end > now:
            start = max(start, now)
            ends[start] = max(ends.get(start, end), end)
    if links is None or not ends or (calendar := await links.get(owner)) is None:
        return ()
    window = min(ends), max(ends.values())
    availability = None
    if isinstance(links, CalendarSync):
        snapshot = links.snapshot(owner, calendar)
        if fresh or snapshot is None or now - snapshot.checked_at >= SYNC_INTERVAL:
            snapshot = await links.sync(owner)
        if snapshot is None:
            return ()
        cached = snapshot.availability
        if (
            cached.window[0] <= window[0]
            and window[1] <= cached.window[1]
            and (cached.occupied is not None or ends.items() <= cached.checked_ends.items())
        ):
            availability = cached
    if availability is None:
        availability = await calendar.availability(ends, window=window)
    if availability.occupied is None:
        # A calendar-query can report a conflict without the event's actual end.
        return None if availability.busy_slots else ()
    return tuple(
        sorted(
            {
                end
                for _, end in availability.occupied
                if any(start <= end < finish for start, finish in ends.items())
            }
        )
    )


async def with_calendar(
    links: CalendarLinks | None,
    owner: OwnerId,
    mandate: Mandate,
    compiled: CompiledMandate,
    *,
    now: datetime | None = None,
    bookings: MeetingBookings | None = None,
    session: SessionId | None = None,
    use_snapshot: bool = False,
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
        if calendar is not None and use_snapshot and isinstance(links, CalendarSync):
            busy.update(await links.busy(owner, calendar, remaining, ends))
        elif calendar is not None:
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
