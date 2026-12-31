import numpy as np
import pytest

from envoy.domain.offer import Offer
from envoy.engine.engine import Accept, Counter, NegotiationEngine, Reject
from envoy.engine.opponent import LastOfferProximity
from envoy.engine.pareto import pareto_front
from envoy.engine.strategy import (
    StrategyContext,
    TimeDependentStrategy,
    strategies,
    strategy_from_spec,
)
from envoy.mandate.compiler import compile_mandate
from envoy.mandate.grid import CandidateGrid
from envoy.ports.registry import UnknownImplementation
from tests.support.mandates import PLACES, SLOTS, meeting_mandate


def engine(**overrides: object) -> NegotiationEngine:
    compiled = compile_mandate(meeting_mandate(**overrides))
    return NegotiationEngine(compiled, strategy_from_spec(compiled.strategy), LastOfferProximity())


def offer(slot: int, place: str) -> Offer:
    return Offer(values={"time": SLOTS[slot], "place": place})


def test_boulware_concedes_slower_than_conceder() -> None:
    ctx = StrategyContext(progress=0.5, u_min=0.2, u_max=1.0, history=())
    assert TimeDependentStrategy(0.3).target_utility(ctx) > TimeDependentStrategy(3).target_utility(
        ctx
    )


@pytest.mark.parametrize("beta", [0.2, 1.0, 4.0])
def test_target_at_progress_zero_is_u_max_and_at_one_is_u_min(beta: float) -> None:
    strategy = TimeDependentStrategy(beta)
    assert strategy.target_utility(StrategyContext(0.0, 0.3, 0.9, ())) == pytest.approx(0.9)
    assert strategy.target_utility(StrategyContext(1.0, 0.3, 0.9, ())) == pytest.approx(0.3)
    assert strategy.target_utility(StrategyContext(2.0, 0.3, 0.9, ())) == pytest.approx(0.3)


def test_non_positive_beta_rejected() -> None:
    with pytest.raises(ValueError, match="beta"):
        TimeDependentStrategy(0)


def test_strategy_registry_selects_by_spec_kind() -> None:
    assert isinstance(
        strategy_from_spec(compile_mandate(meeting_mandate()).strategy), TimeDependentStrategy
    )
    with pytest.raises(UnknownImplementation):
        strategies.create("unknown")


def test_first_move_counters_with_max_own_utility() -> None:
    decision = engine().decide(None, (), 0)
    assert decision == Counter(offer(0, "office"))


def test_accepts_incoming_when_not_worse_than_own_counter() -> None:
    incoming = offer(0, "office")
    assert engine().decide(incoming, (incoming,), 1) == Accept(incoming)


def test_counters_when_incoming_infeasible() -> None:
    incoming = offer(0, "station")
    decision = engine().decide(incoming, (incoming,), 1)
    assert isinstance(decision, Counter)
    assert decision.offer.values["place"] != "station"


def test_counters_when_incoming_out_of_domain() -> None:
    incoming = Offer(values={"time": SLOTS[0], "place": "moon"})
    assert isinstance(engine().decide(incoming, (incoming,), 1), Counter)


def test_rejects_when_no_feasible_offer() -> None:
    blocked = engine(
        hard_constraints=[{"kind": "cmp", "issue": "place", "op": "in", "value": ["nowhere"]}]
    )
    assert blocked.decide(None, (), 0) == Reject("no_feasible_offer")
    above = engine(
        reservation={"minimum_utility": 1.0},
        hard_constraints=[{"kind": "cmp", "issue": "place", "op": "in", "value": ["cafe"]}],
    )
    assert above.decide(None, (), 0) == Reject("no_feasible_offer")


def test_final_round_accepts_only_above_reservation() -> None:
    subject = engine()
    good = offer(1, "cafe")
    bad = offer(7, "park")
    assert subject.decide(good, (good,), 6) == Accept(good)
    assert subject.decide(bad, (bad,), 6) == Reject("round_limit")
    assert subject.decide(None, (), 6) == Reject("round_limit")


def test_mid_negotiation_counter_moves_toward_opponent() -> None:
    subject = engine()
    incoming = offer(6, "park")
    decision = subject.decide(incoming, (incoming,), 4)
    assert isinstance(decision, Counter)
    assert decision.offer != offer(0, "office")


def test_tie_break_is_deterministic() -> None:
    flat = meeting_mandate(
        utility={
            "weights": {"time": 0.5, "place": 0.5},
            "value_functions": {
                "time": {"points": [[0, 1], [1, 1]]},
                "place": {"points": [[0, 1], [3, 1]]},
            },
        }
    )
    compiled = compile_mandate(flat)
    subject = NegotiationEngine(compiled, TimeDependentStrategy(1), LastOfferProximity())
    results = [subject.decide(None, (), 0) for _ in range(5)]
    assert results == [Counter(offer(0, "office"))] * 5


def test_pareto_front_drops_dominated_points() -> None:
    own = np.array([0.9, 0.9, 0.5, 0.4, 0.5, 0.1])
    opp = np.array([0.1, 0.2, 0.5, 0.4, 0.5, 0.9])
    mask = np.array([True, True, True, True, True, True])
    assert pareto_front(own, opp, mask).tolist() == [1, 2, 4, 5]
    assert pareto_front(own, opp, np.zeros(6, dtype=bool)).tolist() == []
    partial = np.array([True, False, False, True, False, False])
    assert pareto_front(own, opp, partial).tolist() == [0, 3]


def test_pareto_front_equal_opp_lower_own_dominated() -> None:
    own = np.array([0.9, 0.5])
    opp = np.array([0.3, 0.3])
    assert pareto_front(own, opp, np.ones(2, dtype=bool)).tolist() == [0]


def test_last_offer_proximity_prefers_equal_issues() -> None:
    grid = CandidateGrid(meeting_mandate().issues)
    model = LastOfferProximity()
    assert not model.utilities(grid, ()).any()
    scores = model.utilities(grid, (offer(2, "park"),))
    assert scores[2, PLACES.index("park")] == 1.0
    assert scores[2, 0] == 0.5
    assert scores[0, PLACES.index("park")] == 0.5
    assert scores[0, 0] == 0.0
    partial = model.utilities(grid, (Offer(values={"place": "cafe", "time": "soon"}),))
    assert partial[0, PLACES.index("cafe")] == 0.5
    assert partial.max() == 0.5
    missing = model.utilities(grid, (Offer(values={"place": "cafe"}),))
    assert missing.max() == 0.5


def test_engine_never_repeats_excluded_offers_and_concedes_minimally() -> None:
    first = engine().decide(None, (), 0)
    assert isinstance(first, Counter)
    second = engine().decide(None, (), 0, exclude=(first.offer,))
    assert isinstance(second, Counter)
    assert second.offer != first.offer


def test_engine_accepts_or_rejects_when_every_offer_was_sent() -> None:
    from envoy.mandate.compiler import compile_mandate

    compiled = compile_mandate(meeting_mandate())
    every = [compiled.grid.offer_at_flat(index) for index in range(compiled.utility.table().size)]
    assert engine().decide(None, (), 0, exclude=every) == Reject("no_new_offer")
    incoming = Offer(values={"time": SLOTS[0], "place": "office"})
    assert engine().decide(incoming, (incoming,), 1, exclude=every) == Accept(incoming)
    unknown = Offer(values={"time": SLOTS[0], "place": "moon"})
    assert isinstance(engine().decide(None, (), 0, exclude=(unknown,)), Counter)


class FixedOpponent:
    def __init__(self, reservation: float | None) -> None:
        self._reservation = reservation

    def utilities(self, grid: CandidateGrid, observed: object) -> np.ndarray:
        return 1 - compile_mandate(meeting_mandate()).utility.table()

    def value(self, grid: CandidateGrid, offer: Offer, observed: object) -> float:
        return 0.0

    def reservation_estimate(self, grid: CandidateGrid, observed: object) -> float | None:
        return self._reservation


def test_last_round_prefers_the_nash_point_when_it_reaches_the_target() -> None:
    compiled = compile_mandate(meeting_mandate())
    strategy = TimeDependentStrategy(1)
    incoming = offer(2, "cafe")
    last = compiled.limits.max_rounds - 1
    plain = NegotiationEngine(compiled, strategy, FixedOpponent(None)).decide(
        None, (incoming,), last
    )
    fair = NegotiationEngine(compiled, strategy, FixedOpponent(0.0))
    chosen = fair.decide(None, (incoming,), last)
    assert isinstance(plain, Counter)
    assert isinstance(chosen, Counter)
    assert compiled.utility.value(chosen.offer) >= fair.target(last, (incoming,)) - 1e-12
    assert compiled.utility.value(chosen.offer) >= compiled.utility.value(plain.offer)


def test_a_fixed_value_narrows_both_offers_and_acceptance() -> None:
    subject = engine()
    fixed = {"time": SLOTS[3]}
    first = subject.decide(None, (), 0, fixed=fixed)
    assert isinstance(first, Counter)
    assert first.offer.values["time"] == SLOTS[3]
    other = offer(0, "office")
    answer = subject.decide(other, (other,), 1, fixed=fixed)
    assert isinstance(answer, Counter)
    assert answer.offer.values["time"] == SLOTS[3]


def test_an_impossible_fixed_value_rejects() -> None:
    fixed = {"time": SLOTS[3].replace(year=2031)}
    assert engine().decide(None, (), 0, fixed=fixed) == Reject("no_feasible_offer")


def test_values_outside_the_grid_count_as_worthless_to_the_strategy() -> None:
    subject = engine()
    foreign = Offer(values={"time": SLOTS[0], "place": "moon"})
    assert 0 <= subject.target(1, (foreign,), (foreign,)) <= 1


@pytest.mark.parametrize("observed", [(), (Offer(values={"other": 1}),)])
def test_proximity_ignores_missing_history(observed: tuple[Offer, ...]) -> None:
    compiled = compile_mandate(meeting_mandate())
    model = LastOfferProximity()
    assert not model.utilities(compiled.grid, observed).any()
    assert model.value(compiled.grid, offer(0, "office"), observed) == 0


def test_meeting_alternatives_use_observed_preferences_and_exclude_repeats() -> None:
    subject = engine()
    observed = offer(3, "cafe")
    choices = subject.meeting_alternatives(None, (), 3, {}, history=[observed])
    assert len(choices) == 3
    assert choices[0] == observed
    assert len({candidate.values["time"] for candidate in choices}) == 3
    alternatives = subject.meeting_alternatives(
        None, choices, 3, {"place": "cafe"}, history=[observed]
    )
    assert alternatives
    assert all(
        candidate not in choices and candidate.values["place"] != "cafe"
        for candidate in alternatives
    )
    assert all(candidate.values["place"] != "station" for candidate in alternatives)


def test_unavailable_venue_offers_distinct_times_as_fallbacks() -> None:
    subject = engine()
    requested = offer(1, "station")
    choices = subject.meeting_alternatives(requested, (), 5, {})
    assert len(choices) == 5
    assert choices[0].values["time"] == SLOTS[1]
    assert len({candidate.values["time"] for candidate in choices}) > 1
    assert all(candidate.values["place"] != "station" for candidate in choices)
    compiled = compile_mandate(meeting_mandate())
    assert all(compiled.constraints.is_feasible(candidate) for candidate in choices)
    assert all(compiled.utility.value(candidate) >= compiled.reservation for candidate in choices)


def test_meeting_alternatives_nonpositive_limit_returns_empty() -> None:
    subject = engine()

    assert subject.meeting_alternatives(None, (), 0, {}) == []
    assert subject.meeting_alternatives(None, (), -1, {}) == []


def test_meeting_alternatives_fill_limit_with_different_times_after_exact_time_exhausted() -> None:
    subject = engine()
    requested = offer(1, "cafe")
    choices = subject.meeting_alternatives(requested, (), 4, {})

    assert len(choices) == 4
    assert len({candidate.values["time"] for candidate in choices}) == 4


def test_fixed_time_sets_the_attainable_bargaining_ceiling() -> None:
    subject = engine()
    best = offer(3, "office")
    ceiling = compile_mandate(meeting_mandate()).utility.value(best)
    assert subject.target(0, (), fixed={"time": SLOTS[3]}) == pytest.approx(ceiling)
    assert subject.target(0, ()) > ceiling


def test_reservation_is_a_hard_floor_even_on_the_last_round() -> None:
    requested = offer(1, "cafe")
    minimum = compile_mandate(meeting_mandate()).utility.value(requested) + 5e-13
    subject = engine(reservation={"minimum_utility": minimum})
    assert subject.decide(requested, (), 6) == Reject("round_limit")
    assert requested not in subject.meeting_alternatives(requested, (), 5, {})


def test_last_counter_optimizes_fairness_among_remaining_offers() -> None:
    compiled = compile_mandate(meeting_mandate())
    subject = NegotiationEngine(compiled, TimeDependentStrategy(0.1), FixedOpponent(0.0))
    history = [offer(2, "cafe")]
    last = compiled.limits.max_rounds - 1
    first = subject.decide(None, history, last)
    assert isinstance(first, Counter)
    remaining = subject.decide(None, history, last, exclude=[first.offer])
    assert isinstance(remaining, Counter)
    utility = compiled.utility.value
    threshold = subject.target(last, history)
    candidates = [offer(i, place) for i in range(len(SLOTS)) for place in PLACES[:-1]]
    gains = [
        utility(item) * (1 - utility(item))
        for item in candidates
        if item != first.offer and utility(item) >= threshold
    ]
    value = utility(remaining.offer)
    assert value * (1 - value) == pytest.approx(max(gains))


def test_unavailable_place_keeps_exact_time_options_before_fallbacks() -> None:
    choices = engine().meeting_alternatives(offer(1, "station"), (), 4, {})
    assert len(choices) == 4
    assert {item.values["place"] for item in choices[:3]} == {"office", "cafe", "park"}
    assert all(item.values["time"] == SLOTS[1] for item in choices[:3])
    assert choices[3].values["time"] != SLOTS[1]


def test_empty_time_parameters_use_the_mandate_default() -> None:
    explicit = engine(strategy={"kind": "time_dependent", "params": {}})
    assert explicit.target(3, ()) == engine().target(3, ())


def test_zeuthen_skips_incomplete_offer_pairs() -> None:
    from envoy.engine.strategy import ZeuthenStrategy

    context = StrategyContext(
        0.5,
        0.2,
        1.0,
        [offer(1, "office")],
        own_utilities=[0.8],
        received_utilities=[0.7],
        opponent_estimate=lambda *_: pytest.fail("incomplete pair"),
    )
    assert ZeuthenStrategy().target_utility(context) == 1.0
