# Performance waivers

A waiver is how a change says: *"this metric gets worse on purpose, by at most
this much, for this reason, until this date."* Without one, a broken relative
budget is **WARN** and blocks the merge. With one, it is accepted, but only
within the stated bound.

A waiver applies **only to the change that adds it.** CI passes the waiver
files that the pull request adds or modifies (`git diff base..HEAD -- perf-waivers/`),
not every file in this folder. A waiver merged last month cannot quietly cover
an unrelated regression today. The comparison against the last release
(the "boiling frog" check) applies every waiver added since that release, until
it expires; cutting a new release re-baselines and retires them.

## Format

File name = `<id>.json`. Unknown fields are rejected, so a typo cannot widen a waiver.

```json
{
  "id": "rerank-step",
  "reason": "Cross-encoder rerank: +30 % P95 accepted for better answers on ambiguous questions.",
  "created": "2026-12-13",
  "expires": "2027-02-28",
  "ticket": "PERF-42",
  "accept": {
    "latency_p95_ms": {"max_change_pct": 30},
    "stage_p95_ms[rerank]": {"max_change_pct": 400}
  },
  "requires_quality_gain_pp": 2.0
}
```

| Field | Meaning |
|---|---|
| `accept` | Metric → largest accepted relative change. Only latency, a stage's P95, tokens, model calls and attempts can be waived. |
| `requires_quality_gain_pp` | Optional. The waiver applies only if the quality metric (`accuracy_pct`) improved by at least this many percentage points. A trade-off justified by better answers does not apply without them. |
| `expires` | At most 90 days after `created` (`perf-policy.json`). |
| `reason` | At least 20 characters. The reviewer approves this sentence. |

## What a waiver can never do

- Lift an **SLO** (`perf-policy.json`: P95 ≤ 400 ms, ≤ 1000 tokens and ≤ 1.5 model
  calls per request, error rate ≤ 1 %, accuracy ≥ 95 %). Those are FAIL.
- Accept a higher **error rate** or a **lower accuracy**. Those are FAIL.
- Cover more than it states: if a waived metric is confidently worse than its
  bound (the CI lower bound is above `max_change_pct`), the result is **FAIL**.
  That is the case "accepted trade-off + an unrelated bug on top".

## Who approves

`.github/CODEOWNERS` owns this folder. With branch protection *Require review
from Code Owners*, a waiver cannot merge without an owner's approval, and GitHub
does not allow a pull request's author to approve it. The git history of this
folder is the audit log: who accepted what, why, and for how long.

Check the files locally:

```bash
perflab waivers
```
