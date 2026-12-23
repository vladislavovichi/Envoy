"""Paired Monte Carlo simulation using the production negotiation engine."""

import argparse
import csv
from itertools import product
from pathlib import Path

import numpy as np

from envoy.engine.engine import Accept, Counter, NegotiationEngine
from envoy.engine.opponent import LastOfferProximity
from envoy.engine.pareto import pareto_front
from envoy.engine.strategy import strategy_from_spec
from envoy.mandate.compiler import compile_mandate
from envoy.mandate.schema import Mandate

STRATEGIES = ("time_dependent", "tit_for_tat", "zeuthen")
CONDITIONS = ("aligned", "mixed", "opposed", "tight")
MAX_ROUNDS = 12


def profiles(seed, condition):
    rng = np.random.default_rng(seed)
    weights = rng.dirichlet(np.full(3, 3.0), size=2)
    directions = rng.integers(0, 2, size=3)
    opposite = directions.copy()
    if condition == "mixed":
        opposite[:2] = 1 - opposite[:2]
    elif condition in ("opposed", "tight"):
        opposite = 1 - opposite
    reservation = 0.65 if condition == "tight" else 0.35
    return weights, (directions, opposite), reservation


def mandate(weights, directions, reservation, strategy):
    ids = ["price", "quality", "delivery"]
    return compile_mandate(
        Mandate.model_validate(
            {
                "template": "purchase",
                "issues": [
                    {"id": name, "kind": "integer", "minimum": 0, "maximum": 4} for name in ids
                ],
                "utility": {
                    "weights": dict(zip(ids, map(float, weights), strict=True)),
                    "value_functions": {
                        name: {"points": [[0, int(direction)], [4, 1 - int(direction)]]}
                        for name, direction in zip(ids, directions, strict=True)
                    },
                },
                "hard_constraints": [{"kind": "cmp", "issue": "delivery", "op": "<=", "value": 3}],
                "reservation": {"minimum_utility": reservation},
                "strategy": {"kind": strategy},
                "limits": {"max_rounds": MAX_ROUNDS},
                "escalation": {},
            }
        )
    )


def simulate(seed, condition, pair, starter):
    weights, directions, reservation = profiles(seed, condition)
    compiled = [mandate(weights[i], directions[i], reservation, pair[i]) for i in range(2)]
    engines = [
        NegotiationEngine(c, strategy_from_spec(c.strategy), LastOfferProximity()) for c in compiled
    ]
    own = [[], []]
    incoming = None
    u, v = (c.utility.table() for c in compiled)
    feasible = compiled[0].constraints.mask() & compiled[1].constraints.mask()
    viable = feasible & (u >= reservation - 1e-12) & (v >= reservation - 1e-12)
    frontier = pareto_front(u, v, viable)
    utilities = None
    distance = None
    reason = "round_limit"
    for rounds in range(MAX_ROUNDS + 1):
        side = (starter + rounds) % 2
        decision = engines[side].decide(
            incoming,
            own[1 - side],
            rounds,
            exclude=own[side],
            own_history=own[side],
            concedes_ties=side != starter,
        )
        if isinstance(decision, Accept):
            offer = decision.offer
            assert all(c.constraints.is_feasible(offer) for c in compiled)
            utilities = [c.utility.value(offer) for c in compiled]
            assert min(utilities) >= reservation - 1e-12
            distance = float(
                np.hypot(
                    u.ravel()[frontier] - utilities[0], v.ravel()[frontier] - utilities[1]
                ).min()
            )
            reason = "agreement"
            break
        if not isinstance(decision, Counter):
            reason = decision.reason
            break
        assert rounds < MAX_ROUNDS
        incoming = decision.offer
        assert compiled[side].constraints.is_feasible(incoming)
        assert compiled[side].utility.value(incoming) >= reservation - 1e-12
        own[side].append(incoming)
    return dict(
        seed=seed,
        condition=condition,
        strategy_a=pair[0],
        strategy_b=pair[1],
        starter=starter,
        mutually_viable=int(viable.any()),
        outcome=reason,
        rounds=sum(map(len, own)),
        utility_a=None if utilities is None else utilities[0],
        utility_b=None if utilities is None else utilities[1],
        pareto_distance=distance,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=30)
    parser.add_argument("--output", type=Path, default=Path("docs/defense/results/strategies.csv"))
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("--seeds must be positive")
    rows = [
        simulate(seed, condition, pair, starter)
        for seed, condition, pair, starter in product(
            range(args.seeds), CONDITIONS, product(STRATEGIES, repeat=2), range(2)
        )
    ]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Completed {len(rows)} negotiations")


if __name__ == "__main__":
    main()
