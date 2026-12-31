import time

import numpy as np
import pytest

from envoy.domain.offer import Offer
from envoy.engine.opponent import (
    BayesianOpponent,
    FrequencyOpponent,
    LastOfferProximity,
    opponent_from_spec,
)
from envoy.mandate.compiler import compile_mandate
from envoy.mandate.grid import CandidateGrid
from envoy.mandate.schema import Mandate, OpponentSpec


def integer_mandate(issues: int = 2, size: int = 21, **extra: object) -> Mandate:
    ids = [f"i{index}" for index in range(issues)]
    weights = {issue: 1 / issues for issue in ids}
    return Mandate.model_validate(
        {
            "template": "purchase",
            "issues": [
                {"id": issue, "kind": "integer", "minimum": 0, "maximum": size - 1} for issue in ids
            ],
            "utility": {
                "weights": weights,
                "value_functions": {issue: {"points": [[0, 0], [size - 1, 1]]} for issue in ids},
            },
            "reservation": {"minimum_utility": 0.0},
            "strategy": {"kind": "time_dependent", "params": {"beta": 0.5}},
            "limits": {"max_rounds": 10},
            "escalation": {"always": []},
            **extra,
        }
    )


def synthetic_history(
    grid: CandidateGrid, weights: tuple[float, float], reservation: float, rounds: int, seed: int
) -> list[Offer]:
    rng = np.random.default_rng(seed)
    first, second = np.meshgrid(np.arange(21) / 20, np.arange(21) / 20, indexing="ij")
    utility = weights[0] * (1 - first) + weights[1] * (1 - second)
    history = []
    for round in range(rounds):
        target = reservation + (1 - reservation) * (1 - (round / 10) ** 2)
        distance = np.abs(utility - target).ravel()
        nearest = np.flatnonzero(distance <= distance.min() + 0.01)
        history.append(grid.offer_at_flat(int(rng.choice(nearest))))
    return history


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize(("weights", "reservation"), [((0.75, 0.25), 0.4), ((0.25, 0.75), 0.6)])
def test_bayesian_model_recovers_weights_and_reservation(
    weights: tuple[float, float], reservation: float, seed: int
) -> None:
    grid = CandidateGrid(integer_mandate().issues)
    history = synthetic_history(grid, weights, reservation, 10, seed)
    model = BayesianOpponent(horizon=10)
    estimated = model.weights(grid, history)
    assert np.abs(estimated - np.array(weights)).sum() <= 0.15
    assert abs(model.reservation_estimate(grid, history) - reservation) <= 0.1 + 1e-9


def test_bayesian_posterior_without_history_is_the_prior() -> None:
    grid = CandidateGrid(integer_mandate().issues)
    model = BayesianOpponent(horizon=10)
    assert model.weights(grid, []) == pytest.approx([0.5, 0.5])
    assert model.reservation_estimate(grid, []) == pytest.approx(0.5)
    assert not model.utilities(grid, []).any()


def test_frequency_model_weighs_the_rarely_changed_issue_higher() -> None:
    grid = CandidateGrid(integer_mandate().issues)
    history = [Offer(values={"i0": 3, "i1": value}) for value in (1, 5, 9, 13)]
    weights = FrequencyOpponent().weights(grid, history)
    assert weights[0] > weights[1]
    assert weights.sum() == pytest.approx(1)


@pytest.mark.parametrize("model", [FrequencyOpponent(), BayesianOpponent(horizon=10)])
def test_point_value_matches_the_grid_table(model: FrequencyOpponent | BayesianOpponent) -> None:
    grid = CandidateGrid(integer_mandate().issues)
    history = [Offer(values={"i0": 2, "i1": 4}), Offer(values={"i0": 3, "i1": 9})]
    table = model.utilities(grid, history)
    probe = Offer(values={"i0": 7, "i1": 11})
    assert model.value(grid, probe, history) == pytest.approx(float(table[7, 11]))
    assert ((table >= 0) & (table <= 1)).all()


def test_offers_outside_the_grid_are_ignored() -> None:
    grid = CandidateGrid(integer_mandate().issues)
    foreign = Offer(values={"i0": 999, "other": 1})
    model = BayesianOpponent(horizon=10)
    assert model.weights(grid, [foreign]) == pytest.approx([0.5, 0.5])


def test_proximity_has_no_reservation_estimate() -> None:
    grid = CandidateGrid(integer_mandate().issues)
    assert LastOfferProximity().reservation_estimate(grid, []) is None


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (None, LastOfferProximity),
        ("proximity", LastOfferProximity),
        ("frequency", FrequencyOpponent),
        ("bayesian", BayesianOpponent),
    ],
)
def test_spec_selects_the_registered_model(kind: str | None, expected: type) -> None:
    spec = None if kind is None else OpponentSpec.model_validate({"kind": kind})
    assert isinstance(opponent_from_spec(spec, horizon=10), expected)


def test_mandate_without_opponent_section_keeps_its_canonical_form() -> None:
    plain = integer_mandate()
    assert "opponent" not in plain.model_dump()
    chosen = integer_mandate(opponent={"kind": "bayesian"})
    assert chosen.model_dump()["opponent"] == {"kind": "bayesian"}
    assert plain.canonical_bytes() != chosen.canonical_bytes()
    assert compile_mandate(chosen).opponent == OpponentSpec(kind="bayesian")


def test_bayesian_round_on_a_million_cells_fits_the_budget() -> None:
    mandate = integer_mandate(issues=6, size=10)
    grid = CandidateGrid(mandate.issues)
    rng = np.random.default_rng(7)
    history = [grid.offer_at_flat(int(rng.integers(grid.size))) for _ in range(20)]
    model = BayesianOpponent(horizon=20)
    started = time.perf_counter()
    model.utilities(grid, history)
    model.reservation_estimate(grid, history)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("model", [FrequencyOpponent(), BayesianOpponent(horizon=10)])
def test_a_model_without_history_values_nothing(
    model: FrequencyOpponent | BayesianOpponent,
) -> None:
    grid = CandidateGrid(integer_mandate().issues)
    probe = Offer(values={"i0": 1, "i1": 1})
    assert model.value(grid, probe, []) == 0
    assert not model.utilities(grid, []).any()
    assert model.value(grid, Offer(values={"i0": 999, "i1": 1}), [probe]) == 0


def test_frequency_estimates_nothing_without_known_offers() -> None:
    grid = CandidateGrid(integer_mandate().issues)
    assert FrequencyOpponent().reservation_estimate(grid, []) is None
    probe = Offer(values={"i0": 1, "i1": 1})
    assert FrequencyOpponent().reservation_estimate(grid, [probe]) == pytest.approx(1)


def test_choice_issues_are_scored_by_how_often_they_were_offered() -> None:
    mandate = compile_mandate(
        Mandate.model_validate(
            {
                "template": "purchase",
                "issues": [{"id": "color", "kind": "enum", "choices": ["red", "blue", "green"]}],
                "utility": {
                    "weights": {"color": 1},
                    "value_functions": {"color": {"points": [[0, 0], [2, 1]]}},
                },
                "reservation": {"minimum_utility": 0},
                "strategy": {"kind": "time_dependent"},
                "limits": {"max_rounds": 5},
                "escalation": {"always": []},
            }
        )
    )
    history = [Offer(values={"color": color}) for color in ("red", "red", "blue")]
    table = FrequencyOpponent().utilities(mandate.grid, history)
    assert table[0] > table[1] > table[2]


@pytest.mark.parametrize(
    "options",
    [
        {"horizon": 0},
        {"weight_step": 0},
        {"reservations": 1},
        {"noise": 0},
        {"beta": 0},
        {"max_hypotheses": 3},
    ],
)
def test_unusable_parameters_are_rejected(options: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="out of range"):
        BayesianOpponent(**options)


def test_many_issues_keep_the_hypothesis_set_bounded() -> None:
    grid = CandidateGrid(integer_mandate(issues=6, size=3).issues)
    weights = BayesianOpponent(horizon=5).weights(grid, [])
    assert len(weights) == 6
    assert weights.sum() == pytest.approx(1)


def test_simplex_preserves_lexicographic_samples() -> None:
    from itertools import combinations

    from envoy.engine.opponent import _simplex

    issues, parts = 4, 6
    slots = parts + issues - 1
    full = (
        np.array(
            [np.diff((-1, *bars, slots)) - 1 for bars in combinations(range(slots), issues - 1)]
        )
        / parts
    )

    for limit in range(1, len(full) + 2):
        expected = full
        if limit < len(full):
            ranks = np.unique(np.linspace(0, len(full) - 1, limit - 1).round().astype(int))
            expected = np.vstack((full[ranks], np.full(issues, 1 / issues)))
        np.testing.assert_array_equal(_simplex(issues, parts, limit), expected)

    bounded = _simplex(40, 40, 4)
    assert bounded.shape == (4, 40)
    np.testing.assert_array_equal(bounded[0], np.eye(40)[-1])
    np.testing.assert_array_equal(bounded[2], np.eye(40)[0])
    np.testing.assert_array_equal(bounded[3], np.full(40, 1 / 40))
