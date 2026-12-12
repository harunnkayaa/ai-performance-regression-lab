"""OpenAI-compatible chat client with retry and token accounting.

Works against the bundled mock LLM and against Ollama's ``/v1`` endpoint.
Every attempt is counted in :class:`RequestStats`, so the benchmark sees
amplification (more calls, more tokens) even when the final answer is the same.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx
from opentelemetry import propagate, trace

from .config import Settings
from .telemetry import RequestStats, Telemetry

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
BACKOFF_S = 0.05


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    content: str
    prompt_tokens: int
    completion_tokens: int


class LLMClient:
    def __init__(self, settings: Settings, telemetry: Telemetry):
        self.settings = settings
        self.telemetry = telemetry
        self.blocking = settings.has("blocking_llm_client")
        limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
        self._async = httpx.AsyncClient(base_url=settings.llm_base_url,
                                        timeout=settings.llm_timeout_s, limits=limits)
        # The concurrency regression: a synchronous client used from async code.
        self._sync = httpx.Client(base_url=settings.llm_base_url,
                                  timeout=settings.llm_timeout_s, limits=limits) if self.blocking else None

    async def aclose(self) -> None:
        await self._async.aclose()
        if self._sync is not None:
            self._sync.close()

    async def _post(self, payload: dict, headers: dict) -> httpx.Response:
        if self._sync is not None:
            return self._sync.post("/chat/completions", json=payload, headers=headers)
        return await self._async.post("/chat/completions", json=payload, headers=headers)

    async def _sleep(self, seconds: float) -> None:
        if self._sync is not None:
            time.sleep(seconds)  # same mistake, applied consistently to backoff
        else:
            await asyncio.sleep(seconds)

    async def chat(self, messages: list[dict], stats: RequestStats, purpose: str = "answer") -> LLMResult:
        payload = {"model": self.settings.llm_model, "messages": messages,
                   "temperature": 0, "stream": False}
        tracer = self.telemetry.tracer
        last_error: Exception | None = None
        for attempt in range(self.settings.llm_max_retries + 1):
            with tracer.start_as_current_span("llm.chat", kind=trace.SpanKind.CLIENT, attributes={
                "gen_ai.request.model": self.settings.llm_model,
                "llm.purpose": purpose,
                "llm.attempt": attempt,
            }) as span:
                headers: dict[str, str] = {}
                propagate.inject(headers)
                stats.llm_attempts += 1
                try:
                    response = await self._post(payload, headers)
                except httpx.TransportError as exc:
                    last_error = exc
                    self._count("transport_error")
                    span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
                else:
                    if response.status_code in RETRYABLE_STATUS:
                        last_error = LLMError(f"HTTP {response.status_code}")
                        self._count(f"http_{response.status_code}")
                        span.set_status(trace.StatusCode.ERROR, f"HTTP {response.status_code}")
                    else:
                        response.raise_for_status()
                        data = response.json()
                        usage = data.get("usage") or {}
                        result = LLMResult(
                            content=data["choices"][0]["message"]["content"],
                            prompt_tokens=int(usage.get("prompt_tokens", 0)),
                            completion_tokens=int(usage.get("completion_tokens", 0)),
                        )
                        stats.llm_calls += 1
                        stats.prompt_tokens += result.prompt_tokens
                        stats.completion_tokens += result.completion_tokens
                        self._count("ok")
                        span.set_attribute("gen_ai.usage.input_tokens", result.prompt_tokens)
                        span.set_attribute("gen_ai.usage.output_tokens", result.completion_tokens)
                        return result
            if attempt < self.settings.llm_max_retries:
                await self._sleep(BACKOFF_S * 2 ** attempt)
        raise LLMError(f"model call failed after {self.settings.llm_max_retries + 1} attempts: {last_error}")

    def _count(self, outcome: str) -> None:
        if self.telemetry.metrics is not None:
            self.telemetry.metrics.llm_requests.labels(self.settings.version, outcome).inc()
