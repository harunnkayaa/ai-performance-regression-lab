"""The decision layer: SLOs, guardrails, budgets and scoped waivers."""
import json
from datetime import date

import pytest

from perflab.bench import cli
from perflab.bench.policy import (FAIL, INCONCLUSIVE, PASS, WAIVED, WARN, PolicyError, decide,
                                  load_waiver)

TODAY = date(2026, 12, 13)
STABLE = {"stable": True, "block_throughput_spread_pct": {}, "limit_pct": 10}
UNSTABLE = {"stable": False, "block_throughput_spread_pct": {}, "limit_pct": 10}


def check(metric, baseline, candidate, change=None, low=None, regression=False, gating=True):
    return {"metric": metric, "baseline": baseline, "candidate": candidate, "change_pct": change,
            "ci_low_pct": low, "threshold": "CI low > +10%", "regression": regression,
            "gating": gating}


def measurement(latency=(190, 195, 2.6, -1.0, False), tokens=(585, 585, 0.0, 0.0, False),
                calls=(1.0, 1.0, 0.0, 0.0, False), accuracy=(99.5, 99.5), errors=(0.0, 0.0),
                accuracy_regression=False):
    return [check("latency_p95_ms", *latency),
            check("stage_p95_ms[retrieve]", 2.0, 2.1, 5.0, -3.0),
            check("tokens_per_request", *tokens),
            check("llm_calls_per_request", *calls),
            check("error_rate_pct", *errors),
            check("accuracy_pct", *accuracy, regression=accuracy_regression)]


def write_waiver(tmp_path, wid="rerank-step", **fields):
    body = {"id": wid, "reason": "Rerank step: slower, but better answers on ambiguous questions.",
            "created": "2026-12-01", "expires": "2027-02-01",
            "accept": {"latency_p95_ms": {"max_change_pct": 30}}, **fields}
    path = tmp_path / f"{wid}.json"
    path.write_text(json.dumps(body))
    return path


def levels(decision):
    return {(f["level"], f["metric"]) for f in decision["findings"]}


def test_unchanged_version_passes():
    assert decide(measurement(), STABLE, today=TODAY)["verdict"] == PASS


def test_budget_breach_without_waiver_is_warn():
    d = decide(measurement(latency=(190, 240, 26.0, 18.0, True)), STABLE, today=TODAY)
    assert d["verdict"] == WARN
    assert (WARN, "latency_p95_ms") in levels(d)


def test_waiver_within_its_bound_passes(tmp_path):
    w = load_waiver(write_waiver(tmp_path))
    d = decide(measurement(latency=(190, 240, 26.0, 18.0, True)), STABLE, waivers=[w], today=TODAY)
    assert d["verdict"] == PASS
    assert (WAIVED, "latency_p95_ms") in levels(d)


def test_regression_beyond_the_waiver_is_fail(tmp_path):
    """Accepted trade-off (+30 %) plus a bug on top: confidently +55 %."""
    w = load_waiver(write_waiver(tmp_path))
    d = decide(measurement(latency=(190, 310, 63.0, 55.0, True)), STABLE, waivers=[w], today=TODAY)
    assert d["verdict"] == FAIL
    assert any(f["rule"] == "waiver" and f["level"] == FAIL for f in d["findings"])


def test_point_estimate_above_bound_but_ci_low_inside_is_not_fail(tmp_path):
    w = load_waiver(write_waiver(tmp_path))
    d = decide(measurement(latency=(190, 252, 33.0, 24.0, True)), STABLE, waivers=[w], today=TODAY)
    assert d["verdict"] == PASS


def test_waiver_only_covers_the_metrics_it_names(tmp_path):
    w = load_waiver(write_waiver(tmp_path))
    d = decide(measurement(latency=(190, 240, 26.0, 18.0, True), tokens=(585, 700, 19.7, 18.0, True)),
               STABLE, waivers=[w], today=TODAY)
    assert d["verdict"] == WARN
    assert {(WAIVED, "latency_p95_ms"), (WARN, "tokens_per_request")} <= levels(d)


def test_slo_breach_is_fail_even_with_a_waiver(tmp_path):
    w = load_waiver(write_waiver(tmp_path, accept={"tokens_per_request": {"max_change_pct": 150}}))
    d = decide(measurement(tokens=(585, 1171, 100.0, 99.0, True)), STABLE, waivers=[w], today=TODAY)
    assert d["verdict"] == FAIL
    assert (FAIL, "tokens_per_request") in levels(d)


def test_accuracy_drop_is_fail():
    d = decide(measurement(accuracy=(99.5, 96.0), accuracy_regression=True), STABLE, today=TODAY)
    assert d["verdict"] == FAIL
    assert any(f["rule"] == "guardrail" for f in d["findings"])


def test_accuracy_below_the_floor_is_fail():
    d = decide(measurement(accuracy=(94.0, 94.0)), STABLE, today=TODAY)
    assert d["verdict"] == FAIL


def test_expired_waiver_does_not_apply(tmp_path):
    w = load_waiver(write_waiver(tmp_path))
    d = decide(measurement(latency=(190, 240, 26.0, 18.0, True)), STABLE, waivers=[w],
               today=date(2027, 3, 1))
    assert d["verdict"] == WARN
    assert not d["waivers"][0]["active"]


def test_waiver_needing_a_quality_gain_applies_only_with_it(tmp_path):
    w = load_waiver(write_waiver(tmp_path, requires_quality_gain_pp=2.0))
    slow = (190, 240, 26.0, 18.0, True)
    assert decide(measurement(latency=slow, accuracy=(96.0, 96.5)), STABLE, waivers=[w],
                  today=TODAY)["verdict"] == WARN
    assert decide(measurement(latency=slow, accuracy=(96.0, 98.5)), STABLE, waivers=[w],
                  today=TODAY)["verdict"] == PASS


def test_two_waivers_on_one_metric_compound(tmp_path):
    a = load_waiver(write_waiver(tmp_path, "a-step", accept={"latency_p95_ms": {"max_change_pct": 20}}))
    b = load_waiver(write_waiver(tmp_path, "b-step", accept={"latency_p95_ms": {"max_change_pct": 20}}))
    d = decide(measurement(latency=(190, 270, 42.0, 41.0, True)), STABLE, waivers=[a, b], today=TODAY)
    assert d["verdict"] == PASS  # 1.2 * 1.2 = +44 % accepted


def test_unstable_host_is_inconclusive_for_timing():
    d = decide(measurement(latency=(190, 240, 26.0, 18.0, True)), UNSTABLE, today=TODAY)
    assert d["verdict"] == INCONCLUSIVE


def test_counted_metrics_still_decide_on_an_unstable_host():
    d = decide(measurement(tokens=(585, 1171, 100.0, 99.0, True)), UNSTABLE, today=TODAY)
    assert d["verdict"] == FAIL


@pytest.mark.parametrize("fields, message", [
    ({"accept": {"accuracy_pct": {"max_change_pct": 5}}}, "cannot be waived"),
    ({"accept": {"error_rate_pct": {"max_change_pct": 5}}}, "cannot be waived"),
    ({"accept": {"latency_p99_ms": {"max_change_pct": 5}}}, "not a waivable metric"),
    ({"accept": {"latency_p95_ms": {"max_change_pct": -5}}}, "positive"),
    ({"accept": {}}, "at least one metric"),
    ({"expires": "2027-06-01"}, "at most 90 days"),
    ({"expires": "2026-11-01"}, "after 'created'"),
    ({"reason": "faster"}, "explain the trade-off"),
    ({"expire": "2027-01-01"}, "unknown field"),
])
def test_invalid_waivers_are_rejected(tmp_path, fields, message):
    with pytest.raises(PolicyError, match=message):
        load_waiver(write_waiver(tmp_path, **fields))


def test_waiver_id_must_match_its_file_name(tmp_path):
    path = write_waiver(tmp_path)
    path.rename(tmp_path / "other.json")
    with pytest.raises(PolicyError, match="must equal the file name"):
        load_waiver(tmp_path / "other.json")


def test_decide_command_re_decides_a_stored_result(tmp_path):
    """Same measurement, different waiver: WARN (exit 4) becomes PASS (exit 0)."""
    result = {"baseline": "baseline", "candidate": "candidate", "status": "regression",
              "stability": STABLE, "checks": measurement(latency=(190, 240, 26.0, 18.0, True))}
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result))
    args = [str(path), "--policy", "perf-policy.json", "--today", "2026-12-13"]
    assert cli.main(["decide", *args]) == 4
    assert cli.main(["decide", *args, "--waiver", str(write_waiver(tmp_path))]) == 0
    bad = write_waiver(tmp_path, "bad", accept={"accuracy_pct": {"max_change_pct": 5}})
    assert cli.main(["decide", *args, "--waiver", str(bad)]) == 2
