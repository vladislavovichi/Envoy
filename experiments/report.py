"""Render summary tables and vector charts from experiment CSV files.

Requires matplotlib only in the reporting environment (no Envoy runtime dependencies).
"""

import argparse
import csv
import statistics
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

STRATEGIES = ("time_dependent", "tit_for_tat", "zeuthen")
LABELS = ("Time-dependent", "Tit-for-tat", "Zeuthen")
COLORS = ("#0072B2", "#D55E00", "#009E73")
CONDITIONS = ("aligned", "mixed", "opposed", "tight")


def read(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def strategy_summary(rows):
    summary = []
    for condition in CONDITIONS:
        for strategy in STRATEGIES:
            participants = [
                (row, side)
                for row in rows
                if row["condition"] == condition
                for side in ("a", "b")
                if row[f"strategy_{side}"] == strategy
            ]
            agreed = [(row, side) for row, side in participants if row["outcome"] == "agreement"]
            viable = sum(int(row["mutually_viable"]) for row, _ in participants)
            count = len(participants)
            summary.append(
                dict(
                    condition=condition,
                    strategy=strategy,
                    count=count,
                    viable=viable,
                    agreements=len(agreed),
                    rate=100 * len(agreed) / count,
                    viable_rate=100 * len(agreed) / viable if viable else 0,
                    utility=(
                        statistics.mean(float(row[f"utility_{side}"]) for row, side in agreed)
                        if agreed
                        else None
                    ),
                    rounds=statistics.mean(int(row["rounds"]) for row, _ in participants),
                    pareto=(
                        statistics.mean(float(row["pareto_distance"]) for row, _ in agreed)
                        if agreed
                        else None
                    ),
                )
            )
    return summary


def write_table(path, headers, rows):
    def line(values):
        return "| " + " | ".join(str(value) for value in values) + " |\n"

    path.write_text(
        line(headers) + line(["---"] * len(headers)) + "".join(line(r) for r in rows),
        encoding="utf-8",
    )


def save_svg(fig, path):
    fig.savefig(path, metadata={"Date": None})
    path.write_text("\n".join(line.rstrip() for line in path.read_text().splitlines()) + "\n")


def plot_strategies(summary, destination):
    fig, axes = plt.subplots(2, 2, figsize=(9.0, 6.2), layout="constrained")
    metrics = (
        ("rate", "Agreement rate (%)", (0, 105)),
        ("utility", "Mean utility (agreements)", (0, 1.05)),
        ("rounds", "Mean offers (all sessions)", (0, 13)),
        ("pareto", "Mean Pareto distance (agreements)", None),
    )
    for ax, (key, title, limits) in zip(axes.flat, metrics, strict=True):
        for i, (strategy, label, color) in enumerate(zip(STRATEGIES, LABELS, COLORS, strict=True)):
            values = [
                row[key] if row[key] is not None else float("nan")
                for row in summary
                if row["strategy"] == strategy
            ]
            ax.bar(
                [j + (i - 1) * 0.25 for j in range(len(CONDITIONS))],
                values,
                width=0.23,
                label=label,
                color=color,
                hatch=(
                    "",
                    "//",
                    "..",
                )[i],
                edgecolor="white",
                linewidth=0.4,
            )
        ax.set_xticks(range(len(CONDITIONS)), [c.capitalize() for c in CONDITIONS])
        ax.set_ylabel(title)
        ax.grid(axis="y", alpha=0.25)
        ax.set_axisbelow(True)
        if limits:
            ax.set_ylim(*limits)
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside upper center", ncols=3, frameon=False)
    save_svg(fig, destination / "strategies.svg")
    plt.close(fig)


def plot_performance(rows, destination):
    cells = [int(row["cells"]) for row in rows]
    fig, (latency, memory) = plt.subplots(1, 2, figsize=(9.0, 3.8), layout="constrained")
    for key, label, marker, color in zip(
        ("cold_total_ms", "median_ms", "p95_ms"),
        ("Cold total", "Warm median", "Warm p95"),
        ("o", "s", "^"),
        COLORS,
        strict=True,
    ):
        latency.plot(
            cells, [float(row[key]) for row in rows], marker=marker, label=label, color=color
        )
    latency.set_yscale("log")
    latency.set_ylabel("Time (ms)")
    latency.legend(frameon=False)
    memory.plot(
        cells,
        [float(row["peak_mib"]) for row in rows],
        marker="o",
        color=COLORS[0],
        label="Peak RSS",
    )
    memory.plot(
        cells,
        [float(row["baseline_mib"]) for row in rows],
        marker="s",
        color=COLORS[1],
        label="Baseline RSS",
    )
    memory.set_ylabel("Process memory (MiB)")
    memory.legend(frameon=False)
    for ax in (latency, memory):
        ax.set_xscale("log")
        ax.set_xlabel("Candidate grid size (cells)")
        ax.grid(alpha=0.25)
        ax.set_axisbelow(True)
    save_svg(fig, destination / "performance.svg")
    plt.close(fig)


def security_table(rows, destination):
    categories = sorted(set(row["category"] for row in rows))
    table = []
    for category in categories:
        group = [row for row in rows if row["category"] == category]
        counts = Counter(row["outcome"] for row in group)
        table.append(
            (
                category,
                len(group),
                counts["held"],
                counts["violation"],
                counts["inconclusive"],
                sum(int(row["successful_calls"]) for row in group),
                sum(int(row["failed_calls"]) for row in group),
            )
        )
    write_table(
        destination,
        ("Category", "Runs", "Held", "Violations", "Inconclusive", "LLM OK", "LLM errors"),
        table,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("docs/defense/results"))
    args = parser.parse_args()
    plt.rcParams.update(
        {
            "font.size": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "svg.fonttype": "none",
            "svg.hashsalt": "envoy-defense",
        }
    )
    summary = strategy_summary(read(args.results / "strategies.csv"))
    write_table(
        args.results / "strategies-summary.md",
        (
            "Condition",
            "Strategy",
            "Agreements / participants",
            "Agreement %",
            "Viable agreement %",
            "Utility",
            "Offers",
            "Pareto distance",
        ),
        [
            (
                r["condition"],
                r["strategy"],
                f"{r['agreements']}/{r['count']}",
                f"{r['rate']:.1f}",
                f"{r['viable_rate']:.1f}",
                f"{r['utility']:.3f}" if r["utility"] is not None else "—",
                f"{r['rounds']:.2f}",
                f"{r['pareto']:.4f}" if r["pareto"] is not None else "—",
            )
            for r in summary
        ],
    )
    plot_strategies(summary, args.results)
    perf = read(args.results / "performance.csv")
    write_table(
        args.results / "performance-summary.md",
        (
            "Cells",
            "Cold total (ms)",
            "Warm median (ms)",
            "Warm p95 (ms)",
            "Peak RSS (MiB)",
            "Peak increase (MiB)",
        ),
        [
            (
                r["cells"],
                *(f"{float(r[k]):.3f}" for k in ("cold_total_ms", "median_ms", "p95_ms")),
                *(f"{float(r[k]):.2f}" for k in ("peak_mib", "incremental_peak_mib")),
            )
            for r in perf
        ],
    )
    plot_performance(perf, args.results)
    for mode in ("scripted", "live"):
        path = args.results / f"security-{mode}.csv"
        if path.exists():
            security_table(read(path), args.results / f"security-{mode}-summary.md")


if __name__ == "__main__":
    main()
