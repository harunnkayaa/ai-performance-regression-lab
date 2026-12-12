"""Hashing embedder and brute-force vector search.

The embedder is a signed feature-hashing model over word unigrams and character
trigrams. It needs no model download, runs in microseconds and is good enough to
retrieve the right policy document for every benchmark question (checked in
tests/test_functional.py). Vector search is exact (a matrix-vector product),
which keeps the *retrieval regression* scenario easy to reason about.
"""
from __future__ import annotations

import hashlib
import re
import zlib
from pathlib import Path

import numpy as np

from .corpus import Chunk

DIM = 512
WORD_WEIGHT = 3.0  # whole-word matches count more than shared character trigrams
_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _normalise_tr(text: str) -> str:
    return text.replace("İ", "i").replace("I", "ı").lower()


def _features(text: str) -> list[str]:
    feats: list[str] = []
    for word in _WORD_RE.findall(_normalise_tr(text)):
        feats.append("w:" + word)
        padded = f"<{word}>"
        feats.extend("c:" + padded[i:i + 3] for i in range(len(padded) - 2))
    return feats


def embed(text: str) -> np.ndarray:
    vec = np.zeros(DIM, dtype=np.float32)
    for feat in _features(text):
        h = zlib.crc32(feat.encode())
        weight = WORD_WEIGHT if feat[0] == "w" else 1.0
        vec[h % DIM] += weight if (h >> 16) & 1 else -weight
    return vec


class VectorIndex:
    """Exact cosine search over the corpus.

    ``fast=True`` is the baseline: the matrix is normalised once at start-up.
    ``fast=False`` is the *slow_retrieval* regression: the raw matrix is kept
    and every search converts it to float64 and normalises it again before
    scoring - the kind of change that looks harmless in a refactor ("compute
    norms where they are used, in double precision") and returns the same
    top-k.
    """

    def __init__(self, chunks: list[Chunk], cache_dir: Path | None = None):
        self.chunks = chunks
        self.raw = self._embed_all(chunks, cache_dir)
        norms = np.linalg.norm(self.raw, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        self.normalised = (self.raw / norms).astype(np.float32)

    @staticmethod
    def _embed_all(chunks: list[Chunk], cache_dir: Path | None) -> np.ndarray:
        key = hashlib.sha256("\n".join(c.text for c in chunks).encode()).hexdigest()[:16]
        path = cache_dir / f"embeddings-{key}.npy" if cache_dir else None
        if path and path.exists():
            return np.load(path)
        matrix = np.stack([embed(c.text) for c in chunks])
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{np.random.randint(1 << 30)}.tmp.npy")
            np.save(tmp, matrix)
            tmp.replace(path)
        return matrix

    def search(self, query_vec: np.ndarray, k: int, fast: bool = True) -> list[tuple[Chunk, float]]:
        q = query_vec / (np.linalg.norm(query_vec) or 1.0)
        if fast:
            scores = self.normalised @ q
            top = np.argpartition(-scores, k)[:k]
            top = top[np.argsort(-scores[top])]
        else:
            m = self.raw.astype(np.float64)
            norms = np.linalg.norm(m, axis=1)
            norms[norms == 0] = 1.0
            scores = (m @ q.astype(np.float64)) / norms
            top = np.argsort(-scores)[:k]
        return [(self.chunks[i], float(scores[i])) for i in top]
