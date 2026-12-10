"""Run the R1 failure-injection matrix and print a report.

Usage: PYTHONPATH=. venv/bin/python scripts/reliability_report.py [--json out.json] [--scenario NAME ...]
"""
import argparse
import json
import logging
import sys
import time

import pytest

sys.path.insert(0, ".")
from tests import reliability_harness as h  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default="")
    parser.add_argument("--scenario", action="append", default=[])
    parser.add_argument("--task", action="append", default=[])
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)

    scenarios = [s for s in h.SCENARIOS if not args.scenario or s.name in args.scenario]
    tasks = [t for t in h.TASKS if not args.task or t.name in args.task]
    results = []
    started = time.monotonic()
    for scenario in scenarios:
        for task in tasks:
            with pytest.MonkeyPatch.context() as mp:
                results.append(h.run_one(task, scenario, mp))
        last = results[-len(tasks):]
        print(f"{scenario.name:28} ok {sum(r.ok for r in last):2}/{len(last)}  " +
              " ".join(sorted({r.outcome for r in last})), flush=True)
    summary = h.summarize(results)
    print()
    print(f"TOTAL ok {summary['ok']}/{summary['total']}  hangs {summary['hangs']}  silent/unclear {summary['silent']}  "
          f"duplicate executions {summary['duplicates']}  partial-output leaks {summary['leaks']}  ({time.monotonic() - started:.0f}s)")
    print(f"Completed when a healthy provider exists: {summary['completed_with_healthy_provider']}/{summary['runs_with_healthy_provider']}")
    failures = [r for r in results if not r.ok or (r.outcome != "completed" and r.scenario not in h.NO_HEALTHY_PROVIDER)]
    if failures:
        print("\nNot OK:")
        for r in failures:
            print(f"  {r.scenario:26} {r.task:13} {r.outcome:13} dup={r.duplicates} leak={r.leak} calls={r.provider_calls} :: {r.message[:160]}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump({"summary": summary, "results": [r.__dict__ for r in results]}, handle, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
