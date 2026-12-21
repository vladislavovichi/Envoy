from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

import structlog

from envoy.telegram.outbound import RetryAfter, TelegramConnectError, TransientSendError
from envoy.telegram.ports import SendRejected

logger = structlog.get_logger()

type DeliveryState = Literal["pending", "sending", "sent", "rejected", "unknown"]


@dataclass(frozen=True)
class Delivery:
    state: DeliveryState
    message_id: int = 0


class DeliveryStore(Protocol):
    async def ensure(self, key: str) -> Delivery: ...
    async def claim(self, key: str, expected: DeliveryState) -> bool: ...
    async def resolve(self, key: str, delivery: Delivery) -> None: ...


class MemoryDeliveryStore:
    def __init__(self) -> None:
        self._deliveries: dict[str, Delivery] = {}

    async def ensure(self, key: str) -> Delivery:
        return self._deliveries.setdefault(key, Delivery("pending"))

    async def claim(self, key: str, expected: DeliveryState) -> bool:
        if self._deliveries[key].state != expected:
            return False
        self._deliveries[key] = Delivery("sending")
        return True

    async def resolve(self, key: str, delivery: Delivery) -> None:
        self._deliveries[key] = delivery


async def deliver(
    store: DeliveryStore,
    key: str,
    send: Callable[[], Awaitable[int]],
    *,
    edit: bool = False,
    retry_rejected: bool = False,
) -> Delivery:
    current = await store.ensure(key)
    can_retry = (edit and current.state == "sending") or (
        retry_rejected and current.state == "rejected"
    )
    if current.state != "pending" and not can_retry:
        return current
    if not await store.claim(key, current.state):
        return await store.ensure(key)
    try:
        result = Delivery("sent", await send())
    except SendRejected:
        result = Delivery("rejected")
    except RetryAfter, TelegramConnectError:
        await store.resolve(key, Delivery("pending"))
        raise
    except TransientSendError:
        if edit:
            await store.resolve(key, Delivery("pending"))
            raise
        # Telegram cannot correlate a send whose acknowledgement was lost.
        logger.warning("telegram_send_unknown")
        result = Delivery("unknown")
    await store.resolve(key, result)
    return result
