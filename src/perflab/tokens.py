"""A small, deterministic token counter.

It approximates a BPE tokenizer (one token per ~4 characters of a word, one per
punctuation mark). Absolute counts differ from any real model's tokenizer, but
the mock LLM bills with the same function, so *relative* changes between two
versions are measured exactly. With Ollama, the server's own usage numbers are
used instead.
"""
from __future__ import annotations

import math
import re

_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def count_tokens(text: str) -> int:
    total = 0
    for piece in _TOKEN_RE.findall(text):
        total += math.ceil(len(piece) / 4) if piece[0].isalnum() or piece[0] == "_" else 1
    return total


def count_message_tokens(messages: list[dict]) -> int:
    # 4 tokens of per-message framing, like chat-format models.
    return sum(4 + count_tokens(m.get("content", "")) for m in messages) + 2
