"""Runtime configuration, read from environment variables.

The same code base serves both the *baseline* and the *candidate* version. A
candidate differs only through ``PERFLAB_REGRESSIONS`` (a comma separated list
of the scenarios below) or through the two synthetic knobs used for the
sensitivity experiment. Nothing here changes what the service answers: every
scenario is functionally equivalent to the baseline (see tests/test_functional.py).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("PERFLAB_DATA_DIR", REPO_ROOT / "data"))

# Six controlled regressions, each a realistic bug that keeps answers correct.
SCENARIOS: dict[str, str] = {
    "duplicate_llm_call": "Unnecessary model call: the answer is generated twice "
    "(one call is only used for a debug log line).",
    "prompt_bloat": "Prompt bloat: a verbose system prompt with few-shot examples "
    "that do not change the answer.",
    "slow_retrieval": "Retrieval regression: the cached, pre-normalised embedding matrix "
    "was dropped; every search re-normalises the whole corpus in float64.",
    "blocking_llm_client": "Concurrency regression: a synchronous HTTP client is called "
    "from the async request handler and blocks the event loop.",
    "strict_json_retry": "Retry amplification: a strict JSON parser rejects fenced JSON "
    "and re-asks the model up to two more times before falling back.",
    "debug_telemetry": "Telemetry overhead: spans are exported synchronously, one HTTP "
    "request per span, and carry the full prompt and every retrieved chunk.",
}


def _flag_list(value: str) -> frozenset[str]:
    items = frozenset(v.strip() for v in value.split(",") if v.strip())
    unknown = items - SCENARIOS.keys()
    if unknown:
        raise ValueError(f"unknown regression scenario(s): {sorted(unknown)}; "
                         f"choose from {sorted(SCENARIOS)}")
    return items


@dataclass(frozen=True)
class Settings:
    version: str = "baseline"
    regressions: frozenset[str] = field(default_factory=frozenset)
    telemetry: str = "on"  # "on" | "off"
    otlp_endpoint: str = "http://127.0.0.1:4318"
    llm_base_url: str = "http://127.0.0.1:18300/v1"
    llm_model: str = "mock-llm"
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 2  # transient errors only (429 / 5xx / connection)
    top_k: int = 4
    distractors: int = 19_800
    inject_latency_pct: float = 0.0  # sensitivity experiment: extra latency, % of request time
    inject_prompt_pct: float = 0.0  # sensitivity experiment: extra prompt tokens, % of prompt

    def has(self, scenario: str) -> bool:
        return scenario in self.regressions

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        telemetry = env("PERFLAB_TELEMETRY", "on")
        if telemetry not in ("on", "off"):
            raise ValueError("PERFLAB_TELEMETRY must be 'on' or 'off'")
        return cls(
            version=env("PERFLAB_VERSION", "baseline"),
            regressions=_flag_list(env("PERFLAB_REGRESSIONS", "")),
            telemetry=telemetry,
            otlp_endpoint=env("PERFLAB_OTLP_ENDPOINT", cls.otlp_endpoint),
            llm_base_url=env("PERFLAB_LLM_BASE_URL", cls.llm_base_url),
            llm_model=env("PERFLAB_LLM_MODEL", cls.llm_model),
            llm_timeout_s=float(env("PERFLAB_LLM_TIMEOUT_S", cls.llm_timeout_s)),
            llm_max_retries=int(env("PERFLAB_LLM_MAX_RETRIES", cls.llm_max_retries)),
            top_k=int(env("PERFLAB_TOP_K", cls.top_k)),
            distractors=int(env("PERFLAB_DISTRACTORS", cls.distractors)),
            inject_latency_pct=float(env("PERFLAB_INJECT_LATENCY_PCT", 0)),
            inject_prompt_pct=float(env("PERFLAB_INJECT_PROMPT_PCT", 0)),
        )
