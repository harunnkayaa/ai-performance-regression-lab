"""End-to-end check of the CI gate on a reduced workload.

Only deterministic metrics are asserted (token and call counts), so the test
does not depend on the timing noise of the machine it runs on.
"""
from perflab.bench.compare import compare
from perflab.bench.stack import VersionSpec


def _flagged(result):
    return {c["metric"] for c in result["checks"] if c["regression"]}


def test_gate_flags_duplicate_model_call():
    result = compare(VersionSpec.from_regressions("baseline"),
                     VersionSpec.from_regressions("candidate", "duplicate_llm_call"),
                     rounds=2, concurrency=8, n_questions=40, warmup=5)
    assert result["regression"]
    assert {"tokens_per_request", "llm_calls_per_request"} <= _flagged(result)


def test_gate_cost_checks_pass_on_identical_versions():
    result = compare(VersionSpec.from_regressions("baseline"),
                     VersionSpec.from_regressions("candidate"),
                     rounds=2, concurrency=8, n_questions=40, warmup=5)
    assert not {"tokens_per_request", "llm_calls_per_request"} & _flagged(result)
