"""Embedding providers. Gemini for real use; a deterministic hash embedder for offline tests only."""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

from app.config import Settings, get_settings


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class HashEmbedder:
    """Bag-of-words hashed into `dim` buckets. NOT semantic: used only so tests and demos run offline.

    It still gives lexical overlap similarity, which is enough to test the retrieval plumbing.
    """

    def __init__(self, dim: int = 768):
        self.dim = dim

    def _embed(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            v[h % self.dim] += 1.0
        return _normalize(v)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class GeminiEmbedder:
    BATCH = 50

    def __init__(self, api_key: str, model: str, dim: int):
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.dim = dim

    def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        from google.genai import types

        out: list[list[float]] = []
        for i in range(0, len(texts), self.BATCH):
            batch = texts[i : i + self.BATCH]
            res = self.client.models.embed_content(
                model=self.model,
                contents=batch,
                config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=self.dim),
            )
            # truncated (<3072-dim) Gemini embeddings are not unit length -> normalise
            out.extend(_normalize(list(e.values)) for e in res.embeddings)
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT")

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "RETRIEVAL_QUERY")[0]


def get_embedder(settings: Settings | None = None) -> Embedder:
    s = settings or get_settings()
    if s.embedding_provider == "hash":
        return HashEmbedder(s.embedding_dim)
    if not s.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set (or set EMBEDDING_PROVIDER=hash for offline tests).")
    return GeminiEmbedder(s.gemini_api_key, s.embedding_model, s.embedding_dim)
