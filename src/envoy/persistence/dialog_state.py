import asyncio
from collections.abc import Awaitable
from hashlib import sha256
from typing import cast

from prometheus_client import Gauge
from redis.asyncio import Redis
from redis.exceptions import RedisError

from envoy.app.dialogs import LEASE_SECONDS, ChatKey, DialogStopped, Transition
from envoy.app.meeting_input import MeetingInput
from envoy.observability.metrics import observe

REDIS_UP = Gauge("envoy_redis_up", "Whether Envoy can read Redis server metrics")
REDIS_INFO = {
    "used_memory": Gauge("envoy_redis_memory_used_bytes", "Bytes allocated by Redis"),
    "maxmemory": Gauge("envoy_redis_memory_limit_bytes", "Redis memory limit, zero if unset"),
    "connected_clients": Gauge("envoy_redis_connected_clients", "Clients connected to Redis"),
    "evicted_keys": Gauge("envoy_redis_evicted_keys", "Keys evicted since Redis started"),
}
for gauge in (REDIS_UP, *REDIS_INFO.values()):
    gauge.set(float("nan"))

_TRANSITION = """
local work, stop = KEYS[1], KEYS[2]
local action, token, lifetime = ARGV[1], ARGV[2], tonumber(ARGV[3])
local worker, stopper = redis.call('GET', work), redis.call('GET', stop)

if action == 'start' and not worker and not stopper then
    return redis.call('SET', work, token, 'EX', lifetime) and 1
elseif action == 'stop' and (not stopper or stopper == token) then
    redis.call('SET', stop, token, 'EX', lifetime)
    return not worker and 1 or 0
elseif action == 'renew_work' and worker == token then
    if stopper then
        return -1
    end
    return redis.call('EXPIRE', work, lifetime)
elseif action == 'renew_stop' and stopper == token then
    return redis.call('EXPIRE', stop, lifetime)
elseif action == 'finish' and worker == token then
    return redis.call('DEL', work)
elseif action == 'finish_stop' and stopper == token then
    return redis.call('DEL', stop)
end
return 0
"""


class RedisDialogState:
    def __init__(self, url: str, namespace: str) -> None:
        self._redis = Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
        self._namespace = namespace
        self._transition = self._redis.register_script(_TRANSITION)

    async def transition(self, key: ChatKey, action: Transition, token: str) -> bool:
        digest = sha256(f"{key[0]}:{key[1]}".encode()).hexdigest()
        prefix = f"envoy:dialog:{{{self._namespace}:{digest}}}"
        with observe("redis", action.value) as observed:
            result = cast(
                int,
                await self._transition(
                    keys=[f"{prefix}:work", f"{prefix}:stop"],
                    args=[action, token, LEASE_SECONDS],
                ),
            )
            if result == -1:
                observed.outcome = "stopped"
                raise DialogStopped
            if result == 0:
                observed.outcome = (
                    "busy" if action in (Transition.START, Transition.STOP) else "miss"
                )
            return bool(result)

    def _meeting_input_key(self, owner: int) -> str:
        return f"envoy:meeting-input:{self._namespace}:{owner}"

    async def get_input(self, owner: int) -> MeetingInput | None:
        value = await self._redis.get(self._meeting_input_key(owner))
        return None if value is None else MeetingInput.model_validate_json(value)

    async def set_input(self, owner: int, state: MeetingInput, ttl: int) -> None:
        await self._redis.set(self._meeting_input_key(owner), state.model_dump_json(), ex=ttl)

    async def clear_input(self, owner: int) -> None:
        await self._redis.delete(self._meeting_input_key(owner))

    async def ping(self) -> bool:
        return await cast(Awaitable[bool], self._redis.ping())

    async def collect_metrics(self) -> None:
        try:
            async with asyncio.timeout(2):
                values = await self._redis.info()
        except RedisError, TimeoutError:
            REDIS_UP.set(0)
            values = {}
        else:
            REDIS_UP.set(1)
        for key, gauge in REDIS_INFO.items():
            gauge.set(values.get(key, float("nan")))

    async def close(self) -> None:
        await self._redis.aclose()
