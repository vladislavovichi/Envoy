from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from envoy.domain.offer import IssueValue, Offer
from envoy.engine.nash import nash_point
from envoy.engine.opponent import OpponentModel
from envoy.engine.pareto import pareto_front
from envoy.engine.strategy import NegotiationStrategy, StrategyContext
from envoy.mandate.compiler import CompiledMandate

TOLERANCE = 1e-12


@dataclass(frozen=True)
class Accept:
    offer: Offer


@dataclass(frozen=True)
class Counter:
    offer: Offer


@dataclass(frozen=True)
class Reject:
    reason: str


type Decision = Accept | Counter | Reject


class NegotiationEngine:
    def __init__(
        self, compiled: CompiledMandate, strategy: NegotiationStrategy, opponent: OpponentModel
    ) -> None:
        self._compiled = compiled
        self._strategy = strategy
        self._opponent = opponent

    def _pinned(self, fixed: Mapping[str, IssueValue]) -> NDArray[np.bool_]:
        grid = self._compiled.grid
        mask = np.ones(grid.shape, dtype=np.bool_)
        for issue_id, value in fixed.items():
            axis = grid.axis(issue_id)
            keep = np.zeros(grid.shape[axis], dtype=np.bool_)
            position = grid.position(axis, value)
            if position is not None:
                keep[position] = True
            mask &= keep.reshape(
                tuple(-1 if other == axis else 1 for other in range(len(grid.shape)))
            )
        return mask

    def _acceptable(
        self, offer: Offer | None, fixed: Mapping[str, IssueValue] | None = None
    ) -> float | None:
        if offer is None or not self._compiled.constraints.is_feasible(offer):
            return None
        if any(offer.values.get(key) != value for key, value in (fixed or {}).items()):
            return None
        utility = self._compiled.utility.value(offer)
        return utility if utility >= self._compiled.reservation - TOLERANCE else None

    def _own_value(self, offer: Offer) -> float:
        index = self._compiled.grid.index_of(offer)
        return 0.0 if index is None else float(self._compiled.utility.table()[index])

    def _estimate(self, offer: Offer, observed: Sequence[Offer]) -> float:
        return self._opponent.value(self._compiled.grid, offer, observed)

    def _fair_point(
        self, acceptable: NDArray[np.bool_], opp: NDArray[np.float64], history: Sequence[Offer]
    ) -> int | None:
        if not history:
            return None
        estimate = self._opponent.reservation_estimate(self._compiled.grid, history)
        if estimate is None:
            return None
        own = self._compiled.utility.table()
        return nash_point(own, opp, acceptable, self._compiled.reservation, estimate)

    def target(
        self,
        round: int,
        history: Sequence[Offer],
        own_history: Sequence[Offer] = (),
        concedes_ties: bool = True,
    ) -> float:
        compiled = self._compiled
        mask = compiled.constraints.mask()
        own = compiled.utility.table()
        u_max = float(own[mask].max()) if mask.any() else compiled.reservation
        progress = min(round / compiled.limits.max_rounds, 1.0)
        return self._strategy.target_utility(
            StrategyContext(
                progress,
                compiled.reservation,
                max(u_max, compiled.reservation),
                history,
                own_offers=own_history,
                own_utilities=tuple(self._own_value(offer) for offer in own_history),
                received_utilities=tuple(self._own_value(offer) for offer in history),
                opponent_estimate=self._estimate,
                concedes_ties=concedes_ties,
            )
        )

    def decide(
        self,
        incoming: Offer | None,
        history: Sequence[Offer],
        round: int,
        exclude: Sequence[Offer] = (),
        own_history: Sequence[Offer] = (),
        concedes_ties: bool = True,
        fixed: Mapping[str, IssueValue] | None = None,
    ) -> Decision:
        compiled = self._compiled
        own = compiled.utility.table()
        acceptable = compiled.constraints.mask() & (own >= compiled.reservation - TOLERANCE)
        if fixed:
            acceptable = acceptable & self._pinned(fixed)
        if not acceptable.any():
            return Reject("no_feasible_offer")
        incoming_utility = self._acceptable(incoming, fixed)
        if round >= compiled.limits.max_rounds:
            if incoming is not None and incoming_utility is not None:
                return Accept(incoming)
            return Reject("round_limit")
        target = self.target(round, history, own_history, concedes_ties)
        fresh = acceptable.copy()
        for offer in exclude:
            index = compiled.grid.index_of(offer)
            if index is not None:
                fresh[index] = False
        if not fresh.any():
            if incoming is not None and incoming_utility is not None:
                return Accept(incoming)
            return Reject("no_new_offer")
        candidates = fresh & (own >= target - TOLERANCE)
        if not candidates.any():
            candidates = fresh & (own >= float(own[fresh].max()) - TOLERANCE)
        opp = self._opponent.utilities(compiled.grid, history)
        front = pareto_front(own, opp, candidates)
        own_flat = own.ravel()[front]
        opp_flat = opp.ravel()[front]
        best = int(front[np.lexsort((front, -own_flat, -opp_flat))[0]])
        if round == compiled.limits.max_rounds - 1:
            fair = self._fair_point(acceptable, opp, history)
            if fair is not None and candidates.ravel()[fair]:
                best = fair
        counter = compiled.grid.offer_at_flat(best)
        if incoming is not None and incoming_utility is not None:
            if incoming_utility >= float(own.ravel()[best]) - TOLERANCE:
                return Accept(incoming)
        return Counter(counter)
