"""Tracing (OpenTelemetry), metrics (Prometheus) and per-request stage timing.

Three telemetry configurations exist, so that the cost of observability itself
can be measured:

* ``PERFLAB_TELEMETRY=off``  - no tracer, no metrics. Only the per-request
  stage timer runs (the benchmark needs it; it costs a few ``perf_counter``
  calls).
* ``PERFLAB_TELEMETRY=on``   - the production setup: spans go through a
  ``BatchSpanProcessor`` (background thread, batched OTLP/HTTP export) and
  Prometheus histograms/counters are updated.
* ``on`` + regression ``debug_telemetry`` - spans go through a
  ``SimpleSpanProcessor``, which exports each span synchronously, inside the
  request, one HTTP call per span; spans also carry the full prompt and every
  retrieved chunk. A configuration that is easy to ship by accident after a
  debugging session.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from prometheus_client import CollectorRegistry, Counter, Histogram

from .config import Settings

_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1, 2, 5)
_STAGE_BUCKETS = (0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1, 2)


@dataclass
class RequestStats:
    """Everything the benchmark needs to know about one request."""

    stages_s: dict[str, float] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0  # completed (billed) model calls
    llm_attempts: int = 0  # HTTP requests sent to the model, failures included

    def add_stage(self, name: str, seconds: float) -> None:
        self.stages_s[name] = self.stages_s.get(name, 0.0) + seconds

    def server_timing_header(self, total_s: float) -> str:
        parts = [f"{k};dur={v * 1000:.3f}" for k, v in self.stages_s.items()]
        parts.append(f"total;dur={total_s * 1000:.3f}")
        return ", ".join(parts)


class Metrics:
    def __init__(self, version: str):
        self.registry = CollectorRegistry()
        self.version = version
        self.request_duration = Histogram(
            "perflab_request_duration_seconds", "End-to-end /ask handling time",
            ["version"], buckets=_LATENCY_BUCKETS, registry=self.registry)
        self.stage_duration = Histogram(
            "perflab_stage_duration_seconds", "Duration of one pipeline stage",
            ["version", "stage"], buckets=_STAGE_BUCKETS, registry=self.registry)
        self.tokens = Counter(
            "perflab_llm_tokens", "Tokens billed by the model", ["version", "kind"],
            registry=self.registry)
        self.llm_requests = Counter(
            "perflab_llm_requests", "HTTP requests sent to the model", ["version", "outcome"],
            registry=self.registry)
        self.requests = Counter(
            "perflab_requests", "Handled /ask requests", ["version", "status"],
            registry=self.registry)

    def observe_request(self, stats: RequestStats, total_s: float, status: str) -> None:
        v = self.version
        self.requests.labels(v, status).inc()
        self.request_duration.labels(v).observe(total_s)
        for name, seconds in stats.stages_s.items():
            self.stage_duration.labels(v, name).observe(seconds)
        self.tokens.labels(v, "prompt").inc(stats.prompt_tokens)
        self.tokens.labels(v, "completion").inc(stats.completion_tokens)


class Telemetry:
    def __init__(self, settings: Settings, service_name: str = "rag-service"):
        self.enabled = settings.telemetry == "on"
        self.debug = self.enabled and settings.has("debug_telemetry")
        self.provider: TracerProvider | None = None
        self.metrics: Metrics | None = None
        if not self.enabled:
            self.tracer: trace.Tracer = trace.NoOpTracer()
            return
        self.provider = TracerProvider(resource=Resource.create({
            "service.name": service_name,
            "service.version": settings.version,
        }))
        exporter = OTLPSpanExporter(endpoint=settings.otlp_endpoint.rstrip("/") + "/v1/traces",
                                    timeout=5)
        processor = SimpleSpanProcessor(exporter) if self.debug else BatchSpanProcessor(exporter)
        self.provider.add_span_processor(processor)
        self.tracer = self.provider.get_tracer("perflab")
        self.metrics = Metrics(settings.version)

    @contextmanager
    def stage(self, name: str, stats: RequestStats, **attributes):
        """Time one pipeline stage and wrap it in a span.

        The timer stops before the span ends, so the cost of exporting the span
        (relevant for the synchronous exporter) shows up in the request total,
        not in the stage itself.
        """
        with self.tracer.start_as_current_span(name, attributes=attributes or None) as span:
            start = time.perf_counter()
            try:
                yield span
            finally:
                stats.add_stage(name, time.perf_counter() - start)

    def shutdown(self) -> None:
        if self.provider is not None:
            self.provider.shutdown()
