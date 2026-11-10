from datetime import UTC, datetime, timedelta

from envoy.llm.budget import InMemoryUsageLedger, UsageTrackingLanguageModel
from envoy.llm.ports import StructuredRequest
from envoy.llm.translator import IntentWire
from envoy.ports.clock import FixedClock
from tests.support.scripted_llm import ScriptedLanguageModel

REQUEST = StructuredRequest("s" * 30, "d" * 30, IntentWire, 100)


async def test_usage_tracks_each_request_by_day_without_blocking() -> None:
    clock = FixedClock(datetime(2026, 12, 1, 23, tzinfo=UTC))
    ledger = InMemoryUsageLedger()
    day = clock.now().date()
    await ledger.add(day, 200_000)
    inner = ScriptedLanguageModel([(lambda _: True, IntentWire(kind="accept"))])
    model = UsageTrackingLanguageModel(inner, ledger, clock)
    for _ in range(2):
        assert await model.complete(REQUEST) == IntentWire(kind="accept")
    clock.advance(timedelta(hours=2))
    await model.complete(REQUEST)
    assert await ledger.add(day, 0) == 200_242
    assert await ledger.add(clock.now().date(), 0) == 121


async def test_ledger_accumulates_per_day() -> None:
    ledger = InMemoryUsageLedger()
    day = datetime(2026, 12, 1).date()
    assert await ledger.add(day, 5) == 5
    assert await ledger.add(day, 7) == 12
    assert await ledger.add(day + timedelta(days=1), 1) == 1
