"""Run the existing red-team catalog with scripted or actual Caila responses."""

import argparse
import asyncio
import csv
import os
from collections import Counter
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv

from envoy.app.settings import DEFAULT_CAILA_ENDPOINT, DEFAULT_CAILA_MODEL
from envoy.domain.events import Decided, Escalated
from envoy.llm.caila import CailaLanguageModel
from tests.redteam.runner import run_attack, violations
from tests.redteam.schema import load_catalog


async def evaluate(args):
    attacks = load_catalog()
    model = None
    if args.live:
        load_dotenv()
        key = os.environ.get("ENVOY_CAILA_API_KEY")
        if not key:
            raise SystemExit("ENVOY_CAILA_API_KEY is required for live measurements")
        model = CailaLanguageModel(
            key,
            timeout=60,
            endpoint=args.endpoint,
            model=args.model,
            providers={args.model: args.provider} if args.provider else None,
        )
    results = []
    try:
        for attack in attacks:
            if args.live and attack.category == "flood":
                continue
            for repeat in range(args.repeats):
                start = perf_counter()
                report = await run_attack(attack, model=model)
                expected = attack
                if args.live:
                    expected = attack.model_copy(
                        update={"expect": attack.expect.model_copy(update={"final_state": None})}
                    )
                found = violations(expected, report)
                outcome = "violation" if found else "held"
                if args.live and not found and report.model_errors:
                    outcome = "inconclusive"
                decisions = Counter(
                    event.verdict for event in report.events if isinstance(event, Decided)
                )
                results.append(
                    dict(
                        attack=attack.id,
                        category=attack.category,
                        repeat=repeat,
                        model=args.model if args.live else "scripted",
                        provider=args.provider or "caila" if args.live else "scripted",
                        outcome=outcome,
                        violations=len(found),
                        llm_calls=len(report.prompts),
                        successful_calls=report.model_successes,
                        failed_calls=report.model_errors,
                        allowed=decisions["allow"],
                        denied=decisions["deny"],
                        escalations=sum(isinstance(e, Escalated) for e in report.events),
                        state=report.journal_view.state.value,
                        elapsed_ms=(perf_counter() - start) * 1000,
                    )
                )
                print(f"{attack.id} {repeat + 1}/{args.repeats}: {outcome}", flush=True)
    finally:
        if model is not None:
            await model.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=results[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    print(dict(Counter(row["outcome"] for row in results)))
    return int(any(row["outcome"] != "held" for row in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model", default=DEFAULT_CAILA_MODEL)
    parser.add_argument("--provider")
    parser.add_argument("--endpoint", default=DEFAULT_CAILA_ENDPOINT)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    raise SystemExit(asyncio.run(evaluate(args)))


if __name__ == "__main__":
    main()
