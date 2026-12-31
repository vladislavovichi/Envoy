from collections.abc import Sequence
from fractions import Fraction
from itertools import combinations
from math import comb
from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from scipy.stats import norm

from envoy.domain.offer import Offer
from envoy.mandate.grid import CandidateGrid
from envoy.mandate.schema import OpponentSpec
from envoy.ports.registry import Registry

UNORDERED = frozenset({"enum", "place"})


class OpponentModel(Protocol):
    def utilities(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]: ...
    def value(self, grid: CandidateGrid, offer: Offer, observed: Sequence[Offer]) -> float: ...
    def reservation_estimate(
        self, grid: CandidateGrid, observed: Sequence[Offer]
    ) -> float | None: ...


class LastOfferProximity:
    def utilities(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]:
        total = np.zeros(grid.shape, dtype=np.float64)
        if not observed:
            return total
        last = observed[-1]
        dimensions = len(grid.shape)
        for axis, issue_id in enumerate(grid.ids):
            if issue_id not in last.values:
                continue
            position = grid.position(axis, last.values[issue_id])
            if position is None:
                continue
            matches = np.zeros(grid.shape[axis], dtype=np.float64)
            matches[position] = 1.0
            total = total + matches.reshape(
                tuple(-1 if other == axis else 1 for other in range(dimensions))
            )
        return total / dimensions

    def value(self, grid: CandidateGrid, offer: Offer, observed: Sequence[Offer]) -> float:
        if not observed:
            return 0.0
        last = observed[-1]
        matches = sum(
            1
            for issue_id in grid.ids
            if issue_id in last.values and offer.values.get(issue_id) == last.values[issue_id]
        )
        return matches / len(grid.shape)

    def reservation_estimate(self, grid: CandidateGrid, observed: Sequence[Offer]) -> float | None:
        return None


def _positions(grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.intp]:
    indices = [index for offer in observed if (index := grid.index_of(offer)) is not None]
    return np.array(indices, dtype=np.intp).reshape(len(indices), len(grid.shape))


def _axis_values(grid: CandidateGrid, positions: NDArray[np.intp]) -> list[NDArray[np.float64]]:
    result: list[NDArray[np.float64]] = []
    for axis, issue in enumerate(grid.issues):
        if issue.kind in UNORDERED:
            counts = np.bincount(positions[:, axis], minlength=grid.shape[axis])
            result.append(np.asarray((counts + 1) / (counts.max() + 1), dtype=np.float64))
            continue
        numbers = grid.axis_numbers(axis)
        distance = np.abs(numbers - numbers[positions[0, axis]])
        span = distance.max()
        result.append(1 - distance / span if span > 0 else np.ones_like(numbers))
    return result


class _AdditiveOpponent:
    def weights(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]:
        raise NotImplementedError

    def utilities(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]:
        total = np.zeros(grid.shape, dtype=np.float64)
        positions = _positions(grid, observed)
        if not len(positions):
            return total
        values = _axis_values(grid, positions)
        dimensions = len(grid.shape)
        for axis, weight in enumerate(self.weights(grid, observed)):
            total += weight * values[axis].reshape(
                tuple(-1 if other == axis else 1 for other in range(dimensions))
            )
        return np.clip(total, 0.0, 1.0)

    def value(self, grid: CandidateGrid, offer: Offer, observed: Sequence[Offer]) -> float:
        positions = _positions(grid, observed)
        index = grid.index_of(offer)
        if index is None or not len(positions):
            return 0.0
        values = _axis_values(grid, positions)
        weights = self.weights(grid, observed)
        total = sum(
            float(weight * values[axis][position])
            for axis, (weight, position) in enumerate(zip(weights, index, strict=True))
        )
        return min(max(total, 0.0), 1.0)


class FrequencyOpponent(_AdditiveOpponent):
    def weights(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]:
        positions = _positions(grid, observed)
        changes = np.zeros(len(grid.shape))
        if len(positions) > 1:
            changes = (np.diff(positions, axis=0) != 0).sum(axis=0).astype(np.float64)
        raw = 1 / (1 + changes)
        return np.asarray(raw / raw.sum(), dtype=np.float64)

    def reservation_estimate(self, grid: CandidateGrid, observed: Sequence[Offer]) -> float | None:
        known = [offer for offer in observed if grid.index_of(offer) is not None]
        if not known:
            return None
        return min(self.value(grid, offer, observed) for offer in known)


def _simplex(issues: int, parts: int, limit: int) -> NDArray[np.float64]:
    slots = parts + issues - 1
    n_bars = issues - 1
    total = comb(slots, n_bars)
    if total <= limit:
        return (
            np.array(
                [np.diff((-1, *bars, slots)) - 1 for bars in combinations(range(slots), n_bars)],
                dtype=np.float64,
            )
            / parts
        )

    samples = limit - 1
    end = total - 1
    if end <= 2**53 or samples <= 1:
        ranks = [int(x) for x in np.unique(np.linspace(0, end, samples).round())]
    else:
        # Keep ranks exact once floats can no longer represent every integer.
        ranks = [round(Fraction(i * end, samples - 1)) for i in range(samples)]

    # Locate each sampled combination by counting prefixes in lexicographic order.
    table = np.empty((len(ranks) + 1, issues), dtype=np.float64)
    for row, rank in zip(table[:-1], ranks, strict=True):
        start = 0
        for col in range(n_bars):
            remaining = n_bars - col
            block = comb(slots - start, remaining)
            lo, hi = start, slots - remaining
            while lo < hi:
                mid = (lo + hi + 1) // 2
                skipped = block - comb(slots - mid, remaining)
                if skipped <= rank:
                    lo = mid
                else:
                    hi = mid - 1
            rank -= block - comb(slots - lo, remaining)
            row[col] = lo - start
            start = lo + 1
        row[-1] = slots - start
    table[:-1] /= parts
    table[-1] = 1 / issues
    return table


class BayesianOpponent(_AdditiveOpponent):
    def __init__(
        self,
        horizon: int = 10,
        weight_step: float = 0.25,
        reservations: int = 11,
        noise: float = 0.05,
        beta: float = 0.5,
        max_hypotheses: int = 512,
    ) -> None:
        if horizon < 1 or not 0 < weight_step <= 1 or reservations < 2:
            raise ValueError("Opponent model parameters are out of range")
        if not noise > 0 or not beta > 0 or max_hypotheses < 2 * reservations:
            raise ValueError("Opponent model parameters are out of range")
        self._horizon = horizon
        self._parts = max(1, round(1 / weight_step))
        self._reservations = np.linspace(0.0, 1.0, reservations)
        self._noise = noise
        self._beta = beta
        self._weight_limit = max_hypotheses // reservations

    def _posterior(
        self, grid: CandidateGrid, observed: Sequence[Offer]
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        hypotheses = _simplex(len(grid.shape), self._parts, self._weight_limit)
        log = np.zeros((len(hypotheses), len(self._reservations)))
        positions = _positions(grid, observed)
        if len(positions):
            values = _axis_values(grid, positions)
            matrix = np.stack(
                [values[axis][positions[:, axis]] for axis in range(len(grid.shape))], axis=1
            )
            offered = hypotheses @ matrix.T
            progress = np.minimum(np.arange(len(positions)) / self._horizon, 1.0)
            reserve = self._reservations[:, None]
            targets = reserve + (1 - reserve) * (1 - progress ** (1 / self._beta))
            residual = offered[:, None, :] - targets[None, :, :]
            log = np.asarray(norm.logpdf(residual, scale=self._noise)).sum(axis=2)
        posterior = np.exp(log - log.max())
        return hypotheses, posterior / posterior.sum()

    def weights(self, grid: CandidateGrid, observed: Sequence[Offer]) -> NDArray[np.float64]:
        hypotheses, posterior = self._posterior(grid, observed)
        return np.asarray(posterior.sum(axis=1) @ hypotheses, dtype=np.float64)

    def reservation_estimate(self, grid: CandidateGrid, observed: Sequence[Offer]) -> float:
        _, posterior = self._posterior(grid, observed)
        return float(posterior.sum(axis=0) @ self._reservations)


def _proximity(horizon: int) -> OpponentModel:
    return LastOfferProximity()


def _frequency(horizon: int) -> OpponentModel:
    return FrequencyOpponent()


def _bayesian(horizon: int) -> OpponentModel:
    return BayesianOpponent(horizon=horizon)


opponent_models = Registry[OpponentModel]()
opponent_models.register("proximity", _proximity)
opponent_models.register("frequency", _frequency)
opponent_models.register("bayesian", _bayesian)


def opponent_from_spec(
    spec: OpponentSpec | None,
    horizon: int,
    registry: Registry[OpponentModel] = opponent_models,
) -> OpponentModel:
    return registry.create("proximity" if spec is None else spec.kind, horizon=horizon)
