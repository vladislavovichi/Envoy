"""Reproducible structured-completion workload with a fixed simulated provider delay."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from time import perf_counter

from envoy.domain.intent import AcceptIntent, Propose, Unclear
from envoy.domain.offer import Offer
from envoy.llm.budget import InMemoryUsageLedger, UsageTrackingLanguageModel
from envoy.llm.translator import (
    CounterofferChoice,
    IntentWire,
    IssueDescriptor,
    LlmTranslator,
    NegotiationContext,
)
from envoy.observability.metrics import DURATION, LLM_ESTIMATED_TOKENS, OPERATIONS
from envoy.ports.clock import FixedClock
from tests.support.scripted_llm import ScriptedLanguageModel

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
OFFER = Offer(values={"time": NOW + timedelta(days=1), "place": "cafe"})


class DelayedModel(ScriptedLanguageModel):
    async def complete(self, request):
        await asyncio.sleep(0.01)
        return await super().complete(request)


async def main():
    model = DelayedModel(
        [
            (lambda data: json.loads(data).get("message") == "Согласен", IntentWire(kind="accept")),
            (
                lambda data: json.loads(data).get("message") == "завтра в 10:00",
                IntentWire(
                    kind="propose", values=[{"issue": "time", "value": "2026-12-02T10:00:00+00:00"}]
                ),
            ),
            (
                lambda data: json.loads(data).get("message") == "Может, как-нибудь после обеда?",
                IntentWire(kind="unclear", missing=["time"]),
            ),
            (lambda data: "options" in json.loads(data), CounterofferChoice(option_id=1)),
        ]
    )
    translator = LlmTranslator(
        UsageTrackingLanguageModel(model, InMemoryUsageLedger(), FixedClock(NOW))
    )
    issues = [IssueDescriptor("time", "datetime"), IssueDescriptor("place", "place")]
    start = perf_counter()
    for _ in range(20):
        accepted = await translator.parse_intent(
            "Согласен", issues, NOW, "UTC", context=NegotiationContext([], None, OFFER)
        )
        proposed = await translator.parse_intent(
            "завтра в 10:00", issues, NOW, "UTC", previous={"place": "cafe"}
        )
        assert isinstance(accepted, AcceptIntent)
        assert isinstance(proposed, Propose)
        assert proposed.offer.values == {"time": NOW + timedelta(days=1, hours=1), "place": "cafe"}
        unclear = await translator.parse_intent(
            "Может, как-нибудь после обеда?", issues, NOW, "UTC"
        )
        assert isinstance(unclear, Unclear)
        assert unclear.missing == ("time",)
        choice = await translator.choose_counteroffer(
            [OFFER, proposed.offer],
            [1, 2],
            NegotiationContext([], None, OFFER),
            "Если возможно попозже",
            "UTC",
        )
        assert choice == proposed.offer
    labels = ("llm", "structured_completion", "ok")
    print(
        json.dumps(
            {
                "requests": OPERATIONS.labels(*labels)._value.get(),
                "estimated_tokens": LLM_ESTIMATED_TOKENS._value.get(),
                "completion_seconds": DURATION.labels(*labels)._sum.get(),
                "elapsed_seconds": perf_counter() - start,
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
