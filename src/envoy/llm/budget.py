from datetime import date

from pydantic import BaseModel

from envoy.llm.ports import LanguageModel, StructuredRequest, UsageLedger
from envoy.observability.metrics import LLM_ESTIMATED_TOKENS, observe
from envoy.ports.clock import Clock


def estimate_tokens[T: BaseModel](request: StructuredRequest[T]) -> int:
    return request.max_tokens + (len(request.system) + len(request.data)) // 3 + 1


class InMemoryUsageLedger:
    def __init__(self) -> None:
        self._usage: dict[date, int] = {}

    async def add(self, day: date, tokens: int) -> int:
        self._usage[day] = self._usage.get(day, 0) + tokens
        return self._usage[day]


class UsageTrackingLanguageModel:
    def __init__(self, inner: LanguageModel, ledger: UsageLedger, clock: Clock) -> None:
        self._inner = inner
        self._ledger = ledger
        self._clock = clock

    async def complete[T: BaseModel](self, request: StructuredRequest[T]) -> T:
        with observe("llm", "structured_completion"):
            day = self._clock.now().date()
            cost = estimate_tokens(request)
            await self._ledger.add(day, cost)
            LLM_ESTIMATED_TOKENS.inc(cost)
            return await self._inner.complete(request)
