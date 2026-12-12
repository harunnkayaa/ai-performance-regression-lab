"""A minimal OTLP/HTTP receiver that accepts and discards traces.

The benchmark uses it so that telemetry export has a real network round trip
without requiring Jaeger to be running. ``/stats`` reports what was received.

    uvicorn perflab.otlp_sink:app --port 18303
"""
from __future__ import annotations

from fastapi import FastAPI, Request, Response

app = FastAPI(title="otlp-sink")
stats = {"exports": 0, "bytes": 0}


@app.post("/v1/traces")
async def traces(request: Request):
    body = await request.body()
    stats["exports"] += 1
    stats["bytes"] += len(body)
    return Response(b"", media_type="application/x-protobuf")


@app.get("/stats")
async def get_stats():
    return stats


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}
