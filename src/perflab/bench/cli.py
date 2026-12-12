"""Command line entry point.

    perflab scenarios
    perflab compare --candidate-regressions prompt_bloat
    perflab compare --baseline-src ../base-checkout          # CI: base branch vs. this checkout

Exit codes: 0 pass, 1 regression (the CI gate), 2 usage error,
3 inconclusive (the host was too noisy to decide; re-run).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..config import SCENARIOS
from .compare import compare, save, to_markdown
from .detector import load_budgets
from .stack import VersionSpec


def _env_pairs(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        key, _, value = item.partition("=")
        out[key] = value
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="perflab")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scenarios", help="list the injectable regressions")

    c = sub.add_parser("compare", help="benchmark baseline vs candidate and gate on budgets")
    c.add_argument("--baseline-regressions", default="")
    c.add_argument("--candidate-regressions", default="")
    c.add_argument("--baseline-env", action="append", default=[], metavar="KEY=VALUE")
    c.add_argument("--candidate-env", action="append", default=[], metavar="KEY=VALUE")
    c.add_argument("--baseline-src", type=Path, help="source tree of the baseline (default: this repo)")
    c.add_argument("--candidate-src", type=Path, help="source tree of the candidate (default: this repo)")
    c.add_argument("--telemetry", default="on", choices=["on", "off"])
    c.add_argument("--rounds", type=int, default=2)
    c.add_argument("--concurrency", type=int, default=8)
    c.add_argument("--questions", type=int, default=None, help="use only the first N questions")
    c.add_argument("--warmup", type=int, default=20)
    c.add_argument("--budgets", default="perf-budgets.json")
    c.add_argument("--llm-base-url", default=None,
                   help="use a real OpenAI-compatible server (e.g. http://localhost:11434/v1)")
    c.add_argument("--llm-model", default=None)
    c.add_argument("--json", default="results/latest.json")
    c.add_argument("--md", default="results/latest.md")
    c.add_argument("--raw", default=None, help="also store every per-request sample (.json.gz)")
    c.add_argument("--seed", type=int, default=0)
    args = p.parse_args(argv)

    if args.cmd == "scenarios":
        for name, desc in SCENARIOS.items():
            print(f"{name:22s} {desc}")
        return 0

    common = {"PERFLAB_TELEMETRY": args.telemetry}
    if args.llm_model:
        common["PERFLAB_LLM_MODEL"] = args.llm_model
    baseline = VersionSpec("baseline", {**common, "PERFLAB_REGRESSIONS": args.baseline_regressions,
                                        **_env_pairs(args.baseline_env)}, args.baseline_src)
    candidate = VersionSpec("candidate", {**common, "PERFLAB_REGRESSIONS": args.candidate_regressions,
                                          **_env_pairs(args.candidate_env)}, args.candidate_src)
    result = compare(baseline, candidate, rounds=args.rounds, concurrency=args.concurrency,
                     n_questions=args.questions, warmup=args.warmup,
                     budgets=load_budgets(args.budgets), llm_base_url=args.llm_base_url,
                     seed=args.seed, raw_path=args.raw)
    save(result, args.json, args.md)
    report = to_markdown(result)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(report)
    return {"pass": 0, "regression": 1, "inconclusive": 3}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
