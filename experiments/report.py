"""Build results/RESULTS.md and the charts from results/experiments/*.jsonl.

    python experiments/report.py
"""
from __future__ import annotations

import json
import statistics as st
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from perflab.bench.compare import analyse, load_raw  # noqa: E402
from perflab.bench.detector import load_budgets  # noqa: E402
from perflab.bench.policy import decide, load_policy  # noqa: E402
from perflab.config import REPO_ROOT, SCENARIOS  # noqa: E402

EXP = REPO_ROOT / "results" / "experiments"
OUT = REPO_ROOT / "results"
BLUE, ORANGE, GRAY, INK, INK2 = "#257de0", "#f47230", "#9c9c9c", "#191919", "#666666"
plt.rcParams.update({
    "font.size": 10, "axes.edgecolor": GRAY, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": "#e6e6e6", "grid.linewidth": 0.8, "axes.axisbelow": True,
})


BUDGETS = load_budgets(REPO_ROOT / "perf-budgets.json")
POLICY = load_policy(REPO_ROOT / "perf-policy.json")


def load(name: str) -> list[dict]:
    """Load the stored runs and re-analyse each from its raw samples.

    Re-analysing (instead of trusting the stored verdict) applies the current
    detector and budgets to every run, so all tables use one decision rule.
    """
    path = EXP / f"{name}.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        row = json.loads(line)
        raw = load_raw(REPO_ROOT / row["raw"])
        names = list(raw["samples"])
        fresh = analyse(raw, names[0], names[1], BUDGETS)
        row.update({k: fresh[k] for k in ("status", "regression", "stability", "checks")})
        row["decision"] = decide(fresh["checks"], fresh["stability"], POLICY)["verdict"]
        rows.append(row)
    return rows


def valid(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["status"] != "inconclusive"]


def n_inconclusive(rows: list[dict]) -> int:
    return sum(r["status"] == "inconclusive" for r in rows)


def check(row: dict, metric: str) -> dict:
    return next(c for c in row["checks"] if c["metric"] == metric)


def change(row: dict, metric: str) -> float:
    return check(row, metric)["change_pct"] or 0.0


def flagged(row: dict) -> list[str]:
    return [c["metric"] for c in row["checks"] if c["regression"]]


def decisions(rows: list[dict]) -> str:
    """e.g. 'FAIL 4/5, INCONCLUSIVE 1/5' under perf-policy.json (no waivers)."""
    counts = defaultdict(int)
    for r in rows:
        counts[r["decision"]] += 1
    order = ["FAIL", "WARN", "PASS", "INCONCLUSIVE"]
    return ", ".join(f"{k} {counts[k]}/{len(rows)}" for k in order if counts[k])


def med(xs) -> float:
    return st.median(xs) if xs else float("nan")


def fmt(x: float) -> str:
    return f"{x:+.1f}%"


# --------------------------------------------------------------------------- scenarios
def scenarios_section(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    by = defaultdict(list)
    for r in rows:
        by[(r["scenario"], r["concurrency_label"])].append(r)
    lines = ["## 1. Six injected regressions", "",
             "Candidate = baseline + one scenario. 200 questions, 2 rounds (A/B then B/A), "
             "8 concurrent clients, repeated 5 times with fresh service processes per scenario. "
             "Changes are medians over the runs; *detected* counts runs in which the gate failed. "
             "Runs the stability check marked inconclusive are excluded and listed.", "",
             "| Scenario | Detected (c=8) | P95 latency | Tokens / req | Model calls / req | Checks that fired | Detected with 1 client | Decision (c=8, no waiver) |",
             "|---|---:|---:|---:|---:|---|---:|---|"]
    detected_total = 0
    for name in SCENARIOS:
        r8_all, r1_all = by.get((name, 8), []), by.get((name, 1), [])
        r8, r1 = valid(r8_all), valid(r1_all)
        if not r8:
            continue
        det = sum(r["regression"] for r in r8)
        detected_total += det == len(r8)
        inc = n_inconclusive(r8_all)
        fired = sorted({m for r in r8 for m in flagged(r)})
        c1 = f"{sum(r['regression'] for r in r1)}/{len(r1)}" if r1 else "–"
        c1_p95 = f" ({fmt(med([change(r, 'latency_p95_ms') for r in r1]))})" if r1 else ""
        lines.append(
            f"| `{name}` | {det}/{len(r8)}{f' (+{inc} inconclusive)' if inc else ''} | {fmt(med([change(r, 'latency_p95_ms') for r in r8]))} "
            f"| {fmt(med([change(r, 'tokens_per_request') for r in r8]))} "
            f"| {fmt(med([change(r, 'llm_calls_per_request') for r in r8]))} "
            f"| {', '.join(f'`{m}`' for m in fired)} | {c1}{c1_p95} | {decisions(r8_all)} |")
    lines += ["", f"**{detected_total} of {len(SCENARIOS)} scenarios were detected in every run.**", "",
              "*Decision* re-applies [`perf-policy.json`](../perf-policy.json) to the same runs: "
              "FAIL = an SLO or guardrail is broken (cannot be waived); WARN = a relative budget is "
              "broken and no waiver accepts it (blocks the merge too, but a reviewed waiver can accept it).", ""]
    _chart_scenarios(by)
    lines += ["![scenario effects](chart_scenarios.png)", ""]
    return lines


def _chart_scenarios(by) -> None:
    names = [n for n in SCENARIOS if valid(by.get((n, 8), []))]
    p95 = [med([change(r, "latency_p95_ms") for r in valid(by[(n, 8)])]) for n in names]
    tok = [med([change(r, "tokens_per_request") for r in valid(by[(n, 8)])]) for n in names]
    y = np.arange(len(names))
    fig, ax = plt.subplots(figsize=(8.5, 4.2), dpi=150)
    h = 0.36
    ax.barh(y - h / 2 - 0.01, p95, h, color=BLUE, label="P95 latency")
    ax.barh(y + h / 2 + 0.01, tok, h, color=ORANGE, label="Tokens per request")
    ax.set_xscale("symlog", linthresh=20)
    ax.set_xticks([0, 10, 20, 50, 100, 200, 500, 1000])
    ax.set_xticklabels(["0", "+10%", "+20%", "+50%", "+100%", "+200%", "+500%", "+1000%"])
    ax.set_yticks(y, [n.replace("_", " ") for n in names])
    ax.invert_yaxis()
    ax.grid(axis="y", visible=False)
    for yi, v in zip(y - h / 2, p95):
        ax.text(max(v, 0) * 1.08 + 1, yi, fmt(v), va="center", fontsize=8, color=INK)
    for yi, v in zip(y + h / 2, tok):
        if abs(v) >= 0.05:
            ax.text(max(v, 0) * 1.08 + 1, yi, fmt(v), va="center", fontsize=8, color=INK)
    ax.set_xlabel("Change vs. baseline (median of 5 runs, symlog scale)")
    ax.set_title("What each injected regression does to latency and cost", loc="left", color=INK)
    ax.legend(frameon=False, loc="lower right")
    fig.tight_layout()
    fig.savefig(OUT / "chart_scenarios.png")
    plt.close(fig)


# --------------------------------------------------------------------------- false positives
def false_positive_section(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    all_rows, rows = rows, valid(rows)
    alarms = [r for r in rows if r["regression"]]
    p95 = [change(r, "latency_p95_ms") for r in rows]
    lows = [check(r, "latency_p95_ms")["ci_low_pct"] for r in rows]
    tol = rows[0]["checks"][0]["threshold"]
    lines = ["## 2. False positives: baseline vs. an identical baseline", "",
             f"Two processes of the same version, {len(all_rows)} runs, same protocol as above.", "",
             f"- Inconclusive (unstable host): {n_inconclusive(all_rows)} of {len(all_rows)}",
             f"- Decision under perf-policy.json: {decisions(all_rows)}",
             f"- Runs with any alarm: **{len(alarms)} / {len(rows)}**"
             + (f" (metrics: {', '.join(sorted({m for r in alarms for m in flagged(r)}))})" if alarms else ""),
             f"- P95 latency change between identical versions: median {fmt(med(p95))}, "
             f"range {fmt(min(p95))} … {fmt(max(p95))}",
             f"- Highest lower confidence bound of the P95 change: {fmt(max(lows))} (gate: {tol})",
             "- Token and model-call counts were identical in every run except for retries "
             "after the mock's random 1 % HTTP 503s.", "",
             "![false positives](chart_false_positives.png)", ""]
    fig, ax = plt.subplots(figsize=(8.5, 3.2), dpi=150)
    x = np.arange(len(rows))
    ax.axhline(0, color=GRAY, lw=1)
    ax.axhline(10, color=INK2, lw=1, ls="--")
    ax.text(len(rows) - 0.5, 10.6, "gate: lower bound must exceed +10%", ha="right", fontsize=8, color=INK2)
    ax.plot(x, p95, "o", color=BLUE, ms=6, label="P95 change (point estimate)")
    ax.plot(x, lows, "v", color=ORANGE, ms=6, label="99% lower confidence bound")
    ax.set_xticks(x, [str(i + 1) for i in x])
    ax.set_xlabel("Run (baseline vs. identical baseline)")
    ax.set_ylabel("Relative change")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:+.0f}%")
    ax.set_title("A/A runs: noise stays below the gate", loc="left", color=INK)
    ax.legend(frameon=False, loc="lower left", ncols=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "chart_false_positives.png")
    plt.close(fig)
    return lines


# --------------------------------------------------------------------------- sensitivity
def sensitivity_section(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    by = defaultdict(list)
    for r in rows:
        by[(r["knob"], r["injected_pct"])].append(r)
    metric = {"latency": "latency_p95_ms", "tokens": "tokens_per_request"}
    lines = ["## 3. Sensitivity: how small a regression does the gate catch?", "",
             "Synthetic knobs: `latency` sleeps for N % of each request's own handling time; "
             "`tokens` pads the prompt by N % of its characters. 5 runs per level.", "",
             "| Knob | Injected | Measured change (median) | Detected | Inconclusive |", "|---|---:|---:|---:|---:|"]
    curves = {}
    for (knob, pct), rs_all in sorted(by.items()):
        rs = valid(rs_all)
        m = metric[knob]
        measured = med([change(r, m) for r in rs])
        hits = sum(m in flagged(r) for r in rs)
        curves.setdefault(knob, []).append((pct, measured, hits / len(rs)))
        lines.append(f"| {knob} | +{pct}% | {fmt(measured)} {m.replace('_', ' ')} | {hits}/{len(rs)} "
                     f"| {n_inconclusive(rs_all)} |")
    lines += ["", "![sensitivity](chart_sensitivity.png)", ""]
    fig, ax = plt.subplots(figsize=(8.5, 3.6), dpi=150)
    for knob, color, label in (("latency", BLUE, "P95 latency"), ("tokens", ORANGE, "Tokens per request")):
        pts = sorted(curves.get(knob, []))
        if pts:
            ax.plot([p[1] for p in pts], [p[2] * 100 for p in pts], "-o", color=color, lw=2, ms=7, label=label)
    for target, label in ((15, "token target 15%"), (20, "latency target 20%")):
        ax.axvline(target, color=GRAY, lw=1, ls="--")
        ax.text(target + 0.4, 6, label, fontsize=8, color=INK2, rotation=90, va="bottom")
    ax.set_xlabel("Measured change of the metric (median over runs)")
    ax.set_ylabel("Runs detected")
    ax.xaxis.set_major_formatter(lambda v, _: f"+{v:.0f}%")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
    ax.set_ylim(-5, 105)
    ax.set_title("Detection rate by regression size", loc="left", color=INK)
    ax.legend(frameon=False, loc="center right")
    fig.tight_layout()
    fig.savefig(OUT / "chart_sensitivity.png")
    plt.close(fig)
    return lines


# --------------------------------------------------------------------------- telemetry
def telemetry_section(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    lines = ["## 4. Cost of the telemetry itself", "",
             "Baseline with `PERFLAB_TELEMETRY=off` (no tracer, no metrics) vs. `on` "
             "(OpenTelemetry BatchSpanProcessor → OTLP/HTTP, Prometheus histograms).", "",
             "| Clients | Runs | P50 latency | P95 latency | Server time outside the model call (median, off → on) |",
             "|---:|---:|---:|---:|---:|"]
    by = defaultdict(list)
    for r in rows:
        by[r["concurrency_label"]].append(r)
    for c, rs_all in sorted(by.items(), reverse=True):
        rs = valid(rs_all)
        off, on = [], []
        for r in rs:
            raw = load_raw(REPO_ROOT / r["raw"])
            for name, bucket in (("telemetry-off", off), ("telemetry-on", on)):
                bucket += [s.stages_ms["server_total"] - s.stages_ms["generate"]
                           for s in raw["samples"][name] if s.ok]
        lines.append(f"| {c} | {len(rs)} | {fmt(med([change(r, 'latency_p50_ms') for r in rs]))} "
                     f"| {fmt(med([change(r, 'latency_p95_ms') for r in rs]))} "
                     f"| {st.median(off):.2f} ms → {st.median(on):.2f} ms |")
    lines.append("")
    return lines


def main() -> None:
    parts = ["# Results", "",
             "Generated by `python experiments/report.py` from `results/experiments/*.jsonl`. "
             "Every per-request sample is in `results/raw/`.", ""]
    host = next((r["host"] for name in ("scenarios", "false_positives") for r in load(name)), None)
    if host:
        parts += [f"Host: `{host['platform']}`, Python {host['python']}. "
                  "Load generator, services and mock LLM share one laptop; other processes were running.", ""]
    parts += scenarios_section(load("scenarios"))
    parts += false_positive_section(load("false_positives"))
    parts += sensitivity_section(load("sensitivity"))
    parts += telemetry_section(load("telemetry"))
    (OUT / "RESULTS.md").write_text("\n".join(parts))
    print("wrote", OUT / "RESULTS.md")


if __name__ == "__main__":
    main()
