"""Closed-loop load generator: N concurrent workers send the question set once."""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

import httpx


@dataclass
class Sample:
    qid: str
    round: int
    ok: bool
    correct: bool
    latency_ms: float  # measured by the client, end to end
    stages_ms: dict[str, float] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0
    llm_attempts: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class BlockResult:
    samples: list[Sample]
    wall_s: float

    @property
    def throughput_rps(self) -> float:
        return len(self.samples) / self.wall_s if self.wall_s else 0.0


async def run_block(base_url: str, questions: list[dict], concurrency: int,
                    round_no: int = 0, seed: int = 0, timeout_s: float = 60.0) -> BlockResult:
    order = list(questions)
    random.Random(seed).shuffle(order)
    queue: asyncio.Queue[dict] = asyncio.Queue()
    for q in order:
        queue.put_nowait(q)
    samples: list[Sample] = []
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)

    async with httpx.AsyncClient(base_url=base_url, timeout=timeout_s, limits=limits) as client:
        async def worker() -> None:
            while True:
                try:
                    q = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                start = time.perf_counter()
                try:
                    resp = await client.post("/ask", json={"question": q["question"], "id": q["id"]})
                    latency = (time.perf_counter() - start) * 1000
                    ok = resp.status_code == 200
                    body = resp.json() if ok else {}
                except httpx.HTTPError:
                    latency, ok, body = (time.perf_counter() - start) * 1000, False, {}
                usage = body.get("usage", {})
                samples.append(Sample(
                    qid=q["id"], round=round_no, ok=ok,
                    correct=ok and q["expected"] in body.get("answer", ""),
                    latency_ms=latency,
                    stages_ms={k: v for k, v in body.get("timings_ms", {}).items()},
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    llm_calls=usage.get("llm_calls", 0),
                    llm_attempts=usage.get("llm_attempts", 0),
                ))

        start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        wall = time.perf_counter() - start
    return BlockResult(samples, wall)
