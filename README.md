# AI Performance Regression Lab

**Detecting latency and cost regressions in an LLM application before they reach production.**

🇹🇷 [Türkçe README](README.tr.md)

> A new version of an LLM app still answers every question correctly. All functional tests pass.
> But it is now twice as slow, or it sends 50 % more tokens per request. Who notices, and when?

This repo builds a small RAG service, a second version with **six realistic performance bugs that do not change a single answer**, and a **statistical regression gate** that has to catch them, without raising false alarms, before the change can be merged.

![what each regression does](results/chart_scenarios.png)

## The problem in one test

`tests/test_functional.py` sends all 200 benchmark questions to the baseline and to each of the six regressed versions and checks that the answers and cited sources are identical. **All six pass.** A conventional test suite would ship every one of them.

| Injected regression | The bug (one small code change) | What a functional test sees |
|---|---|---|
| `duplicate_llm_call` | The answer is generated twice; the second call only feeds a debug log line | same answer |
| `prompt_bloat` | Verbose system prompt with few-shot examples that change nothing | same answer |
| `slow_retrieval` | The cached, pre-normalised embedding matrix was dropped; each search re-normalises 20k vectors in float64 | same answer |
| `blocking_llm_client` | A synchronous HTTP client is called inside an `async` handler and blocks the event loop | same answer |
| `strict_json_retry` | A strict JSON parser rejects fenced JSON (```` ```json ````) and re-asks the model twice before falling back | same answer |
| `debug_telemetry` | Spans are exported synchronously (one HTTP call per span) and carry the full prompt | same answer |

All six are switched on with one environment variable (`PERFLAB_REGRESSIONS=...`) and live in normal code paths: [`pipeline.py`](src/perflab/pipeline.py), [`llm_client.py`](src/perflab/llm_client.py), [`retrieval.py`](src/perflab/retrieval.py), [`telemetry.py`](src/perflab/telemetry.py).

## Results

Measured on a MacBook (Apple Silicon, 16 GB). The services, the mock LLM and the load generator share the laptop. Full tables: [`results/RESULTS.md`](results/RESULTS.md); every per-request sample is in [`results/raw/`](results/raw/).

| Criterion (target set before measuring) | Result |
|---|---|
| Catch ≥ 5 of 6 regressions | **6 / 6**, each in every valid run (5 runs per scenario) |
| False alarms on an unchanged version: ≤ 1 in 20 runs | **0 / 20** (P95 noise between identical versions: −6.0 % … +3.0 %) |
| Detect P95 latency increases ≥ 20 % | **7 / 7** runs whose measured P95 increase was ≥ 20 % (smallest caught: +15.1 %; largest missed: +18.3 %; +10 % is never caught: 0/5) |
| Detect token increases ≥ 15 % | **10 / 10** runs with ≥ 15 % more tokens; even +8 % is caught in 5/5 runs (+3.3 %: 0/5) |
| Telemetry overhead < 10 % | **+0.5 % P95** with 8 clients, +2.6 % with 1 client (within noise); median server time outside the model call: 1.86 → 1.74 ms (8 clients), 3.05 → 3.20 ms (1 client) |
| CI stops the pipeline on a failed benchmark | ✅ FAIL (exit 1) and unwaived WARN (exit 4) fail the job; the packaging job depends on it |
| Reproducible commands | ✅ `make experiments` and `make report` |

| Scenario | Detected (8 clients) | P95 latency | Tokens / request | Model calls / request | Detected with 1 client |
|---|---:|---:|---:|---:|---:|
| `duplicate_llm_call` | 5/5 | +94.9 % | +100 % | +100 % | yes |
| `prompt_bloat` | 5/5 | +4.7 % | **+49.7 %** | 0 | yes |
| `slow_retrieval` | 4/4 (+1 inconclusive) | +198 % | 0 | 0 | yes, **only via the retrieval-stage check** |
| `blocking_llm_client` | 5/5 | **+949 %** | 0 | 0 | **no** (−2.7 %) |
| `strict_json_retry` | 5/5 | +34 % | +9.9 % | +10 % | yes |
| `debug_telemetry` | 5/5 | +31 % | 0 | 0 | no (+10.8 %) |

### What the numbers say

1. **Concurrency bugs are invisible to a sequential benchmark.** The blocking HTTP client adds *nothing* with one client (−2.7 %). With 8 concurrent clients, throughput fell from about 54 to 7 requests/s and P95 grew ten-fold. A benchmark that only measures single requests would have approved it.
2. **End-to-end latency hides stage regressions.** With one client, a 15× slower retrieval step moved end-to-end P95 by only +14.6 %. That is not enough for the end-to-end check, because a 150 ms model call dominates the total. The per-stage check (retrieval P95, from the `Server-Timing` header) caught it. Under load, the same bug blocks the event loop, so it slows down every other request too (+198 %).
3. **Cost regressions need their own budget.** Prompt bloat added +49.7 % tokens but only +4.7 % latency, because prefill is cheap compared with decoding. A latency-only gate lets it through; the token budget fails it.
4. **Averages can hide a tail.** The strict JSON retry hits only 5 % of the questions, and those requests take three times as long. P95 sits right on the edge of that tail, so the latency check is unstable there. The model-call and token counts are exact and caught it every time.
5. **One run is not a measurement.** Before the repeated experiments, a single noisy run had already missed `debug_telemetry`. While the laptop drifted into sleep during a later experiment, single runs produced +55 % and −43 % "changes" out of nothing. The gate now refuses to decide on such data (see *Measurement validity* below).
6. **Where the gate's limits are.** With two rounds of 200 questions on this laptop, the latency check catches P95 increases from about +15 % upward and never catches +10 % ([sensitivity chart](results/chart_sensitivity.png)). Token counts are measured exactly, so +8 % is already caught every time. The noise floor sits on the latency side: anything below ~15 % needs more rounds or a quieter machine.
7. **Production telemetry is cheap; debug telemetry is not.** Batched OpenTelemetry export plus Prometheus metrics cost nothing measurable (+0.5 % P95). The same spans exported synchronously, with the prompt attached, cost +31 % P95 under load. The difference is one line: `SimpleSpanProcessor` instead of `BatchSpanProcessor`.

## How the gate decides

```mermaid
flowchart LR
    Q[200 Turkish questions] --> L[closed-loop load generator<br/>8 concurrent clients]
    L -->|A B / B A blocks| A[baseline service]
    L -->|A B / B A blocks| B[candidate service]
    A & B --> M[mock LLM<br/>OpenAI-compatible]
    A & B -. OTLP .-> T[(Jaeger / OTLP sink)]
    A & B -. /metrics .-> P[(Prometheus → Grafana)]
    A & B -->|per request: latency, Server-Timing stages, tokens, model calls| D[detector<br/>paired bootstrap + budgets]
    D -->|what changed, how sure| POL{policy<br/>SLOs · guardrails · waivers}
    W[(perf-waivers/*.json<br/>added by this change)] --> POL
    POL -->|PASS| OK[exit 0]
    POL -->|WARN: budget broken, no waiver| WARN[exit 4: merge blocked]
    POL -->|FAIL: SLO, guardrail or waiver bound broken| FAIL[exit 1: pipeline stops]
    POL -->|host unstable| INC[exit 3: re-run]
```

- **Paired, interleaved measurement.** Both versions answer the same 200 questions. Blocks alternate A B / B A, so slow drift on the machine hits both versions equally. Both versions call the same mock LLM process, so the "provider" is held constant.
- **"Worse by more than the budget, with 99 % confidence".** A metric fails only when the one-sided 99 % lower bound of its relative change exceeds the budget ([`perf-budgets.json`](perf-budgets.json)). A point estimate above the budget is not enough.
- **Two resampling schemes.** Latency is resampled *by question*. This is conservative: with two rounds, the timing noise of a single question cannot be estimated on its own. Token and model-call counts are *counted*, not timed. Here the question set is treated as the fixed workload, and only rounds are resampled. A +10 % token increase that comes entirely from 5 % of the questions is then a +10 % increase of the bill, not "possibly noise". This change is what made `strict_json_retry` detectable.
- **Stage-level budgets with absolute floors.** Each pipeline stage (`embed`, `retrieve`, `build_prompt`, `generate`, `parse`) has its own P95 check. A floor of 2 ms keeps sub-millisecond jitter from being reported as "+66 %".
- **Measurement validity.** If one version's own blocks disagree on throughput by more than 10 %, the host was disturbed: other load, thermal throttling, or sleep. The result is then **INCONCLUSIVE** (exit 3) instead of pass or fail. CI re-runs up to three times; a result that stays inconclusive still blocks the pipeline. In the 20 clean A/A runs, the largest such spread was ~7 %. All runs disturbed by sleep were caught by this check.

| Budget (local) | Value | CI ([`perf-budgets.ci.json`](perf-budgets.ci.json)) |
|---|---|---|
| End-to-end P95 latency | lower bound > +10 % | > +25 % (shared runners are noisy) |
| Stage P95 | lower bound > +25 % and ≥ 2 ms | > +50 % and ≥ 5 ms |
| Tokens per request | lower bound > +5 % | same (counts do not depend on timing) |
| Model calls per request | lower bound > +5 % | same |
| Error rate / accuracy | +2 pp / −2 pp | same |
| Block throughput spread | ≤ 10 % | ≤ 20 % |

### From measurement to decision: PASS / WARN / FAIL

Not every slowdown is a bug. A reranker that makes answers better may be worth +30 % P95; a blocked event loop never is. The detector only says *what changed and how sure we are*. [`policy.py`](src/perflab/bench/policy.py) decides *whether that is acceptable*, using [`perf-policy.json`](perf-policy.json):

| Rule | Example | Result | Can a waiver accept it? |
|---|---|---|---|
| **SLO**: absolute limit on the candidate | P95 ≤ 400 ms, ≤ 1000 tokens and ≤ 1.5 model calls per request, error rate ≤ 1 %, accuracy ≥ 95 % | FAIL | never |
| **Guardrail**: errors up or accuracy down | error rate +2 pp, accuracy −2 pp | FAIL | never |
| **Budget**: a relative check from the table above | P95 lower bound > +10 % | WARN (blocks the merge) | yes, up to a stated bound |
| **Waiver bound exceeded** | waiver accepts +30 % P95, the lower bound is +55 % | FAIL | no: that is the accepted trade-off *plus* something else |

A **waiver** is a JSON file in [`perf-waivers/`](perf-waivers/README.md) that ships with the change. It names the metrics and the largest change it accepts, a reason, an expiry (at most 90 days), and optionally a quality gain that must be measured for it to apply. Unknown fields are rejected, so a typo cannot widen it. CI applies only the waivers that the change itself adds (`git diff base..HEAD -- perf-waivers/`), so a waiver merged last month cannot cover an unrelated regression today. [`CODEOWNERS`](.github/CODEOWNERS) owns the folder: with branch protection, the author cannot approve their own trade-off, and the folder's git history is the audit log. There is no composite score: every finding names one metric, one number and one rule.

On an unstable host the timing checks are not trusted (INCONCLUSIVE), but counted metrics still are: a token SLO breach is FAIL even on a noisy runner.

Re-deciding the stored scenario runs under this policy, without waivers: the three regressions that break an absolute limit are **FAIL** (duplicate call: 1171 tokens and 2 model calls per request; slow retrieval: P95 ≈ 590 ms; blocking client: P95 ≈ 2 s). The three whose damage stays inside the SLOs are **WARN** (prompt bloat +50 % tokens, strict JSON retry +10 % model calls, debug telemetry +31 % P95): each could be a deliberate choice, so a reviewer has to accept it in writing or it does not merge. All 20 A/A runs are **PASS**. Because measurement and decision are separate, a stored result can be re-decided without re-running the benchmark: `perflab decide results/latest.json --waiver perf-waivers/<id>.json`.

## The system under test

- **RAG service** ([`api.py`](src/perflab/api.py)). FastAPI with one endpoint, `POST /ask`: embed → retrieve (exact cosine search over 20,000 chunks) → build prompt → generate → parse. Each response reports its token usage, its model calls and its per-stage timings, also as a standard `Server-Timing` header.
- **Mock LLM** ([`mock_llm.py`](src/perflab/mock_llm.py)). OpenAI-compatible `/v1/chat/completions`. It answers deterministically from the retrieved context. Latency is `15 ms + 0.03 ms × prompt tokens + 1 ms × completion tokens`, with log-normal jitter. 10 % of answers come wrapped in markdown fences, and 1 % of calls fail with HTTP 503. Zero API cost, and the same prompt always produces the same tokens.
- **Data.** 200 synthetic Turkish policy questions (leave days, password rotation, approval limits, return periods, …), one source document each, plus 19,800 deterministic distractor chunks. The baseline answers 199/200 correctly; the one miss is a retrieval miss and is left in on purpose.
- **Telemetry** ([`telemetry.py`](src/perflab/telemetry.py)). OpenTelemetry spans per stage (BatchSpanProcessor → OTLP/HTTP → Jaeger) and Prometheus histograms and counters, with a Grafana dashboard. `PERFLAB_TELEMETRY=off` removes both, so that their own cost can be measured.

## Quick start

```bash
make venv                     # Python ≥ 3.11
make test                     # unit, functional-parity and gate tests (~1.5 min)
make bench                    # baseline vs. unchanged candidate → PASS
make bench-scenario SCENARIO=blocking_llm_client   # → FAIL (P95 SLO), exit code 1
make bench-scenario SCENARIO=prompt_bloat          # → WARN (+50 % tokens, inside the SLO), exit code 4
```

Accept the prompt bloat with a waiver and re-decide the same run, without re-measuring:

```bash
.venv/bin/perflab decide results/prompt_bloat.json --waiver perf-waivers/<id>.json
.venv/bin/perflab waivers     # validate every file in perf-waivers/
```

Compare any two source trees, for example the main branch against your working copy:

```bash
git worktree add ../base main
.venv/bin/perflab compare --baseline-src ../base
```

Live demo with traces and dashboards (Docker):

```bash
make obs-up                                   # Jaeger :16686, Prometheus :9095, Grafana :3300
make demo SCENARIO=slow_retrieval             # baseline :8090 vs candidate :8091 under Locust load
```

With a real model instead of the mock (Ollama's OpenAI-compatible endpoint):

```bash
.venv/bin/perflab compare --llm-base-url http://localhost:11434/v1 --llm-model qwen2.5:3b \
    --candidate-regressions prompt_bloat --questions 50
```

Reproduce every number in this README (keep the laptop plugged in, awake and otherwise idle, ~50 min):

```bash
make experiments && make report
```

## CI/CD

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the tests and validates the waiver files. Then two benchmark jobs run in parallel, both through [`scripts/ci_gate.sh`](scripts/ci_gate.sh):

- **`perf-gate`** compares the pull request's base commit (checked out as a `git worktree`) with the head commit, applying the waivers the pull request adds.
- **`perf-drift`** compares the last `v*` release tag with the head commit, applying the waivers added since that release. Ten changes of +8 % each pass every per-change budget and still add up to +116 %; this job catches the sum. Cutting a new release re-baselines and retires the old waivers.

FAIL (exit 1) and WARN without a waiver (exit 4) both fail the job, and the `package` job, which depends on both, never runs. INCONCLUSIVE (exit 3) is retried up to three times. Latency budgets are wider in CI, because shared runners are noisy. Token and call budgets are not, because they do not depend on timing. Detailed latency work belongs on a controlled machine.

[`.github/workflows/regression-demo.yml`](.github/workflows/regression-demo.yml) is a manual workflow: pick one of the six scenarios and watch the gate block the `release` job.

## Limitations

- **The mock LLM measures the application, not the model.** That is deliberate: with a real model, inference time dominates latency and hides application regressions. But answer quality, real tokenizer counts and real model latency need the Ollama path.
- **Token counts come from an approximate tokenizer** shared by the app and the mock. Relative changes are exact; absolute counts are not those of any real model.
- **One laptop, one load generator.** The client, the services and the mock compete for the same CPU. The numbers show orders of magnitude and detection behaviour; they are not a capacity benchmark.
- **The thresholds were chosen by me before measuring.** They are not an industry standard. The 10 % stability limit was added after seeing the sleep-disturbed runs and checked against the 20 clean A/A runs. That makes it a post-hoc choice, and it is labelled as one.

## Roadmap: from "regression detected" to "regression accepted?"

Done: **measurement and policy are separate** (PASS / WARN / FAIL, SLOs, guardrails, scoped waivers, comparison with the last release; see [above](#from-measurement-to-decision-pass--warn--fail)). Next:

- **Quality metrics** that are real even with a mock: retrieval recall@k, citation accuracy, format validity. Answer accuracy is tested with a paired McNemar test, and its minimum detectable effect is reported (≈ 4–5 pp at 200 questions). Real answer quality is checked by a nightly Ollama run.
- **Three more scenarios:** an intentional quality/latency trade-off (WARN → PASS with a waiver), the same trade-off with a hidden bug (FAIL despite the waiver), and a faster but less accurate change (FAIL).

## Repository layout

```
src/perflab/            service, mock LLM, telemetry, regression scenarios
src/perflab/bench/      load generator, process orchestration, detector, policy, CLI
perf-budgets*.json      relative budgets (WARN when broken)
perf-policy.json        SLOs and guardrails (FAIL when broken, never waivable)
perf-waivers/           reviewed, expiring acceptances of a budget breach
scripts/ci_gate.sh      the CI benchmark step (base or release vs. this commit)
experiments/            repeated experiments and the report generator
results/                RESULTS.md, charts, every run (experiments/*.jsonl, raw/*.json.gz)
observability/          docker-compose for Jaeger, Prometheus, Grafana (+ dashboard)
load/locustfile.py      load profile for the live demo
tests/                  unit, functional-parity, detector and gate tests
```

## License

MIT
