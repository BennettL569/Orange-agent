"""The ``local`` provider: Orange's own local models, served by installed components (plan D8).

``local:qwen3-embedding-0.6b`` (Qwen3-Embedding-0.6B, 1024 dimensions) and ``local:qwen3-reranker-0.6b``
(Qwen3-Reranker-0.6B) run in the worker of their component (:mod:`orange_core.components.worker`), offline
and, where the OS allows it, in a no-network sandbox. They are selected like any other model, through
the ``embedder`` / ``reranker`` routing roles (``orange model set embedder local:qwen3-embedding-0.6b``);
``orange_runtime.embeddings.build_embedder`` / ``build_reranker`` are the factories the role wiring calls.

Constructing a :class:`LocalEmbedder` / :class:`LocalReranker` never downloads anything: when the
component is missing it raises ``components.not_installed`` with the install command in the message.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Literal

from orange_core.components.definitions import LOCAL_PROVIDER_ID
from orange_core.components.errors import UnknownLocalModel, WorkerFailed
from orange_core.components.manager import ComponentManager, default_manager
from orange_core.runtime_api import ModelRef

__all__ = [
    "LOCAL_MODELS",
    "LocalEmbedder",
    "LocalModel",
    "LocalReranker",
    "is_local_ref",
    "local_embedder",
    "local_model",
    "local_model_entries",
    "local_reranker",
]

#: Matryoshka truncation lower bound (Qwen3-Embedding supports 32 … 1024).
MIN_DIMENSIONS = 32


@dataclass(frozen=True)
class LocalModel:
    name: str
    component: str
    type: Literal["embedding", "reranking"]
    dimensions: int | None = None

    @property
    def ref(self) -> str:
        return f"{LOCAL_PROVIDER_ID}:{self.name}"


LOCAL_MODELS: dict[str, LocalModel] = {
    "qwen3-embedding-0.6b": LocalModel("qwen3-embedding-0.6b", "qwen3-embedding", "embedding", 1024),
    "qwen3-reranker-0.6b": LocalModel("qwen3-reranker-0.6b", "qwen3-reranker", "reranking", None),
}


def _ref_text(ref: ModelRef | str) -> str:
    return ref.ref if isinstance(ref, ModelRef) else str(ref)


def is_local_ref(ref: ModelRef | str) -> bool:
    """``True`` for ``local:…`` references (the reserved provider of Orange's own local models)."""
    if isinstance(ref, ModelRef):
        return ref.provider == LOCAL_PROVIDER_ID
    return str(ref).partition(":")[0] == LOCAL_PROVIDER_ID


def local_model(ref: ModelRef | str, *, kind: Literal["embedding", "reranking"] | None = None) -> LocalModel:
    """The local model ``ref`` names (``components.unknown_model`` otherwise)."""
    text = _ref_text(ref)
    provider, _, name = text.partition(":")
    found = LOCAL_MODELS.get(name) if provider == LOCAL_PROVIDER_ID else None
    if found is None or (kind is not None and found.type != kind):
        known = ", ".join(m.ref for m in LOCAL_MODELS.values() if kind is None or m.type == kind)
        raise UnknownLocalModel(
            f"unknown local model {text!r} (known: {known})", details={"model": text, "known": known}
        )
    return found


def _timeout(count: int, per_item: float) -> float:
    return 60.0 + per_item * count


class LocalEmbedder:
    """:class:`~orange_core.runtime_api.Embedder` backed by the ``qwen3-embedding`` component.

    Args:
        ref: the local model (default ``local:qwen3-embedding-0.6b``).
        dimensions: Matryoshka truncation to fewer dimensions (≥ 32; vectors are re-normalised); the size
            then becomes part of :attr:`model_id` (``…@256``), like ``PydanticAIEmbedder``.
        manager: the component manager (default: the process-wide one).
        batch_size: texts per worker request.
    """

    def __init__(
        self,
        ref: ModelRef | str = "local:qwen3-embedding-0.6b",
        *,
        dimensions: int | None = None,
        manager: ComponentManager | None = None,
        batch_size: int = 32,
    ) -> None:
        self.model = local_model(ref, kind="embedding")
        native = self.model.dimensions or 0
        if dimensions is not None and not MIN_DIMENSIONS <= dimensions <= native:
            raise ValueError(f"dimensions must be between {MIN_DIMENSIONS} and {native}, got {dimensions}")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.manager = manager or default_manager()
        self.manager.require_installed(self.model.component, model=self.model.ref)
        self.dimensions = dimensions or native
        self.batch_size = batch_size
        self.model_id = self.model.ref if self.dimensions == native else f"{self.model.ref}@{self.dimensions}"

    def _embed_sync(self, texts: list[str], kind: str) -> list[list[float]]:
        worker = self.manager.worker(self.model.component, model=self.model.ref)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            answer = worker.request(
                "embed", {"texts": batch, "kind": kind}, timeout=_timeout(len(batch), 2.0)
            )
            got = answer.get("vectors")
            if not isinstance(got, list) or len(got) != len(batch):
                raise WorkerFailed(
                    f"{self.model.ref} returned {len(got) if isinstance(got, list) else 'no'} vectors for "
                    f"{len(batch)} texts",
                    details={
                        "component": self.model.component,
                        "reason": "protocol",
                        "log": str(worker.log_path),
                    },
                )
            vectors.extend(self._shape(v, worker.log_path) for v in got)
        return vectors

    def _shape(self, vector: list[float], log_path: object) -> list[float]:
        if not isinstance(vector, list) or len(vector) < self.dimensions:
            raise WorkerFailed(
                f"{self.model.ref} returned a vector of the wrong size",
                details={"component": self.model.component, "reason": "dimensions", "log": str(log_path)},
            )
        values = [float(x) for x in vector[: self.dimensions]]
        if len(vector) == self.dimensions:
            return values
        norm = math.sqrt(sum(x * x for x in values))
        return [x / norm for x in values] if norm else values

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        """Embed ``texts`` (``kind``: ``"document"`` or ``"query"``; queries get the model's query prompt)."""
        if kind not in ("document", "query"):
            raise ValueError(f"kind must be 'document' or 'query', got {kind!r}")
        if not texts:
            return []
        return await asyncio.to_thread(self._embed_sync, list(texts), kind)


class LocalReranker:
    """:class:`~orange_core.runtime_api.Reranker` backed by the ``qwen3-reranker`` component (scores in 0..1)."""

    def __init__(
        self,
        ref: ModelRef | str = "local:qwen3-reranker-0.6b",
        *,
        manager: ComponentManager | None = None,
        batch_size: int = 32,
    ) -> None:
        self.model = local_model(ref, kind="reranking")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.manager = manager or default_manager()
        self.manager.require_installed(self.model.component, model=self.model.ref)
        self.model_id = self.model.ref
        self.batch_size = batch_size

    def _rerank_sync(self, query: str, documents: list[str]) -> list[float]:
        worker = self.manager.worker(self.model.component, model=self.model.ref)
        scores: list[float] = []
        for start in range(0, len(documents), self.batch_size):
            batch = documents[start : start + self.batch_size]
            answer = worker.request(
                "rerank", {"query": query, "documents": batch}, timeout=_timeout(len(batch), 2.0)
            )
            got = answer.get("scores")
            if not isinstance(got, list) or len(got) != len(batch):
                raise WorkerFailed(
                    f"{self.model.ref} returned the wrong number of scores",
                    details={
                        "component": self.model.component,
                        "reason": "protocol",
                        "log": str(worker.log_path),
                    },
                )
            scores.extend(float(s) for s in got)
        return scores

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """One score per document (same order; higher = more relevant)."""
        if not documents:
            return []
        return await asyncio.to_thread(self._rerank_sync, query, list(documents))


def local_embedder(
    ref: ModelRef | str, *, dimensions: int | None = None, manager: ComponentManager | None = None
) -> LocalEmbedder:
    return LocalEmbedder(ref, dimensions=dimensions, manager=manager)


def local_reranker(ref: ModelRef | str, *, manager: ComponentManager | None = None) -> LocalReranker:
    return LocalReranker(ref, manager=manager)


def local_model_entries(manager: ComponentManager | None = None) -> list[dict[str, object]]:
    """The local models as ``GET /models`` lists them (with whether their component is installed)."""
    manager = manager or default_manager()
    out: list[dict[str, object]] = []
    for model in LOCAL_MODELS.values():
        out.append(
            {
                "ref": model.ref,
                "provider": LOCAL_PROVIDER_ID,
                "model": model.name,
                "type": model.type,
                "component": model.component,
                "installed": manager.is_installed(model.component),
                "dimensions": model.dimensions,
            }
        )
    return out
