"""Measure cold compile/decision latency, warm decision latency and process RSS."""

import argparse
import csv
import json
import resource
import statistics
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from envoy.engine.engine import Counter, NegotiationEngine
from envoy.engine.opponent import LastOfferProximity
from envoy.engine.strategy import TimeDependentStrategy
from envoy.mandate.compiler import compile_mandate
from tests.unit.test_engine_perf import SIZES, large_mandate


def measure(dimensions, repeats):
    sizes = SIZES[:dimensions]
    mandate = large_mandate(sizes)
    baseline = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = perf_counter()
    compiled = compile_mandate(mandate)
    engine = NegotiationEngine(compiled, TimeDependentStrategy(0.5), LastOfferProximity())
    incoming = compiled.grid.offer_at(tuple(size - 1 for size in sizes))
    compile_ms = (perf_counter() - started) * 1000
    latencies = []
    for _ in range(repeats + 1):
        started = perf_counter()
        decision = engine.decide(incoming, (incoming,), 5)
        latencies.append((perf_counter() - started) * 1000)
        assert isinstance(decision, Counter)
        assert compiled.constraints.is_feasible(decision.offer)
        assert compiled.utility.value(decision.offer) >= compiled.reservation
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    warm = latencies[1:]
    return dict(
        dimensions=dimensions,
        cells=compiled.grid.size,
        repeats=repeats,
        compile_ms=compile_ms,
        cold_decision_ms=latencies[0],
        cold_total_ms=compile_ms + latencies[0],
        median_ms=statistics.median(warm),
        p95_ms=statistics.quantiles(warm, n=100, method="inclusive")[94],
        baseline_mib=baseline / 1024,
        peak_mib=peak / 1024,
        incremental_peak_mib=(peak - baseline) / 1024,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument("--worker", type=int, choices=range(3, 9))
    parser.add_argument("--output", type=Path, default=Path("docs/defense/results/performance.csv"))
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error("--repeats must be at least two for p95")
    if args.worker:
        print(json.dumps(measure(args.worker, args.repeats)))
        return
    rows = [
        json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "experiments.performance",
                    "--worker",
                    str(n),
                    "--repeats",
                    str(args.repeats),
                ]
            )
        )
        for n in range(3, 9)
    ]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Completed {len(rows)} benchmark sizes")


if __name__ == "__main__":
    main()
