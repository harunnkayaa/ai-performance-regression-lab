"""Command line entry point.

    perflab scenarios
    perflab compare --candidate-regressions prompt_bloat
    perflab compare --baseline-src ../base-checkout          # CI: base branch vs. this checkout
    perflab compare ... --waiver perf-waivers/rerank-step.json
    perflab decide results/latest.json --waiver ...          # re-decide without re-measuring
    perflab waivers                                          # validate perf-waivers/*.json

Exit codes (the decision of perf-policy.json):
  0 PASS, 1 FAIL, 2 usage error or invalid policy/waiver,
  3 INCONCLUSIVE (host too noisy to decide; re-run),
  4 WARN (a budget was exceeded and no waiver accepts it; blocks the merge).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from ..config import SCENARIOS
from .compare import compare, save, to_markdown
from .detector import load_budgets
from .policy import EXIT_CODES, PolicyError, apply_policy, load_policy, load_waivers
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
    _policy_args(c)

    d = sub.add_parser("decide", help="apply the policy and waivers to a stored result")
    d.add_argument("result", help="JSON written by 'perflab compare'")
    d.add_argument("--json", default=None, help="write the re-decided result here")
    d.add_argument("--md", default=None)
    _policy_args(d)

    w = sub.add_parser("waivers", help="validate waiver files and show whether they are active")
    w.add_argument("paths", nargs="*", type=Path)
    w.add_argument("--policy", default="perf-policy.json")
    w.add_argument("--today", type=date.fromisoformat, default=None)
    args = p.parse_args(argv)

    if args.cmd == "scenarios":
        for name, desc in SCENARIOS.items():
            print(f"{name:22s} {desc}")
        return 0
    if args.cmd == "waivers":
        return _check_waivers(args)

    try:
        policy = load_policy(args.policy)
        waivers = load_waivers(args.waiver, policy)
    except PolicyError as e:
        print(f"perflab: {e}", file=sys.stderr)
        return 2
    today = args.today or datetime.now(timezone.utc).date()

    if args.cmd == "decide":
        result = json.loads(Path(args.result).read_text())
        apply_policy(result, policy, waivers, today)
        return _finish(result, args.json, args.md)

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
    apply_policy(result, policy, waivers, today)
    return _finish(result, args.json, args.md)


def _policy_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--policy", default="perf-policy.json",
                        help="SLOs, guardrails and waiver rules (default: perf-policy.json)")
    parser.add_argument("--waiver", action="append", default=[], type=Path, metavar="FILE",
                        help="a waiver that ships with this change (repeatable)")
    parser.add_argument("--today", type=date.fromisoformat, default=None,
                        help="evaluate waiver expiry on this date (default: today, UTC)")


def _finish(result: dict, json_path, md_path) -> int:
    save(result, json_path, md_path)
    report = to_markdown(result)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(report)
    return EXIT_CODES[result["decision"]["verdict"]]


def _check_waivers(args) -> int:
    paths = args.paths or sorted(Path("perf-waivers").glob("*.json"))
    today = args.today or datetime.now(timezone.utc).date()
    try:
        waivers = load_waivers(paths, load_policy(args.policy))
    except PolicyError as e:
        print(f"perflab: {e}", file=sys.stderr)
        return 2
    for w in waivers:
        state = "expired" if today > w.expires else f"valid until {w.expires.isoformat()}"
        accept = ", ".join(f"{m} ≤ +{b:g}%" for m, b in w.accept.items())
        gain = (f"; needs quality +{w.requires_quality_gain_pp:g} pp"
                if w.requires_quality_gain_pp is not None else "")
        print(f"{w.id}: {state}; accepts {accept}{gain}")
    print(f"{len(waivers)} waiver(s) valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
