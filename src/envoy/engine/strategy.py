from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from envoy.domain.offer import Offer
from envoy.mandate.schema import StrategySpec
from envoy.ports.registry import Registry

TOLERANCE = 1e-12


@dataclass(frozen=True)
class StrategyContext:
    progress: float
    u_min: float
    u_max: float
    history: Sequence[Offer]
    own_offers: Sequence[Offer] = ()
    own_utilities: Sequence[float] = ()
    received_utilities: Sequence[float] = ()
    opponent_estimate: Callable[[Offer, Sequence[Offer]], float] | None = None
    concedes_ties: bool = True


class NegotiationStrategy(Protocol):
    def target_utility(self, ctx: StrategyContext) -> float: ...


class TimeDependentStrategy:
    def __init__(self, beta: float = 0.5) -> None:
        if not beta > 0:
            raise ValueError("beta must be positive")
        self._beta = beta

    def target_utility(self, ctx: StrategyContext) -> float:
        progress = min(max(ctx.progress, 0.0), 1.0)
        return ctx.u_min + (ctx.u_max - ctx.u_min) * (1 - float(progress ** (1 / self._beta)))


class TitForTatStrategy:
    def __init__(self, delta: float = 1.0, floor_margin: float = 0.0) -> None:
        if not delta >= 0 or not floor_margin >= 0:
            raise ValueError("delta and floor_margin must be nonnegative")
        self._delta = delta
        self._floor_margin = floor_margin

    def target_utility(self, ctx: StrategyContext) -> float:
        received = ctx.received_utilities
        concession = max(received) - received[0] if received else 0.0
        floor = min(ctx.u_min + self._floor_margin, ctx.u_max)
        return max(floor, ctx.u_max - self._delta * concession)


def _risk(own: float, other: float) -> float:
    return max(0.0, (own - other) / own) if own > 0 else 0.0


class ZeuthenStrategy:
    def __init__(self, step: float = 0.05) -> None:
        if not step > 0:
            raise ValueError("step must be positive")
        self._step = step

    def target_utility(self, ctx: StrategyContext) -> float:
        pairs = min(len(ctx.own_utilities), len(ctx.received_utilities))
        if ctx.opponent_estimate is not None:
            pairs = min(pairs, len(ctx.own_offers), len(ctx.history))
        concessions = sum(self._concedes(ctx, index) for index in range(pairs))
        return max(ctx.u_min, ctx.u_max - self._step * concessions)

    def _concedes(self, ctx: StrategyContext, index: int) -> bool:
        if ctx.opponent_estimate is None:
            return True
        own_risk = _risk(ctx.own_utilities[index], ctx.received_utilities[index])
        observed = ctx.history[: index + 1]
        theirs = ctx.opponent_estimate(ctx.history[index], observed)
        ours = ctx.opponent_estimate(ctx.own_offers[index], observed)
        their_risk = _risk(theirs, ours)
        if abs(own_risk - their_risk) <= TOLERANCE:
            return ctx.concedes_ties
        return own_risk < their_risk


strategies = Registry[NegotiationStrategy]()
strategies.register("time_dependent", TimeDependentStrategy)
strategies.register("tit_for_tat", TitForTatStrategy)
strategies.register("zeuthen", ZeuthenStrategy)


def strategy_from_spec(
    spec: StrategySpec, registry: Registry[NegotiationStrategy] = strategies
) -> NegotiationStrategy:
    return registry.create(spec.kind, **dict(spec.params))
