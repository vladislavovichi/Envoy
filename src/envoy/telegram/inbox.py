from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from tenacity import AsyncRetrying, retry_if_exception_type, wait_exponential

from envoy.domain.telegram import Update
from envoy.telegram.ports import UpdateSource

type Dialog = tuple[str, int]


@dataclass(frozen=True)
class IncomingUpdate:
    update_id: int
    payload: dict[str, Any]
    dialog: Dialog | None


@dataclass(frozen=True)
class InboxEntry:
    position: int
    update: IncomingUpdate


class UpdateInbox(Protocol):
    async def put(self, bot_id: int, updates: Sequence[IncomingUpdate]) -> None: ...
    async def pending(self, bot_id: int, after: int) -> list[InboxEntry]: ...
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
            if bot == bot_id and entry.position > after
        ][:100]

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


async def retry_delivery[T](operation: Callable[[], Awaitable[T]]) -> T:
    async for attempt in AsyncRetrying(
        retry=retry_if_exception_type(Exception),
        wait=wait_exponential(multiplier=0.25, max=30),
        reraise=True,
    ):
        with attempt:
            return await operation()
    raise AssertionError("Retry loop exhausted")
