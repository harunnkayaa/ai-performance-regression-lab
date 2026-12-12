"""Decide whether a candidate is a performance or cost regression.

Design
------
* **Paired samples.** Both versions answer the same questions, in several
  rounds. Each question is one unit; a bootstrap resamples *questions* and
  keeps the baseline and candidate measurements of a question together, so
  question-to-question differences (long vs. short answers) cancel out.
* **"Worse by more than the tolerance, with high confidence".** A metric is
  flagged only when the one-sided lower confidence bound of its relative change
  exceeds the budget's tolerance. A point estimate above the tolerance is not
  enough; noise alone must be an unlikely explanation.
* **Two resampling schemes.** Latency is resampled by question (above): with
  only a few rounds per question, run-to-run timing noise of one question
  cannot be estimated on its own, and the question-level bootstrap is the
  conservative choice. Cost metrics (tokens, model calls) are *counted*, not
  timed: the question set is the workload definition, so the question set is
  held fixed and only the rounds of each question are resampled. A +10 %
  token increase that comes entirely from 5 % of the questions is then a
  +10 % increase of this workload's bill, not "possibly noise".
* **Absolute floors** for small numbers (sub-millisecond stages), so that a
  0.3 ms -> 0.5 ms jitter is not reported as "+66 %".
* **Stage-level checks.** A slower retrieval step can hide inside the noise of
  a 150 ms model call. Comparing every stage's P95 separately exposes it.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .load import Sample

DEFAULT_BUDGETS = {
    "confidence": 0.99,
    "bootstrap_resamples": 2000,
    "seed": 12345,
    "metrics": {
        "latency_p95_ms": {"tolerance_pct": 10.0},
        "stage_p95_ms": {"tolerance_pct": 25.0, "min_abs_ms": 2.0},
        "tokens_per_request": {"tolerance_pct": 5.0},
        "llm_calls_per_request": {"tolerance_pct": 5.0},
        "llm_attempts_per_request": {"tolerance_pct": 10.0},
        "error_rate": {"max_increase_pp": 2.0},
        "accuracy": {"max_drop_pp": 2.0},
    },
    # Measurement validity: if one version's own blocks disagree on throughput by
    # more than this, the host was disturbed (other load, sleep, thermal) and the
    # comparison is reported as inconclusive instead of pass/fail.
    "stability": {"max_block_throughput_spread_pct": 10.0},
}


def load_budgets(path: str | Path | None) -> dict:
    if path is None or not Path(path).exists():
        return DEFAULT_BUDGETS
    with open(path) as f:
        user = json.load(f)
    merged = {**DEFAULT_BUDGETS, **{k: v for k, v in user.items() if k != "metrics"}}
    merged["metrics"] = {**DEFAULT_BUDGETS["metrics"], **user.get("metrics", {})}
    merged["stability"] = {**DEFAULT_BUDGETS["stability"], **user.get("stability", {})}
    return merged


def stability(throughput: dict[str, list[float]], budgets: dict | None = None) -> dict:
    """Spread of block throughput within each version: (max - min) / mean."""
    limit = (budgets or DEFAULT_BUDGETS)["stability"]["max_block_throughput_spread_pct"]
    spread = {name: (max(v) - min(v)) / (sum(v) / len(v)) * 100 if len(v) > 1 and sum(v) else 0.0
              for name, v in throughput.items()}
    return {"stable": all(x <= limit for x in spread.values()),
            "block_throughput_spread_pct": {k: round(v, 1) for k, v in spread.items()},
            "limit_pct": limit}


@dataclass
class Check:
    metric: str
    baseline: float
    candidate: float
    change_pct: float | None  # point estimate, relative
    ci_low_pct: float | None  # one-sided lower confidence bound of the relative change
    threshold: str
    regression: bool
    gating: bool = True


def _matrix(samples: list[Sample], qids: list[str], value) -> np.ndarray:
    """questions x rounds matrix of a per-request value (NaN where missing)."""
    rounds = sorted({s.round for s in samples})
    r_index = {r: i for i, r in enumerate(rounds)}
    q_index = {q: i for i, q in enumerate(qids)}
    out = np.full((len(qids), len(rounds)), np.nan)
    for s in samples:
        if s.qid in q_index:
            v = value(s)
            if v is not None:
                out[q_index[s.qid], r_index[s.round]] = v
    return out


def _p95(x: np.ndarray) -> float:
    x = x[~np.isnan(x)]
    return float(np.percentile(x, 95)) if x.size else float("nan")


def _mean(x: np.ndarray) -> float:
    x = x[~np.isnan(x)]
    return float(x.mean()) if x.size else float("nan")


class Detector:
    def __init__(self, budgets: dict | None = None):
        self.budgets = budgets or DEFAULT_BUDGETS
        self.conf = float(self.budgets["confidence"])
        self.n_boot = int(self.budgets["bootstrap_resamples"])
        self.rng = np.random.default_rng(self.budgets.get("seed", 0))

    def _resample(self, m: np.ndarray, mode: str, q_idx: np.ndarray) -> np.ndarray:
        if mode == "questions":
            return m[q_idx].ravel()
        # "rounds": keep every question, resample its rounds with replacement.
        r_idx = self.rng.integers(0, m.shape[1], size=m.shape)
        return np.take_along_axis(m, r_idx, axis=1).ravel()

    def _relative(self, base: np.ndarray, cand: np.ndarray, stat,
                  mode: str = "questions") -> tuple[float, float, float, float]:
        """Point estimates and the one-sided lower bound of cand/base - 1."""
        b, c = stat(base.ravel()), stat(cand.ravel())
        if not np.isfinite(b) or b == 0:
            return b, c, float("nan"), float("nan")
        n = base.shape[0]
        changes = np.empty(self.n_boot)
        for i in range(self.n_boot):
            q_idx = self.rng.integers(0, n, size=n)  # shared: keeps the pairing
            bb = stat(self._resample(base, mode, q_idx))
            cc = stat(self._resample(cand, mode, q_idx))
            changes[i] = cc / bb - 1 if bb else np.nan
        low = float(np.nanquantile(changes, 1 - self.conf))
        return b, c, c / b - 1, low

    def _ratio_check(self, name: str, base, cand, stat, tolerance_pct: float,
                     min_abs: float = 0.0, gating: bool = True, mode: str = "questions") -> Check:
        b, c, change, low = self._relative(base, cand, stat, mode)
        tol = tolerance_pct / 100
        regression = bool(np.isfinite(low) and low > tol and (c - b) >= min_abs)
        floor = f", Δ ≥ {min_abs:g}" if min_abs else ""
        return Check(name, b, c, _pct(change), _pct(low),
                     f"CI low > +{tolerance_pct:g}%{floor}", regression and gating, gating)

    def compare(self, baseline: list[Sample], candidate: list[Sample]) -> list[Check]:
        m = self.budgets["metrics"]
        qids = sorted({s.qid for s in baseline} & {s.qid for s in candidate})
        B = lambda f: _matrix(baseline, qids, f)  # noqa: E731
        C = lambda f: _matrix(candidate, qids, f)  # noqa: E731
        ok = lambda f: (lambda s: f(s) if s.ok else None)  # noqa: E731
        checks: list[Check] = []

        lat = lambda s: s.latency_ms  # noqa: E731
        checks.append(self._ratio_check("latency_p95_ms", B(lat), C(lat), _p95,
                                        m["latency_p95_ms"]["tolerance_pct"]))
        checks.append(self._ratio_check("latency_p50_ms", B(lat), C(lat), _median, 0, gating=False))

        stages = sorted({k for s in baseline + candidate for k in s.stages_ms})
        for stage in stages:
            f = ok(lambda s, st=stage: s.stages_ms.get(st, 0.0))
            checks.append(self._ratio_check(
                f"stage_p95_ms[{stage}]", B(f), C(f), _p95,
                m["stage_p95_ms"]["tolerance_pct"], m["stage_p95_ms"]["min_abs_ms"],
                gating=stage != "server_total"))

        for name, f in (("tokens_per_request", lambda s: s.total_tokens),
                        ("llm_calls_per_request", lambda s: s.llm_calls),
                        ("llm_attempts_per_request", lambda s: s.llm_attempts)):
            checks.append(self._ratio_check(name, B(ok(f)), C(ok(f)), _mean,
                                            m[name]["tolerance_pct"], mode="rounds"))

        err_b = 1 - _mean(B(lambda s: float(s.ok)))
        err_c = 1 - _mean(C(lambda s: float(s.ok)))
        lim = m["error_rate"]["max_increase_pp"]
        checks.append(Check("error_rate_pct", err_b * 100, err_c * 100, None, None,
                            f"Δ ≤ +{lim:g} pp", (err_c - err_b) * 100 > lim))
        acc_b = _mean(B(lambda s: float(s.correct)))
        acc_c = _mean(C(lambda s: float(s.correct)))
        lim = m["accuracy"]["max_drop_pp"]
        checks.append(Check("accuracy_pct", acc_b * 100, acc_c * 100, None, None,
                            f"drop ≤ {lim:g} pp", (acc_b - acc_c) * 100 > lim))
        return checks


def _median(x: np.ndarray) -> float:
    x = x[~np.isnan(x)]
    return float(np.median(x)) if x.size else float("nan")


def _pct(x: float) -> float | None:
    return None if x is None or not np.isfinite(x) else round(x * 100, 2)


def verdict(checks: list[Check]) -> bool:
    """True when the candidate is a regression."""
    return any(c.regression for c in checks)


def checks_to_dicts(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]
