from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from math import isfinite
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.exc import DBAPIError, OperationalError
from tenacity import AsyncRetrying, retry_if_exception, wait_exponential

from envoy.domain.telegram import Update
from envoy.payments.stars_api import StarsUnavailable
from envoy.telegram.outbound import RetryAfter, TransientSendError
from envoy.telegram.ports import UpdateSource

type Dialog = tuple[str, int]


@dataclass(frozen=True)
class IncomingUpdate:
    update_id: int
    payload: dict[str, Any]
    dialog: Dialog | None
    stop_candidate: bool = False


@dataclass(frozen=True)
class InboxEntry:
    position: int
    update: IncomingUpdate
    attempts: int = 0
    retry_at: datetime | None = None
    failure: str | None = None
    terminal: bool = False


class UpdateInbox(Protocol):
    async def put(self, bot_id: int, updates: Sequence[IncomingUpdate]) -> None: ...
    async def pending(self, bot_id: int, after: int) -> list[InboxEntry]: ...
    async def ready(
        self, bot_id: int, now: datetime, *, priority: bool | None
    ) -> InboxEntry | None: ...
    async def current(self, bot_id: int, entry: InboxEntry) -> bool: ...
    async def demote(self, bot_id: int, entry: InboxEntry) -> None: ...
    async def fail(
        self, bot_id: int, entry: InboxEntry, failure: str, retry_at: datetime | None
    ) -> None: ...
    async def terminal(self, bot_id: int) -> list[tuple[int, int, str]]: ...
    async def replay(self, bot_id: int, update_id: int) -> bool: ...
    async def complete(
        self, bot_id: int, entry: InboxEntry, *, supersede: bool = False
    ) -> None: ...


class MemoryUpdateInbox:
    def __init__(self) -> None:
        self._position = 0
        self._seen: set[tuple[int, int]] = set()
        self._pending: dict[tuple[int, int], InboxEntry] = {}

    async def put(self, bot_id: int, updates: Sequence[IncomingUpdate]) -> None:
        for update in updates:
            key = (bot_id, update.update_id)
            if key not in self._seen:
                self._seen.add(key)
                self._position += 1
                self._pending[key] = InboxEntry(self._position, update)

    async def pending(self, bot_id: int, after: int) -> list[InboxEntry]:
        return [
            entry
            for (bot, _), entry in self._pending.items()
            if bot == bot_id and entry.position > after and not entry.terminal
        ][:100]

    async def ready(
        self, bot_id: int, now: datetime, *, priority: bool | None
    ) -> InboxEntry | None:
        blocked: set[Dialog] = set()
        for (bot, _), entry in self._pending.items():
            dialog = entry.update.dialog
            if bot != bot_id or entry.terminal or (priority and not entry.update.stop_candidate):
                continue
            if dialog is not None:
                if dialog in blocked:
                    continue
                blocked.add(dialog)
            if (priority is None or entry.update.stop_candidate == priority) and (
                entry.retry_at is None or entry.retry_at <= now
            ):
                return entry
        return None

    async def current(self, bot_id: int, entry: InboxEntry) -> bool:
        return self._pending.get((bot_id, entry.update.update_id)) == entry

    async def demote(self, bot_id: int, entry: InboxEntry) -> None:
        if await self.current(bot_id, entry):
            self._pending[bot_id, entry.update.update_id] = replace(
                entry, update=replace(entry.update, stop_candidate=False)
            )

    async def fail(
        self, bot_id: int, entry: InboxEntry, failure: str, retry_at: datetime | None
    ) -> None:
        if await self.current(bot_id, entry):
            self._pending[bot_id, entry.update.update_id] = replace(
                entry,
                attempts=entry.attempts + 1,
                failure=failure,
                retry_at=retry_at,
                terminal=retry_at is None,
            )

    async def terminal(self, bot_id: int) -> list[tuple[int, int, str]]:
        return [
            (entry.update.update_id, entry.attempts, entry.failure or "")
            for (bot, _), entry in self._pending.items()
            if bot == bot_id and entry.terminal
        ][:32]

    async def replay(self, bot_id: int, update_id: int) -> bool:
        key = (bot_id, update_id)
        entry = self._pending.get(key)
        if entry is None or not entry.terminal:
            return False
        # The operator replay goes behind work already admitted for this dialog.
        self._position += 1
        del self._pending[key]
        self._pending[key] = replace(
            entry,
            position=self._position,
            attempts=0,
            retry_at=None,
            failure=None,
            terminal=False,
        )
        return True

    async def complete(self, bot_id: int, entry: InboxEntry, *, supersede: bool = False) -> None:
        if supersede:
            for key, older in list(self._pending.items()):
                if (
                    key[0] == bot_id
                    and older.position < entry.position
                    and older.update.dialog == entry.update.dialog
                ):
                    del self._pending[key]
            return
        self._pending.pop((bot_id, entry.update.update_id), None)


@dataclass(frozen=True)
class UpdateDelivery:
    update: Update
    acknowledge: Callable[[], Awaitable[None]] | None = None
    supersede: Callable[[], Awaitable[None]] | None = None
    current: Callable[[], Awaitable[bool]] | None = None
    demote: Callable[[], Awaitable[None]] | None = None
    fail: Callable[[str, datetime | None], Awaitable[None]] | None = None
    attempts: int = 0


@runtime_checkable
class DurableDeliverySource(Protocol):
    def inbox_deliveries(self, *, priority: bool | None) -> AsyncGenerator[UpdateDelivery]: ...
    async def ingest_updates(self) -> None: ...


@runtime_checkable
class DeliverySource(Protocol):
    def deliveries(self) -> AsyncGenerator[UpdateDelivery]: ...


async def deliveries(source: UpdateSource) -> AsyncGenerator[UpdateDelivery]:
    if isinstance(source, DeliverySource):
        async with aclosing(source.deliveries()) as stream:
            async for delivery in stream:
                yield delivery
    else:
        async for update in source.updates():
            yield UpdateDelivery(update)


def _database_unavailable(error: BaseException) -> bool:
    return isinstance(error, OperationalError) or (
        isinstance(error, DBAPIError) and error.connection_invalidated
    )


async def record_failure(delivery: UpdateDelivery, error: Exception) -> tuple[str, bool]:
    failure = type(error).__name__[:100]
    if delivery.fail is None:
        return failure, True
    retry_at = None
    if delivery.attempts < 4 and (
        isinstance(error, (RetryAfter, TransientSendError, StarsUnavailable))
        or _database_unavailable(error)
    ):
        delay = 2 ** (delivery.attempts + 1)
        if isinstance(error, RetryAfter) and isfinite(error.seconds):
            delay = max(delay, error.seconds)
        retry_at = datetime.now(UTC) + timedelta(seconds=min(3600, delay))
    await retry_delivery(partial(delivery.fail, failure, retry_at))
    return failure, retry_at is None


async def retry_delivery[T](operation: Callable[[], Awaitable[T]]) -> T:
    async for attempt in AsyncRetrying(
        retry=retry_if_exception(
            lambda error: isinstance(error, OSError) or _database_unavailable(error)
        ),
        wait=wait_exponential(multiplier=0.25, max=30),
        reraise=True,
    ):
        with attempt:
            return await operation()
    raise AssertionError("Retry loop exhausted")
