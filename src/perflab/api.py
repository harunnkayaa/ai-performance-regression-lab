"""FastAPI service: POST /ask answers a question from the knowledge base.

    uvicorn perflab.api:app --port 8090

The response carries the request's token usage and per-stage timings (also as
a standard ``Server-Timing`` header) so that the benchmark can compare versions
stage by stage without scraping a tracing back-end.
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from .config import REPO_ROOT, Settings
from .corpus import build_corpus
from .llm_client import LLMClient, LLMError
from .pipeline import RagPipeline
from .retrieval import VectorIndex
from .telemetry import RequestStats, Telemetry


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    id: str | None = None


def create_app(settings: Settings | None = None, index: VectorIndex | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    telemetry = Telemetry(settings)
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        idx = index or VectorIndex(build_corpus(settings.distractors),
                                   cache_dir=REPO_ROOT / "data" / "cache")
        llm = LLMClient(settings, telemetry)
        state["pipeline"] = RagPipeline(settings, idx, llm, telemetry)
        yield
        await llm.aclose()
        telemetry.shutdown()

    app = FastAPI(title="AI Performance Regression Lab – RAG service", lifespan=lifespan)
    if telemetry.provider is not None:
        FastAPIInstrumentor.instrument_app(app, tracer_provider=telemetry.provider,
                                           excluded_urls="healthz,metrics")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": settings.version,
                "ready": "pipeline" in state}

    @app.get("/config")
    async def config():
        return {"version": settings.version, "regressions": sorted(settings.regressions),
                "telemetry": settings.telemetry, "llm_base_url": settings.llm_base_url,
                "top_k": settings.top_k, "corpus_chunks": 200 + settings.distractors,
                "inject_latency_pct": settings.inject_latency_pct,
                "inject_prompt_pct": settings.inject_prompt_pct}

    @app.get("/metrics")
    async def metrics():
        body = generate_latest(telemetry.metrics.registry) if telemetry.metrics else b""
        return Response(body, media_type=CONTENT_TYPE_LATEST)

    @app.post("/ask")
    async def ask(req: AskRequest, response: Response):
        stats = RequestStats()
        start = time.perf_counter()
        status = "ok"
        try:
            with telemetry.tracer.start_as_current_span("rag.request", attributes={
                "app.version": settings.version, "question.id": req.id or ""}):
                result = await state["pipeline"].answer(req.question, stats)
                if settings.inject_latency_pct > 0:
                    # Sensitivity experiment: a hidden slowdown of N % of this request's time.
                    await asyncio.sleep((time.perf_counter() - start) * settings.inject_latency_pct / 100)
        except LLMError as exc:
            status = "llm_error"
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            total = time.perf_counter() - start
            if telemetry.metrics is not None:
                telemetry.metrics.observe_request(stats, total, status)
        response.headers["Server-Timing"] = stats.server_timing_header(total)
        return {
            "id": req.id,
            "answer": result.answer,
            "source": result.source,
            "retrieved": result.retrieved,
            "version": settings.version,
            "usage": {
                "prompt_tokens": stats.prompt_tokens,
                "completion_tokens": stats.completion_tokens,
                "total_tokens": stats.prompt_tokens + stats.completion_tokens,
                "llm_calls": stats.llm_calls,
                "llm_attempts": stats.llm_attempts,
            },
            "timings_ms": {**{k: v * 1000 for k, v in stats.stages_s.items()}, "server_total": total * 1000},
        }

    return app


def __getattr__(name: str):
    # ``uvicorn perflab.api:app`` builds the app lazily, from the environment.
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
