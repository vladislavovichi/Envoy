import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from errno import ECONNREFUSED, ECONNRESET, EHOSTUNREACH, ENETUNREACH, ETIMEDOUT
from socket import EAI_AGAIN
from time import monotonic

import aiohttp
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

CAILA_UNAVAILABLE = frozenset({500, 502, 503, 504})
CIRCUIT_OPEN = "circuit_open"


class CailaCircuitOpen(Exception):
    pass


def caila_timeout(total: float) -> aiohttp.ClientTimeout:
    return aiohttp.ClientTimeout(total=total, connect=min(5, total))


def _before_send(error: BaseException) -> bool:
    if isinstance(error, aiohttp.ClientConnectorDNSError):
        return error.os_error.errno == EAI_AGAIN
    return isinstance(error, aiohttp.ClientConnectorError) and error.os_error.errno in {
        ECONNREFUSED,
        ECONNRESET,
        EHOSTUNREACH,
        ENETUNREACH,
        ETIMEDOUT,
    }


class CailaUpstream:
    """One circuit per upstream client, used on its owning event loop."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self._failures = 0
        self._open_until: float | None = None
        self._probing = False
        self._generation = 0

    def _record(self, generation: int, failed: bool) -> None:
        # Completions admitted before the circuit opened must not affect recovery.
        if generation != self._generation:
            return
        if not failed:
            self._failures = 0
            self._open_until = None
            return
        self._failures += 1
        if self._failures >= 5:
            self._open_until = monotonic() + 30
            self._generation += 1

    @asynccontextmanager
    async def post(
        self,
        client: aiohttp.ClientSession,
        endpoint: str,
        *,
        data: bytes | aiohttp.payload.Payload,
        headers: Mapping[str, str],
    ) -> AsyncGenerator[aiohttp.ClientResponse]:
        open_until = self._open_until
        probing = open_until is not None
        if open_until is not None and (self._probing or monotonic() < open_until):
            raise CailaCircuitOpen
        generation = self._generation
        self._probing = probing

        async def connect() -> aiohttp.ClientResponse:
            return await client.post(endpoint, data=data, headers=headers, allow_redirects=False)

        try:
            async with asyncio.timeout(self._timeout):
                response: aiohttp.ClientResponse = await AsyncRetrying(
                    retry=retry_if_exception(_before_send),
                    stop=stop_after_attempt(1 if probing else 2),
                    wait=wait_random_exponential(multiplier=0.25, max=0.25),
                    reraise=True,
                )(connect)
                async with response:
                    yield response
        except aiohttp.ClientError, TimeoutError:
            self._record(generation, True)
            raise
        else:
            self._record(generation, response.status in CAILA_UNAVAILABLE)
        finally:
            if probing:
                self._probing = False
