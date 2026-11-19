import pytest
from pydantic import ValidationError

from envoy.domain.offer import Offer
from envoy.engine.strategy import (
    StrategyContext,
    TitForTatStrategy,
    ZeuthenStrategy,
    strategy_from_spec,
)
from envoy.mandate.schema import StrategySpec


def context(
    own: tuple[float, ...] = (),
    received: tuple[float, ...] = (),
    estimates: dict[int, float] | None = None,
    own_offers: tuple[Offer, ...] = (),
    history: tuple[Offer, ...] = (),
    concedes_ties: bool = True,
) -> StrategyContext:
    estimate = None
    if estimates is not None:
        estimate = lambda offer, observed: estimates[offer.values["n"]]  # noqa: E731
    return StrategyContext(
        progress=0.5,
        u_min=0.2,
        u_max=1.0,
        history=history,
        own_offers=own_offers,
        own_utilities=own,
        received_utilities=received,
        opponent_estimate=estimate,
        concedes_ties=concedes_ties,
    )


def offer(n: int) -> Offer:
    return Offer(values={"n": n})


def test_tit_for_tat_starts_at_maximum_and_holds_without_opponent_concession() -> None:
    strategy = TitForTatStrategy()
    assert strategy.target_utility(context()) == pytest.approx(1.0)
    assert strategy.target_utility(context(received=(0.3,))) == pytest.approx(1.0)
    assert strategy.target_utility(context(received=(0.3, 0.3, 0.2))) == pytest.approx(1.0)


def test_tit_for_tat_concedes_in_proportion_and_ignores_oscillation() -> None:
    assert TitForTatStrategy(delta=1.0).target_utility(
        context(received=(0.3, 0.5))
    ) == pytest.approx(0.8)
    assert TitForTatStrategy(delta=0.5).target_utility(
        context(received=(0.3, 0.5))
    ) == pytest.approx(0.9)
    assert TitForTatStrategy().target_utility(
        context(received=(0.3, 0.5, 0.3, 0.5))
    ) == pytest.approx(0.8)


def test_tit_for_tat_never_goes_below_its_floor() -> None:
    strategy = TitForTatStrategy(delta=10.0, floor_margin=0.1)
    assert strategy.target_utility(context(received=(0.0, 0.9))) == pytest.approx(0.3)


def test_zeuthen_opens_at_maximum() -> None:
    assert ZeuthenStrategy().target_utility(context()) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("their_estimate_of_ours", "expected"),
    [(0.2, 0.9), (0.8, 1.0)],
)
def test_zeuthen_concedes_only_when_its_risk_is_not_larger(
    their_estimate_of_ours: float, expected: float
) -> None:
    ctx = context(
        own=(0.9,),
        received=(0.45,),
        estimates={1: their_estimate_of_ours, 2: 1.0},
        own_offers=(offer(1),),
        history=(offer(2),),
    )
    assert ZeuthenStrategy(step=0.1).target_utility(ctx) == pytest.approx(expected)


@pytest.mark.parametrize(("concedes", "expected"), [(True, 0.9), (False, 1.0)])
def test_zeuthen_breaks_equal_risk_deterministically(concedes: bool, expected: float) -> None:
    ctx = context(
        own=(0.8,),
        received=(0.4,),
        estimates={1: 0.5, 2: 1.0},
        own_offers=(offer(1),),
        history=(offer(2),),
        concedes_ties=concedes,
    )
    assert ZeuthenStrategy(step=0.1).target_utility(ctx) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("kind", "params", "expected"),
    [
        ("tit_for_tat", {}, TitForTatStrategy),
        ("tit_for_tat", {"delta": 0.5, "floor_margin": 0.1}, TitForTatStrategy),
        ("zeuthen", {}, ZeuthenStrategy),
    ],
)
def test_spec_selects_registered_strategy(
    kind: str, params: dict[str, float], expected: type
) -> None:
    spec = StrategySpec.model_validate({"kind": kind, "params": params})
    assert isinstance(strategy_from_spec(spec), expected)


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("tit_for_tat", {"beta": 1.0}),
        ("zeuthen", {"step": 0.0}),
        ("zeuthen", {"delta": 1.0}),
        ("time_dependent", {"step": 0.1}),
        ("tit_for_tat", {"delta": -1.0}),
        ("tit_for_tat", {"floor_margin": -0.1}),
    ],
)
def test_spec_rejects_foreign_or_unsafe_parameters(kind: str, params: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        StrategySpec.model_validate({"kind": kind, "params": params})


def test_phase_two_spec_serializes_unchanged() -> None:
    assert StrategySpec().model_dump() == {"kind": "time_dependent", "params": {"beta": 0.5}}
