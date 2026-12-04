"""Deterministic test doubles for the knowledge base (no model downloads, no network).

:class:`HashEmbedder` implements :class:`~orange_core.runtime_api.Embedder` with feature hashing:
each text is tokenised like the fallback BM25 (:func:`orange_core.kb.bm25.tokenize`: CJK uni- and bigrams +
stemmed words), every term is hashed into one of ``dimensions`` buckets with a ±1 sign, and the
vector is L2-normalised. Texts that share terms therefore have a positive cosine similarity, which
is enough to exercise hybrid ranking in tests. It records every call in :attr:`calls`.
"""

from __future__ import annotations

import hashlib
import math

from orange_core.kb.bm25 import tokenize

__all__ = ["HashEmbedder", "LexicalReranker"]


class HashEmbedder:
    """Feature-hashing embedder (deterministic across processes and platforms)."""

    def __init__(self, model_id: str = "test:hash-embedder-v1", dimensions: int = 64) -> None:
        self.model_id = model_id
        self.dimensions = dimensions
        self.calls: list[tuple[str, int]] = []
        """``(kind, number of texts)`` per :meth:`embed` call."""

    def vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for term in tokenize(text):
            digest = hashlib.blake2b(term.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vec[bucket] += sign
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0:
            vec[0] = 1.0  # a constant direction for texts without terms
            return vec
        return [x / norm for x in vec]

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        self.calls.append((kind, len(texts)))
        return [self.vector(t) for t in texts]


class LexicalReranker:
    """Deterministic offline :class:`~orange_core.runtime_api.Reranker` for tests and dry runs: the
    share of the query's terms a passage contains."""

    def __init__(self, model_id: str = "test:lexical-reranker") -> None:
        self.model_id = model_id
        self.calls: list[int] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls.append(len(documents))
        terms = set(tokenize(query))
        if not terms:
            return [0.0] * len(documents)
        return [len(terms & set(tokenize(doc))) / len(terms) for doc in documents]
