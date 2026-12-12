"""Run baseline and candidate in alternating blocks and compare them."""
from __future__ import annotations

import asyncio
import gzip
import json
import platform
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

from ..corpus import load_questions
from .detector import DEFAULT_BUDGETS, Detector, checks_to_dicts, stability, verdict
from .load import Sample, run_block
from .stack import Stack, VersionSpec


async def _warmup(url: str, questions: list[dict], n: int, concurrency: int) -> None:
    if n > 0:
        await run_block(url, questions[:n], concurrency, round_no=-1)


def measure(stack: Stack, baseline: str, candidate: str, questions: list[dict],
            rounds: int, concurrency: int, warmup: int = 20, seed: int = 0) -> dict:
    """Interleave blocks as A B / B A / A B ... so slow drift affects both versions equally."""

    async def run() -> dict:
        samples: dict[str, list[Sample]] = {baseline: [], candidate: []}
        throughput: dict[str, list[float]] = {baseline: [], candidate: []}
        for name in (baseline, candidate):
            await _warmup(stack.urls[name], questions, warmup, concurrency)
        for r in range(rounds):
            order = (baseline, candidate) if r % 2 == 0 else (candidate, baseline)
            for name in order:
                block = await run_block(stack.urls[name], questions, concurrency,
                                        round_no=r, seed=seed * 1000 + r)
                samples[name].extend(block.samples)
                throughput[name].append(block.throughput_rps)
        return {"samples": samples, "throughput": throughput}

    return asyncio.run(run())


def compare(baseline: VersionSpec, candidate: VersionSpec, *, rounds: int = 2,
            concurrency: int = 8, n_questions: int | None = None, warmup: int = 20,
            budgets: dict | None = None, llm_env: dict | None = None,
            llm_base_url: str | None = None, seed: int = 0, raw_path: str | Path | None = None) -> dict:
    questions = load_questions()[:n_questions] if n_questions else load_questions()
    with Stack([baseline, candidate], llm_env=llm_env, llm_base_url=llm_base_url) as stack:
        configs = {v.name: httpx.get(stack.urls[v.name] + "/config").json()
                   for v in (baseline, candidate)}
        started = time.time()
        data = measure(stack, baseline.name, candidate.name, questions, rounds, concurrency,
                       warmup, seed)
        duration = time.time() - started
    if raw_path:
        save_raw(data, raw_path)
    return analyse(data, baseline.name, candidate.name, budgets, configs=configs,
                   params={"rounds": rounds, "concurrency": concurrency,
                           "questions": len(questions), "warmup": warmup, "seed": seed,
                           "measure_seconds": round(duration, 1)})


def analyse(data: dict, baseline: str, candidate: str, budgets: dict | None = None,
            **meta) -> dict:
    checks = Detector(budgets).compare(data["samples"][baseline], data["samples"][candidate])
    regression = verdict(checks)
    env = stability(data["throughput"], budgets or DEFAULT_BUDGETS)
    status = "inconclusive" if not env["stable"] else ("regression" if regression else "pass")
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": {"platform": platform.platform(), "python": platform.python_version(),
                 "machine": platform.machine()},
        "baseline": baseline,
        "candidate": candidate,
        "status": status,
        "regression": regression,
        "stability": env,
        "checks": checks_to_dicts(checks),
        "throughput_rps": {k: [round(x, 1) for x in v] for k, v in data["throughput"].items()},
        **meta,
    }


_VERDICT = {"PASS": "✅ PASS", "WARN": "⚠️ WARN (budget exceeded: fix it or add a waiver)",
            "FAIL": "❌ FAIL", "INCONCLUSIVE": "⏸️ INCONCLUSIVE (unstable host, re-run)"}
_LEVEL_ICON = {"FAIL": "❌", "WARN": "⚠️", "WAIVED": "🟡", "INFO": "ℹ️"}


def to_markdown(result: dict) -> str:
    decision = result.get("decision")
    if decision:
        status = _VERDICT[decision["verdict"]]
    else:
        status = {"regression": "❌ REGRESSION", "pass": "✅ PASS",
                  "inconclusive": "⚠️ INCONCLUSIVE (unstable host, re-run)"}[result["status"]]
    lines = [
        f"## Performance gate: {status}",
        "",
        f"`{result['baseline']}` → `{result['candidate']}` · "
        + ", ".join(f"{k}={v}" for k, v in result.get("params", {}).items()),
        "",
    ]
    level = {}
    if decision:
        for f in decision["findings"]:
            if f["metric"] != "-" and f["metric"] not in level:
                level[f["metric"]] = f["level"]
        if decision["findings"]:
            lines += ["| Decision | Rule | Metric | Why |", "|---|---|---|---|"]
            lines += [f"| {_LEVEL_ICON[f['level']]} {f['level']} | {f['rule']} | {f['metric']} "
                      f"| {f['message']} |" for f in decision["findings"]]
            lines.append("")
        slo = decision.get("slo", {})
        if slo:
            by = {c["metric"]: c for c in result["checks"]}
            cells = []
            for m, lim in slo.items():
                if m in by:
                    bound = f"≤ {lim['max']:g}" if "max" in lim else f"≥ {lim['min']:g}"
                    cells.append(f"`{m}` {by[m]['candidate']:.2f} ({bound})")
            lines += ["SLOs (candidate, absolute): " + " · ".join(cells), ""]
    lines += ["| Metric | Baseline | Candidate | Change | CI low | Budget | Result |",
              "|---|---:|---:|---:|---:|---|---|"]
    for c in result["checks"]:
        change = "" if c["change_pct"] is None else f"{c['change_pct']:+.1f}%"
        low = "" if c["ci_low_pct"] is None else f"{c['ci_low_pct']:+.1f}%"
        if c["metric"] in level:
            res = _LEVEL_ICON[level[c["metric"]]]
        else:
            res = "❌" if c["regression"] and not decision else ("·" if not c["gating"] else "✅")
        lines.append(f"| {c['metric']} | {c['baseline']:.2f} | {c['candidate']:.2f} | {change} "
                     f"| {low} | {c['threshold'] if c['gating'] else 'info'} | {res} |")
    env = result.get("stability")
    if env:
        lines += ["", f"Measurement stability: block throughput spread "
                  + ", ".join(f"`{k}` {v}%" for k, v in env["block_throughput_spread_pct"].items())
                  + f" (limit {env['limit_pct']}%)"]
    tp = result.get("throughput_rps", {})
    if tp:
        lines += ["", "Throughput per block (req/s): "
                  + "; ".join(f"`{k}` {v}" for k, v in tp.items())]
    return "\n".join(lines) + "\n"


def save(result: dict, json_path: str | Path | None, md_path: str | Path | None) -> None:
    if json_path:
        Path(json_path).parent.mkdir(parents=True, exist_ok=True)
        Path(json_path).write_text(json.dumps(result, indent=2, ensure_ascii=False))
    if md_path:
        Path(md_path).parent.mkdir(parents=True, exist_ok=True)
        Path(md_path).write_text(to_markdown(result))


def save_raw(data: dict, path: str | Path) -> None:
    """Store every per-request sample (gzip JSON) so results can be re-analysed."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    payload = {"samples": {k: [asdict(s) for s in v] for k, v in data["samples"].items()},
               "throughput": data["throughput"]}
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"))


def load_raw(path: str | Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        payload = json.load(f)
    return {"samples": {k: [Sample(**s) for s in v] for k, v in payload["samples"].items()},
            "throughput": payload["throughput"]}


__all__ = ["compare", "measure", "analyse", "to_markdown", "save", "save_raw", "load_raw", "VersionSpec"]
