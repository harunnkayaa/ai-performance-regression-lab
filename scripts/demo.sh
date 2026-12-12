#!/usr/bin/env bash
# Live demo: baseline on :8090, a candidate with an injected regression on :8091,
# both traced to Jaeger and scraped by Prometheus; Locust drives load on both.
#
#   make obs-up
#   SCENARIO=slow_retrieval make demo        # Ctrl-C to stop
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
SCENARIO=${SCENARIO:-duplicate_llm_call}
DURATION=${DURATION:-120s}
USERS=${USERS:-12}
LOGS=$(mktemp -d)
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; echo "logs: $LOGS"; }
trap cleanup EXIT INT TERM

export PERFLAB_OTLP_ENDPOINT=${PERFLAB_OTLP_ENDPOINT:-http://127.0.0.1:4318}
export PERFLAB_LLM_BASE_URL=http://127.0.0.1:18300/v1

$PY -m uvicorn perflab.mock_llm:app --port 18300 --log-level warning >"$LOGS/mock-llm.log" 2>&1 & pids+=($!)
PERFLAB_VERSION=baseline $PY -m uvicorn perflab.api:app --port 8090 --log-level warning --no-access-log \
  >"$LOGS/baseline.log" 2>&1 & pids+=($!)
PERFLAB_VERSION="candidate:$SCENARIO" PERFLAB_REGRESSIONS="$SCENARIO" \
  $PY -m uvicorn perflab.api:app --port 8091 --log-level warning --no-access-log \
  >"$LOGS/candidate.log" 2>&1 & pids+=($!)

for port in 18300 8090 8091; do
  until curl -sf "http://127.0.0.1:$port/healthz" >/dev/null; do sleep 0.5; done
done
echo "baseline  http://localhost:8090   candidate ($SCENARIO)  http://localhost:8091"
echo "Grafana   http://localhost:3300   Jaeger  http://localhost:16686"

for port in 8090 8091; do
  $PY -m locust -f load/locustfile.py --host "http://127.0.0.1:$port" --headless \
    -u "$USERS" -r 4 -t "$DURATION" --only-summary >"$LOGS/locust-$port.log" 2>&1 & pids+=($!)
done
wait "${pids[@]: -2}"
tail -n 12 "$LOGS"/locust-*.log
