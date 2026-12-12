"""The premise of the project: every regression passes the functional tests.

Each of the six candidate versions returns the same answer as the baseline for
all 200 questions, so a conventional test suite would let all of them ship.
"""
import asyncio

import httpx
import pytest

from perflab.config import SCENARIOS
from perflab.corpus import load_questions

QUESTIONS = load_questions()


async def _answers(url: str) -> dict[str, dict]:
    sem = asyncio.Semaphore(16)
    async with httpx.AsyncClient(base_url=url, timeout=60) as client:
        async def one(q):
            async with sem:
                r = await client.post("/ask", json={"question": q["question"], "id": q["id"]})
                r.raise_for_status()
                return q["id"], r.json()
        return dict(await asyncio.gather(*(one(q) for q in QUESTIONS)))


@pytest.fixture(scope="module")
def baseline_answers(all_versions_stack):
    return asyncio.run(_answers(all_versions_stack.urls["baseline"]))


def test_baseline_accuracy(baseline_answers):
    correct = sum(q["expected"] in baseline_answers[q["id"]]["answer"] for q in QUESTIONS)
    assert correct / len(QUESTIONS) >= 0.99


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_regression_is_functionally_invisible(all_versions_stack, baseline_answers, scenario):
    answers = asyncio.run(_answers(all_versions_stack.urls[scenario]))
    for q in QUESTIONS:
        assert answers[q["id"]]["answer"] == baseline_answers[q["id"]]["answer"], q["id"]
        assert answers[q["id"]]["source"] == baseline_answers[q["id"]]["source"], q["id"]


def test_response_reports_usage_and_stage_timings(baseline_answers):
    body = next(iter(baseline_answers.values()))
    assert body["usage"]["llm_calls"] >= 1 and body["usage"]["total_tokens"] > 0
    assert {"embed", "retrieve", "build_prompt", "generate", "parse", "server_total"} <= body["timings_ms"].keys()
