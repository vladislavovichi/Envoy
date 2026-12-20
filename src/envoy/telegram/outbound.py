import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from time import perf_counter
from typing import Any, cast

from aiolimiter import AsyncLimiter
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    stop_before_delay,
    wait_random_exponential,
)

from envoy.domain.telegram import ReplyMarkup, SentMessage, TextEntity
from envoy.observability.metrics import QUEUE_DEPTH, QUEUE_WAIT, observe
from envoy.ports.clock import Clock
from envoy.telegram.ports import MessageSender, WidgetTransport


class RetryAfter(Exception):
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        super().__init__("Telegram rate limit exceeded")


class TransientSendError(Exception):
    pass


class TelegramConnectError(TransientSendError):
    """The request could not be sent."""


def telegram_retry_wait(state: RetryCallState, maximum_backoff: float) -> float:
    error = state.outcome.exception() if state.outcome is not None else None
    if isinstance(error, RetryAfter):
        seconds = error.seconds if isfinite(error.seconds) else maximum_backoff
        return max(seconds, 0.001)
    return float(wait_random_exponential(multiplier=0.1, max=maximum_backoff)(state))


@dataclass
class PendingCall:
    operation: Callable[[], Awaitable[Any]]
    result: asyncio.Future[Any]
    queued_at: float
    replay_safe: bool
    running: asyncio.Task[Any] | None = None


class OutboundQueue:
    def __init__(
        self,
        sender: MessageSender,
        global_rate: float,
        per_chat_rate: float,
        max_retry_after: float,
        clock: Clock,
    ) -> None:
        if any(
            not isfinite(value) or value <= 0
            for value in [global_rate, per_chat_rate, max_retry_after]
        ):
            raise ValueError("Rates and maximum retry delay must be finite and positive")
        self._sender = sender
        self._global = AsyncLimiter(1, 1 / global_rate)
        self._admission_interval = min(1 / global_rate, 1 / per_chat_rate, 0.05)
        self._admission_changed = asyncio.Event()
        self._per_chat_rate = per_chat_rate
        self._max_retry_after = max_retry_after
        self._clock = clock
        self._limiters: dict[int | str, AsyncLimiter] = {}
        self._queues: dict[int | str, asyncio.Queue[PendingCall]] = {}
        self._workers: dict[int | str, asyncio.Task[None]] = {}
        self._closing = False
        self._closed = asyncio.Event()

    async def submit(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: ReplyMarkup | None = None,
        business_connection_id: str | None = None,
        thread_id: int | None = None,
        entities: tuple[TextEntity, ...] = (),
    ) -> SentMessage:
        sender = self._sender

        async def send() -> SentMessage:
            formatting = {"entities": entities} if entities else {}
            return await sender.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
                business_connection_id=business_connection_id,
                thread_id=thread_id,
                **formatting,
            )

        return await self.call(chat_id, send)

    async def call[T](
        self,
        chat_id: int | str,
        operation: Callable[[], Awaitable[T]],
        *,
        replay_safe: bool = False,
    ) -> T:
        if self._closing:
            raise RuntimeError("Outbound queue is closed")
        result: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        queue = self._queues.setdefault(chat_id, asyncio.Queue())
        pending = PendingCall(operation, result, perf_counter(), replay_safe)
        queue.put_nowait(pending)
        QUEUE_DEPTH.inc()
        worker = self._workers.get(chat_id)
        if worker is None or worker.done():
            self._workers[chat_id] = asyncio.create_task(self._drain(chat_id, queue))
        try:
            return cast(T, await result)
        except asyncio.CancelledError:
            if pending.running is not None:
                pending.running.cancel()
                await asyncio.gather(pending.running, return_exceptions=True)
            raise

    def _can_retry(self, error: BaseException, *, replay_safe: bool) -> bool:
        if isinstance(error, RetryAfter):
            return isfinite(error.seconds) and error.seconds <= self._max_retry_after
        return isinstance(error, TelegramConnectError) or (
            replay_safe and isinstance(error, TransientSendError)
        )

    async def _admit(self, limiter: AsyncLimiter) -> None:
        while not (limiter.has_capacity() and self._global.has_capacity()):
            self._admission_changed.clear()
            try:
                await asyncio.wait_for(
                    self._admission_changed.wait(), timeout=self._admission_interval
                )
            except TimeoutError:
                pass
        await self._global.acquire()
        await limiter.acquire()
        self._admission_changed.set()

    async def _drain(self, chat_id: int | str, queue: asyncio.Queue[PendingCall]) -> None:
        limiter = self._limiters.setdefault(chat_id, AsyncLimiter(1, 1 / self._per_chat_rate))
        while not queue.empty():
            pending = queue.get_nowait()
            QUEUE_DEPTH.dec()
            try:
                if pending.result.cancelled():
                    continue
                pending.running = asyncio.create_task(self._execute(pending, limiter))
                outcome = await pending.running
                if not pending.result.done():
                    pending.result.set_result(outcome)
            except asyncio.CancelledError:
                if not pending.result.cancelled():
                    raise
            except Exception as exc:
                if not pending.result.done():
                    pending.result.set_exception(exc)
            finally:
                queue.task_done()

    async def _execute(self, pending: PendingCall, limiter: AsyncLimiter) -> Any:
        with observe("telegram_outbound", "call"):
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(
                    lambda error: self._can_retry(error, replay_safe=pending.replay_safe)
                ),
                stop=stop_after_attempt(5) | stop_before_delay(self._max_retry_after + 10),
                wait=lambda state: telegram_retry_wait(state, self._max_retry_after),
                reraise=True,
            ):
                with attempt:
                    await self._admit(limiter)
                    if attempt.retry_state.attempt_number == 1:
                        QUEUE_WAIT.observe(perf_counter() - pending.queued_at)
                    return await pending.operation()
        raise RuntimeError("Outbound retry ended without a result")

    async def run(self) -> None:
        await self._closed.wait()

    async def close(self) -> None:
        self._closing = True
        await asyncio.gather(*self._workers.values())
        self._closed.set()


class QueuedWidgetTransport:
    def __init__(self, transport: WidgetTransport, queue: OutboundQueue) -> None:
        self._transport = transport
        self._queue = queue

    async def send_widget(
        self,
        chat_id: int,
        html: str,
        state: str,
        caption: str,
        *,
        thread_id: int | None,
        allow_queries: bool,
        reply_markup: ReplyMarkup | None = None,
    ) -> int:
        transport = self._transport

        async def send() -> int:
            return await transport.send_widget(
                chat_id,
                html,
                state,
                caption,
                thread_id=thread_id,
                allow_queries=allow_queries,
                reply_markup=reply_markup,
            )

        return await self._queue.call(chat_id, send)

    async def edit_widget(self, chat_id: int, message_id: int, state: str) -> None:
        transport = self._transport

        async def edit() -> None:
            await transport.edit_widget(chat_id, message_id, state)

        await self._queue.call(chat_id, edit, replay_safe=True)

    async def answer_widget(self, query_id: str, data: str, *, deadline: datetime) -> None:
        await self._transport.answer_widget(query_id, data, deadline=deadline)
