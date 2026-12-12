"""Turn measured checks into a decision: PASS, WARN or FAIL.

The detector answers *what changed, and how sure are we*. This module answers
*is that acceptable*. The two are kept apart on purpose: the same measurement
can be re-decided under a different policy or waiver without re-running the
benchmark (``perflab decide``).

Rules
-----
* **SLOs** are absolute limits on the candidate (P95 latency, tokens per
  request, model calls per request, error rate, accuracy). Breaking one is
  FAIL and no waiver can change that: it is a promise to users, not a budget.
* **Guardrails** are relative checks that are never a trade-off (error rate
  went up, accuracy went down). Breaking one is FAIL and cannot be waived.
* **Budgets** are relative checks that *can* be a deliberate trade-off
  (latency, a stage's P95, tokens, model calls, attempts). Breaking one is
  WARN. WARN blocks the merge, unless a waiver that ships with the change
  accepts that exact metric up to a stated bound.
* A waived metric that is *confidently* worse than its waiver's bound is
  FAIL: the change did more damage than what was accepted.
* A waiver can require a quality gain (``requires_quality_gain_pp``): the
  trade-off was justified by better answers, so without them it does not apply.
* On an unstable host, timing-based checks are not trusted (INCONCLUSIVE), but
  counted metrics (tokens, calls, errors, accuracy) still are: a token SLO
  breach is FAIL even on a noisy machine.

No composite score: every finding names one metric, one number and one rule.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

PASS, WARN, FAIL, INCONCLUSIVE = "PASS", "WARN", "FAIL", "INCONCLUSIVE"
WAIVED, INFO = "WAIVED", "INFO"
EXIT_CODES = {PASS: 0, FAIL: 1, INCONCLUSIVE: 3, WARN: 4}

TIMING_PREFIXES = ("latency_", "stage_")
WAIVABLE = re.compile(r"^(latency_p95_ms|stage_p95_ms\[[a-z_]+\]|tokens_per_request"
                      r"|llm_calls_per_request|llm_attempts_per_request)$")
WAIVER_KEYS = {"id", "reason", "created", "expires", "accept", "requires_quality_gain_pp", "ticket"}

DEFAULT_POLICY = {
    "slo": {
        "latency_p95_ms": {"max": 400.0},
        "tokens_per_request": {"max": 1000.0},
        "llm_calls_per_request": {"max": 1.5},
        "error_rate_pct": {"max": 1.0},
        "accuracy_pct": {"min": 95.0},
    },
    "non_waivable": ["error_rate_pct", "accuracy_pct"],
    "quality_metric": "accuracy_pct",
    "waivers": {"max_days": 90, "min_reason_chars": 20},
}


class PolicyError(ValueError):
    """A policy or waiver file is invalid (exit code 2)."""


def load_policy(path: str | Path | None) -> dict:
    if path is None or not Path(path).exists():
        return DEFAULT_POLICY
    with open(path) as f:
        user = json.load(f)
    policy = {**DEFAULT_POLICY, **{k: v for k, v in user.items() if not k.startswith("_")}}
    policy["waivers"] = {**DEFAULT_POLICY["waivers"], **user.get("waivers", {})}
    return policy


@dataclass
class Waiver:
    id: str
    path: str
    reason: str
    created: date
    expires: date
    accept: dict[str, float]  # metric -> largest accepted relative change, in %
    requires_quality_gain_pp: float | None = None
    ticket: str | None = None


def _date(value, field: str, path: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise PolicyError(f"{path}: '{field}' must be a date (YYYY-MM-DD), got {value!r}") from None


def load_waiver(path: str | Path, policy: dict | None = None) -> Waiver:
    """Read and validate one waiver file. Strict: a typo must not silently widen a waiver."""
    policy = policy or DEFAULT_POLICY
    p = str(path)
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise PolicyError(f"{p}: cannot read waiver ({e})") from None
    if not isinstance(raw, dict):
        raise PolicyError(f"{p}: a waiver is a JSON object")
    unknown = set(raw) - WAIVER_KEYS
    if unknown:
        raise PolicyError(f"{p}: unknown field(s) {sorted(unknown)}; allowed: {sorted(WAIVER_KEYS)}")
    missing = {"id", "reason", "created", "expires", "accept"} - set(raw)
    if missing:
        raise PolicyError(f"{p}: missing field(s) {sorted(missing)}")
    if raw["id"] != Path(path).stem:
        raise PolicyError(f"{p}: id {raw['id']!r} must equal the file name {Path(path).stem!r}")
    rules = policy["waivers"]
    if not isinstance(raw["reason"], str) or len(raw["reason"].strip()) < rules["min_reason_chars"]:
        raise PolicyError(f"{p}: 'reason' must explain the trade-off "
                          f"(at least {rules['min_reason_chars']} characters)")
    created, expires = _date(raw["created"], "created", p), _date(raw["expires"], "expires", p)
    if expires <= created:
        raise PolicyError(f"{p}: 'expires' must be after 'created'")
    if (expires - created).days > rules["max_days"]:
        raise PolicyError(f"{p}: a waiver may last at most {rules['max_days']} days")
    if not isinstance(raw["accept"], dict) or not raw["accept"]:
        raise PolicyError(f"{p}: 'accept' must name at least one metric")
    accept = {}
    for metric, bound in raw["accept"].items():
        if metric in policy["non_waivable"]:
            raise PolicyError(f"{p}: {metric} is a guardrail and cannot be waived")
        if not WAIVABLE.match(metric):
            raise PolicyError(f"{p}: {metric!r} is not a waivable metric "
                              "(latency_p95_ms, stage_p95_ms[<stage>], tokens_per_request, "
                              "llm_calls_per_request, llm_attempts_per_request)")
        value = bound.get("max_change_pct") if isinstance(bound, dict) else None
        if not isinstance(value, (int, float)) or value <= 0:
            raise PolicyError(f"{p}: accept.{metric} needs a positive 'max_change_pct'")
        accept[metric] = float(value)
    gain = raw.get("requires_quality_gain_pp")
    if gain is not None and (not isinstance(gain, (int, float)) or gain < 0):
        raise PolicyError(f"{p}: 'requires_quality_gain_pp' must be a number ≥ 0")
    return Waiver(raw["id"], p, raw["reason"].strip(), created, expires, accept,
                  None if gain is None else float(gain), raw.get("ticket"))


def load_waivers(paths, policy: dict | None = None) -> list[Waiver]:
    return [load_waiver(p, policy) for p in paths]


@dataclass
class Finding:
    level: str  # FAIL, WARN, WAIVED or INFO
    rule: str  # slo, guardrail, budget, waiver
    metric: str
    message: str
    waiver: str | None = None


def _combined_bound(bounds: list[float]) -> float:
    """Two waivers accepting +20 % each accept +44 % together (they compound)."""
    return (math.prod(1 + b / 100 for b in bounds) - 1) * 100


def _fmt(x: float | None, unit: str = "%") -> str:
    return "n/a" if x is None else f"{x:+.1f}{unit}"


def decide(checks: list[dict], stability: dict | None = None, policy: dict | None = None,
           waivers: list[Waiver] | None = None, today: date | None = None) -> dict:
    """Apply SLOs, guardrails, budgets and waivers to one measurement."""
    policy = policy or DEFAULT_POLICY
    waivers = waivers or []
    today = today or date.today()
    by = {c["metric"]: c for c in checks}
    stable = True if stability is None else bool(stability["stable"])

    def trusted(metric: str) -> bool:
        return stable or not metric.startswith(TIMING_PREFIXES)

    findings: list[Finding] = []

    # 1. SLOs: absolute, on the candidate, never waivable.
    for metric, limit in policy["slo"].items():
        c = by.get(metric)
        if c is None or not trusted(metric):
            continue
        v = c["candidate"]
        if "max" in limit and v > limit["max"]:
            findings.append(Finding(FAIL, "slo", metric, f"{v:.2f} > SLO max {limit['max']:g}"))
        if "min" in limit and v < limit["min"]:
            findings.append(Finding(FAIL, "slo", metric, f"{v:.2f} < SLO min {limit['min']:g}"))

    # 2. Which waivers apply to this measurement?
    q = by.get(policy["quality_metric"])
    gain_pp = None if q is None else q["candidate"] - q["baseline"]
    waiver_state = []
    active: list[Waiver] = []
    for w in waivers:
        note = ""
        if today > w.expires:
            note = f"expired on {w.expires.isoformat()}"
        elif w.requires_quality_gain_pp is not None and (
                gain_pp is None or gain_pp < w.requires_quality_gain_pp):
            note = (f"requires {policy['quality_metric']} +{w.requires_quality_gain_pp:g} pp, "
                    f"measured {_fmt(gain_pp, ' pp')}")
        if note:
            findings.append(Finding(INFO, "waiver", "-", f"waiver {w.id} not applied: {note}", w.id))
        else:
            active.append(w)
        waiver_state.append({"id": w.id, "path": w.path, "active": not note, "note": note,
                             "reason": w.reason, "expires": w.expires.isoformat(),
                             "accept": w.accept, "requires_quality_gain_pp": w.requires_quality_gain_pp})

    # 3. Relative checks: guardrails FAIL, budgets WARN unless waived.
    used: set[str] = set()
    for c in checks:
        m = c["metric"]
        if not c["regression"] or not trusted(m):
            continue
        if m in policy["non_waivable"]:
            findings.append(Finding(FAIL, "guardrail", m,
                                    f"{c['baseline']:.2f} → {c['candidate']:.2f} breaks {c['threshold']}"))
            continue
        change = f"{_fmt(c['change_pct'])} (CI low {_fmt(c['ci_low_pct'])})"
        covering = [w for w in active if m in w.accept]
        if not covering:
            findings.append(Finding(WARN, "budget", m, f"{change} exceeds budget {c['threshold']}; "
                                    "fix it, or add a waiver that accepts it"))
            continue
        bound = _combined_bound([w.accept[m] for w in covering])
        ids = ", ".join(w.id for w in covering)
        used.update(w.id for w in covering)
        if c["ci_low_pct"] is not None and c["ci_low_pct"] > bound:
            findings.append(Finding(FAIL, "waiver", m, f"{change} is beyond the accepted "
                                    f"+{bound:.1f}% of waiver {ids}", ids))
        else:
            findings.append(Finding(WAIVED, "budget", m, f"{change} accepted by waiver {ids} "
                                    f"(up to +{bound:.1f}%)", ids))
    for w in active:
        if w.id not in used:
            findings.append(Finding(INFO, "waiver", "-", f"waiver {w.id} was not needed", w.id))

    levels = {f.level for f in findings}
    if FAIL in levels:
        verdict = FAIL
    elif not stable:
        verdict = INCONCLUSIVE
    elif WARN in levels:
        verdict = WARN
    else:
        verdict = PASS
    order = {FAIL: 0, WARN: 1, WAIVED: 2, INFO: 3}
    findings.sort(key=lambda f: order[f.level])
    return {"verdict": verdict, "findings": [asdict(f) for f in findings],
            "waivers": waiver_state, "slo": policy["slo"], "stable": stable}


def apply_policy(result: dict, policy: dict | None = None, waivers: list[Waiver] | None = None,
                 today: date | None = None) -> dict:
    """Attach a decision to a measurement result (from ``compare``/``analyse``)."""
    result["decision"] = decide(result["checks"], result.get("stability"), policy, waivers, today)
    return result
