"""Repeatable experiments behind the numbers in results/RESULTS.md.

    python experiments/run_experiments.py false-positives --runs 20
    python experiments/run_experiments.py scenarios --runs 5
    python experiments/run_experiments.py sensitivity --runs 5
    python experiments/run_experiments.py telemetry --runs 5
    python experiments/run_experiments.py all

Every run stores its full report (results/experiments/<experiment>.jsonl, one
line per run) and every per-request sample (results/raw/<experiment>/*.json.gz),
so all tables and charts can be regenerated without re-running anything.
Run on an otherwise idle machine: other load shows up as latency noise.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from perflab.bench.compare import analyse, measure, save_raw
from perflab.bench.detector import load_budgets
from perflab.bench.stack import Stack, VersionSpec
from perflab.config import REPO_ROOT, SCENARIOS
from perflab.corpus import load_questions

OUT = REPO_ROOT / "results" / "experiments"
RAW = REPO_ROOT / "results" / "raw"
BUDGETS = load_budgets(REPO_ROOT / "perf-budgets.json")


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run_series(experiment: str, label: str, baseline: VersionSpec, candidate: VersionSpec,
               runs: int, *, rounds: int = 2, concurrency: int = 8, n_questions: int | None = None,
               extra: dict | None = None) -> list[dict]:
    """Start the two versions once, then measure them ``runs`` times."""
    questions = load_questions()[:n_questions] if n_questions else load_questions()
    rows = []
    OUT.mkdir(parents=True, exist_ok=True)
    with Stack([baseline, candidate]) as stack:
        for run in range(runs):
            started = time.time()
            data = measure(stack, baseline.name, candidate.name, questions, rounds, concurrency,
                           warmup=20, seed=run)
            raw_path = RAW / experiment / f"{label}-run{run:02d}.json.gz"
            save_raw(data, raw_path)
            result = analyse(data, baseline.name, candidate.name, BUDGETS, params={
                "rounds": rounds, "concurrency": concurrency, "questions": len(questions),
                "seed": run, "measure_seconds": round(time.time() - started, 1)})
            row = {"experiment": experiment, "label": label, "run": run,
                   "raw": str(raw_path.relative_to(REPO_ROOT)), **(extra or {}), **result}
            rows.append(row)
            with open(OUT / f"{experiment}.jsonl", "a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            flagged = [c["metric"] for c in result["checks"] if c["regression"]]
            p95 = next(c for c in result["checks"] if c["metric"] == "latency_p95_ms")
            _log(f"{experiment}/{label} run {run}: status={result['status']} "
                 f"spread={result['stability']['block_throughput_spread_pct']} "
                 f"p95 {p95['change_pct']:+.1f}% flagged={flagged}")
    return rows


def false_positives(runs: int) -> None:
    run_series("false_positives", "baseline-vs-baseline",
               VersionSpec.from_regressions("baseline"), VersionSpec.from_regressions("baseline-copy"),
               runs)


def scenarios(runs: int) -> None:
    for name in SCENARIOS:
        run_series("scenarios", f"{name}-c8", VersionSpec.from_regressions("baseline"),
                   VersionSpec.from_regressions("candidate", name), runs,
                   extra={"scenario": name, "concurrency_label": 8})
    # The same scenarios with a single sequential client: which ones disappear?
    for name in SCENARIOS:
        run_series("scenarios", f"{name}-c1", VersionSpec.from_regressions("baseline"),
                   VersionSpec.from_regressions("candidate", name), 1, concurrency=1,
                   n_questions=100, extra={"scenario": name, "concurrency_label": 1})


def sensitivity(runs: int) -> None:
    for pct in (5, 10, 15, 20, 30):
        run_series("sensitivity", f"latency+{pct}", VersionSpec.from_regressions("baseline"),
                   VersionSpec.from_regressions("candidate", PERFLAB_INJECT_LATENCY_PCT=pct), runs,
                   extra={"knob": "latency", "injected_pct": pct})
    for pct in (5, 10, 15, 20, 30):
        run_series("sensitivity", f"prompt+{pct}", VersionSpec.from_regressions("baseline"),
                   VersionSpec.from_regressions("candidate", PERFLAB_INJECT_PROMPT_PCT=pct), runs,
                   extra={"knob": "tokens", "injected_pct": pct})


def telemetry(runs: int) -> None:
    for c in (8, 1):
        run_series("telemetry", f"off-vs-on-c{c}", VersionSpec.from_regressions("telemetry-off", telemetry="off"),
                   VersionSpec.from_regressions("telemetry-on", telemetry="on"),
                   runs if c == 8 else max(1, runs // 2), concurrency=c,
                   n_questions=None if c == 8 else 100, extra={"concurrency_label": c})


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("experiment", choices=["false-positives", "scenarios", "sensitivity", "telemetry", "all"])
    p.add_argument("--runs", type=int, default=None)
    args = p.parse_args()
    plan = {
        "false-positives": (false_positives, 20),
        "scenarios": (scenarios, 5),
        "sensitivity": (sensitivity, 5),
        "telemetry": (telemetry, 6),
    }
    names = list(plan) if args.experiment == "all" else [args.experiment]
    for name in names:
        fn, default_runs = plan[name]
        _log(f"=== {name}")
        fn(args.runs or default_runs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
