PY ?= .venv/bin/python
SCENARIO ?= duplicate_llm_call

.PHONY: venv data test bench bench-scenario experiments report obs-up obs-down demo scenarios

venv:
	python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"

data:            ## regenerate data/documents.jsonl and data/questions.jsonl
	$(PY) data/generate.py

test:            ## unit, functional-parity and gate tests
	$(PY) -m pytest

scenarios:       ## list the six injectable regressions
	$(PY) -m perflab.bench scenarios

bench:           ## baseline vs. unchanged candidate (should pass)
	$(PY) -m perflab.bench compare

bench-scenario:  ## baseline vs. candidate with SCENARIO injected (should fail)
	$(PY) -m perflab.bench compare --candidate-regressions $(SCENARIO) \
		--json results/$(SCENARIO).json --md results/$(SCENARIO).md

experiments:     ## all repeated experiments (~50 min on a laptop; keep the machine idle)
	$(PY) experiments/run_experiments.py all

report:          ## results/RESULTS.md + charts from the stored experiment runs
	$(PY) experiments/report.py

obs-up:          ## Jaeger :16686, Prometheus :9095, Grafana :3300
	docker compose -f observability/docker-compose.yml up -d

obs-down:
	docker compose -f observability/docker-compose.yml down

demo:            ## live baseline (:8090) vs. SCENARIO candidate (:8091) under Locust load
	SCENARIO=$(SCENARIO) PY=$(PY) bash scripts/demo.sh
