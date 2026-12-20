from datetime import timedelta

import pytest

from envoy.execution.reputation import (
    DecayingCounters,
    ReputationEvent,
    ReputationKind,
    describe,
)
from tests.support.sessions import T0

HALF_LIFE = timedelta(days=90)


def event(kind: ReputationKind, days_ago: float = 0) -> ReputationEvent:
    return ReputationEvent(kind, T0 - timedelta(days=days_ago))


def test_a_new_counterpart_is_neutral() -> None:
    score = DecayingCounters(HALF_LIFE).score((), T0)
    assert score.value == pytest.approx(0.5)
    assert score.known is False


def test_fulfilled_deals_raise_and_breaches_lower_the_score() -> None:
    policy = DecayingCounters(HALF_LIFE)
    good = policy.score((event("fulfilled"), event("fulfilled")), T0)
    bad = policy.score((event("breached"),), T0)
    assert good.value > 0.5 > bad.value
    assert good.fulfilled == pytest.approx(2)


def test_old_events_weigh_half_after_one_half_life() -> None:
    score = DecayingCounters(HALF_LIFE).score((event("breached", 90),), T0)
    assert score.breached == pytest.approx(0.5)


def test_a_dispute_counts_against_less_than_a_breach() -> None:
    policy = DecayingCounters(HALF_LIFE)
    disputed = policy.score((event("disputed"),), T0).value
    breached = policy.score((event("breached"),), T0).value
    assert breached < disputed < 0.5


def test_events_from_the_future_count_as_current() -> None:
    score = DecayingCounters(HALF_LIFE).score((event("fulfilled", -5),), T0)
    assert score.fulfilled == pytest.approx(1)


def test_half_life_must_be_positive() -> None:
    with pytest.raises(ValueError, match="half_life"):
        DecayingCounters(timedelta(0))


def test_the_description_names_counts_without_private_details() -> None:
    policy = DecayingCounters(HALF_LIFE)
    assert describe(policy.score((), T0)) == "новый собеседник · сделок пока нет"
    text = describe(policy.score((event("fulfilled"), event("breached", 90)), T0))
    assert text.startswith("выполнено 1 · сорвано 1 · оспорено 0")
    assert "оценка" in text
