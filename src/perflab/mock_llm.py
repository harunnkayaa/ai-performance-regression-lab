"""A deterministic, OpenAI-compatible mock LLM.

    uvicorn perflab.mock_llm:app --port 18300

It reads the context blocks and the question from the prompt, picks the block
that overlaps the question most, and returns its factual sentence as a JSON
answer. Latency follows a simple serving model:

    latency = base + prompt_tokens * prefill + completion_tokens * decode,

multiplied by log-normal jitter, so prompt length and output length both cost
time, as with a real model. Some answers are wrapped in markdown code fences
(real models do this), and a small fraction of calls fail with HTTP 503.

Environment variables (defaults in brackets):
  MOCK_LLM_BASE_MS [15], MOCK_LLM_PREFILL_MS [0.03] per prompt token,
  MOCK_LLM_DECODE_MS [1.0] per completion token, MOCK_LLM_JITTER [0.08] (sigma),
  MOCK_LLM_ERROR_RATE [0.01], MOCK_LLM_FENCE_RATE [0.10], MOCK_LLM_SEED [1].
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
import zlib

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .tokens import count_message_tokens, count_tokens

BASE_MS = float(os.environ.get("MOCK_LLM_BASE_MS", 15))
PREFILL_MS = float(os.environ.get("MOCK_LLM_PREFILL_MS", 0.03))
DECODE_MS = float(os.environ.get("MOCK_LLM_DECODE_MS", 1.0))
JITTER = float(os.environ.get("MOCK_LLM_JITTER", 0.08))
ERROR_RATE = float(os.environ.get("MOCK_LLM_ERROR_RATE", 0.01))
FENCE_RATE = float(os.environ.get("MOCK_LLM_FENCE_RATE", 0.10))
_rng = random.Random(int(os.environ.get("MOCK_LLM_SEED", 1)))

_BLOCK_RE = re.compile(r"^\[(\d+)\] \(([^)]+)\) (.+)$", re.MULTILINE)
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_EXPLANATION = (
    "Bu bilgi bağlamda verilen politika belgesinden doğrudan alınmıştır ve belgede açıkça "
    "belirtilmiştir. Uygulamada istisnalar olabileceğinden ayrıntılar için ilgili birimle "
    "iletişime geçilmesi önerilir. Politika düzenli aralıklarla gözden geçirilmektedir ve "
    "güncel sürüm iç portalda yayımlanmaktadır. Yanıt yalnızca sağlanan bağlama dayanmaktadır."
).split()

stats = {"calls": 0, "errors": 0, "prompt_tokens": 0, "completion_tokens": 0}
app = FastAPI(title="mock-llm")


def _words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.replace("İ", "i").lower()) if len(w) > 1}


def _stable_hash(text: str) -> int:
    return zlib.crc32(text.encode())


def generate(messages: list[dict]) -> str:
    """Deterministic answer for a prompt (same prompt -> same output)."""
    user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    question = user.rsplit("Soru:", 1)[-1].strip()
    blocks = _BLOCK_RE.findall(user)
    if not blocks:
        body = {"answer": "Bağlamda bu soruya yanıt bulunamadı.", "source": None, "explanation": ""}
    else:
        q = _words(question)
        # Candidate sentences: every sentence with a number, title sentences skipped.
        # Pick the one sharing the most words with the question; on a tie, the one
        # with the fewest extra words ("Ege Tablet" vs "Ege Tablet Plus").
        candidates = []
        for rank, (_, doc_id, text) in enumerate(blocks):
            sentences = re.split(r"(?<=[.!?])\s+", text)
            facts = [s for s in sentences[1:] if any(ch.isdigit() for ch in s)] or sentences[:1]
            candidates += [(len(q & _words(s)), -len(_words(s) - q), -rank, s, doc_id) for s in facts]
        *_, fact, doc_id = max(candidates)
        h = _stable_hash(question)
        n_words = 8 + h % 30  # answer length varies per question, but not per call
        explanation = " ".join((_EXPLANATION * 2)[:n_words])
        body = {"answer": fact, "source": doc_id, "explanation": explanation}
    content = json.dumps(body, ensure_ascii=False)
    if (_stable_hash(question + "#fence") % 1000) < FENCE_RATE * 1000:
        content = f"```json\n{content}\n```"
    return content


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/stats")
async def get_stats():
    return stats


@app.post("/stats/reset")
async def reset_stats():
    for k in stats:
        stats[k] = 0
    return stats


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    payload = await request.json()
    messages = payload.get("messages", [])
    prompt_tokens = count_message_tokens(messages)
    if _rng.random() < ERROR_RATE:
        stats["errors"] += 1
        await asyncio.sleep(BASE_MS / 1000)
        return JSONResponse({"error": {"message": "overloaded", "type": "server_error"}}, status_code=503)
    content = generate(messages)
    completion_tokens = count_tokens(content)
    latency_ms = BASE_MS + prompt_tokens * PREFILL_MS + completion_tokens * DECODE_MS
    latency_ms *= _rng.lognormvariate(0, JITTER)
    await asyncio.sleep(latency_ms / 1000)
    stats["calls"] += 1
    stats["prompt_tokens"] += prompt_tokens
    stats["completion_tokens"] += completion_tokens
    return {
        "id": f"chatcmpl-{stats['calls']}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": payload.get("model", "mock-llm"),
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
    }
