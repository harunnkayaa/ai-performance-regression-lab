import numpy as np

from perflab.bench.detector import Detector, verdict
from perflab.bench.load import Sample


def make(n=200, rounds=2, latency=150.0, jitter=0.08, tokens=None, calls=1, seed=0,
         stage_ms=None, slow_share=0.0, slow_factor=1.0):
    rng = np.random.default_rng(seed)
    samples = []
    for r in range(rounds):
        for q in range(n):
            slow = q < int(n * slow_share)
            lat = latency * (1 + q % 7 / 10) * rng.lognormal(0, jitter) * (slow_factor if slow else 1)
            t = tokens(q) if tokens else 500 + q % 50
            stages = {"generate": lat * 0.95, "retrieve": (stage_ms or 0.4) * rng.lognormal(0, 0.3)}
            samples.append(Sample(qid=f"q{q:03d}", round=r, ok=True, correct=True, latency_ms=lat,
                                  stages_ms=stages, prompt_tokens=t, completion_tokens=0,
                                  llm_calls=calls * (3 if slow else 1), llm_attempts=calls * (3 if slow else 1)))
    return samples


def flagged(checks):
    return {c.metric for c in checks if c.regression}


def test_identical_distributions_do_not_alarm():
    checks = Detector().compare(make(seed=1), make(seed=2))
    assert not verdict(checks), flagged(checks)


def test_thirty_percent_latency_increase_is_detected():
    checks = Detector().compare(make(seed=1), make(seed=2, latency=195.0))
    assert "latency_p95_ms" in flagged(checks)


def test_token_increase_in_few_questions_is_detected():
    base = make(seed=1)
    cand = make(seed=2, tokens=lambda q: (500 + q % 50) * (3 if q < 10 else 1))  # +10 % overall
    assert "tokens_per_request" in flagged(Detector().compare(base, cand))


def test_sub_millisecond_stage_jitter_is_ignored():
    base = make(seed=1, stage_ms=0.3)
    cand = make(seed=2, stage_ms=0.6)  # +100 %, but only 0.3 ms
    assert "stage_p95_ms[retrieve]" not in flagged(Detector().compare(base, cand))


def test_slow_stage_hidden_in_end_to_end_noise_is_detected():
    base = make(seed=1, stage_ms=1.0)
    cand = make(seed=2, stage_ms=8.0)
    assert "stage_p95_ms[retrieve]" in flagged(Detector().compare(base, cand))


def test_unstable_host_makes_the_result_inconclusive():
    from perflab.bench.detector import stability
    assert stability({"a": [54.0, 53.5], "b": [54.2, 54.0]})["stable"]
    assert not stability({"a": [54.0, 41.0], "b": [54.2, 54.0]})["stable"]
