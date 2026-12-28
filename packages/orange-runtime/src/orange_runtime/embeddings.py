"""Text embedders implementing :class:`orange_core.runtime_api.Embedder` (plan D8, §5.9).

* :class:`PydanticAIEmbedder` - a configured embedding model (``ModelRef``) called through
  ``pydantic_ai.Embedder``; the provider is resolved with the same :class:`ProviderResolver` and the
  same credential rules as chat models (:mod:`orange_runtime.models`: explicit key and base URL,
  never the environment). OpenAI-protocol providers (OpenAI, DashScope, Zhipu, Ollama, vLLM, ...) use
  ``OpenAIEmbeddingModel``; Gemini uses ``GoogleEmbeddingModel``; Anthropic has no embedding API.
  Every batch request holds a slot of the provider's process-wide request limiter
  (:mod:`orange_runtime.limits`), shared with the chat models of the same provider. With a workspace
  :class:`~orange_core.budget.RequestMeter`, every remote batch is budget-checked and charged; local
  and self-hosted models bypass metering.
* :class:`HashEmbedder` - deterministic, offline, dependency-free embedder for tests and dry runs.
  Unlike an "all ones" fake it has real similarity behaviour: texts are hashed into a signed
  feature vector of words, character trigrams and CJK bigrams, so texts sharing vocabulary have a
  higher cosine similarity than unrelated texts, and identical texts give identical vectors in every
  process (BLAKE2b, not Python's salted ``hash``).
* :class:`HashEmbeddingModel` - the same vectors as a ``pydantic_ai`` ``EmbeddingModel`` (to test
  :class:`PydanticAIEmbedder` without a network).
* :func:`build_embedder` / :func:`build_reranker` - the factories the ``embedder`` / ``reranker`` routing
  roles call (the knowledge-base wiring, ``orange_server.knowledge``): a ``local:…`` reference (Orange's
  own local models, run by an installed optional component: :mod:`orange_core.components.local_models`)
  gives a ``LocalEmbedder`` / ``LocalReranker``; any other reference a :class:`PydanticAIEmbedder` /
  :class:`~orange_runtime.rerankers.HttpReranker` of its provider. :func:`probe_dimensions` finds the
  vector size of a provider's model (a local model knows its own).

``model_id`` is stored next to an index; changing it triggers a rebuild (plan §D8).
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal

from orange_core.budget import RequestMeter
from orange_core.components.local_models import LocalEmbedder, LocalReranker, is_local_ref, local_model
from orange_core.runtime_api import (
    ApiProtocol,
    Embedder,
    ModelRef,
    ModelUnavailable,
    ProviderResolver,
    Reranker,
    ResolvedProvider,
    RuntimeFailure,
)
from orange_core.secrets import redact
from pydantic_ai import Embedder as _PAIEmbedder
from pydantic_ai import ModelAPIError, UserError
from pydantic_ai.embeddings import EmbeddingModel, EmbeddingResult, EmbeddingSettings
from pydantic_ai.usage import RequestUsage

from orange_runtime.errors import api_error_summary, is_transient_api_error
from orange_runtime.limits import ProviderLimiter, ProviderLimiterRegistry, global_provider_limiters
from orange_runtime.models import gemini_provider, openai_sdk_provider
from orange_runtime.usage import request_usage_from_json, text_usage

if TYPE_CHECKING:
    from orange_core.components.manager import ComponentManager

__all__ = [
    "EmbeddingModelFactory",
    "HashEmbedder",
    "HashEmbeddingModel",
    "PydanticAIEmbedder",
    "build_embedder",
    "build_embedding_model",
    "build_reranker",
    "hash_embedding",
    "local_dimensions",
    "probe_dimensions",
]

EmbeddingModelFactory = Callable[[ModelRef, ResolvedProvider], EmbeddingModel]
EmbedKind = Literal["document", "query"]


def build_embedding_model(ref: ModelRef, provider: ResolvedProvider) -> EmbeddingModel:
    """``pydantic_ai`` embedding model for ``ref``; configuration problems raise :class:`ModelUnavailable`."""
    settings = EmbeddingSettings(extra_headers=dict(provider.headers)) if provider.headers else None
    protocol = ApiProtocol(provider.protocol)
    try:
        if protocol in (ApiProtocol.OPENAI_CHAT, ApiProtocol.OPENAI_RESPONSES):
            from pydantic_ai.embeddings.openai import OpenAIEmbeddingModel

            return OpenAIEmbeddingModel(ref.model, provider=openai_sdk_provider(provider), settings=settings)
        if protocol is ApiProtocol.GEMINI:
            from pydantic_ai.embeddings.google import GoogleEmbeddingModel

            return GoogleEmbeddingModel(ref.model, provider=gemini_provider(provider), settings=settings)
    except ModelUnavailable:
        raise
    except (UserError, ImportError, ValueError, TypeError) as exc:
        raise ModelUnavailable(
            f"cannot set up embedding model {ref.ref}: {redact(str(exc))[:300]}",
            details={"model": ref.ref, "provider": provider.id},
        ) from exc
    raise ModelUnavailable(
        f"provider {provider.id!r} ({provider.protocol}) offers no embedding API",
        details={"model": ref.ref, "provider": provider.id, "reason": "no_embeddings"},
    )


def _remote(meter: RequestMeter | None, ref: ModelRef) -> bool:
    return meter is not None and (meter.catalog is None or not meter.catalog.is_local(ref.provider))


async def _check(meter: RequestMeter | None, ref: ModelRef) -> None:
    if _remote(meter, ref):
        await meter.acheck(ref)


def _exception_usage(exc: Exception) -> RequestUsage | None:
    details = getattr(exc, "details", None)
    body = getattr(exc, "body", None)
    for raw in (
        getattr(exc, "usage", None),
        details.get("usage") if isinstance(details, dict) else None,
        body.get("usage") if isinstance(body, dict) else None,
    ):
        if isinstance(raw, RequestUsage):
            return raw
        if (usage := request_usage_from_json(raw)) is not None:
            return usage
    return None


async def _charge(
    meter: RequestMeter | None,
    requested: ModelRef,
    result: EmbeddingResult | None,
    texts: list[str],
    *,
    request_id: int | None,
    failed: bool,
    reported: RequestUsage | None = None,
) -> None:
    if (result is None and reported is None) or not _remote(meter, requested):
        return
    usage = text_usage(result.usage if result is not None else reported, texts, estimate_missing=not failed)
    if failed and not (usage.input_tokens or usage.output_tokens or usage.cost_usd):
        return
    answered_as = result.model_name if result is not None else None
    served_name = answered_as.strip() if isinstance(answered_as, str) else ""
    served = ModelRef(provider=requested.provider, model=served_name or requested.model)
    await meter.acharge(
        requested=requested,
        served=served,
        usage=usage,
        request_id=request_id,
        failed=failed,
    )


class PydanticAIEmbedder:
    """:class:`~orange_core.runtime_api.Embedder` backed by a provider's embedding API.

    The first request obtains the shared limiter. Later batches use that same object so they
    observe limits refreshed by chat or job models without reapplying the original settings.

    Args:
        model: the embedding model (``provider:model``), e.g. ``ModelRef.parse("dashscope:text-embedding-v4")``.
        resolver: resolves ``model.provider`` (credentials) lazily, on the first :meth:`embed`.
        dimensions: the vector size the index expects; every returned vector is checked against it.
        request_dimensions: also ask the API for ``dimensions`` (Matryoshka models such as
            ``text-embedding-3-*`` or Qwen3-Embedding); the size then becomes part of :attr:`model_id`.
        batch_size: texts per API request.
        model_factory: ``(ref, provider) -> EmbeddingModel`` (tests pass a :class:`HashEmbeddingModel`).
        limiters: per-provider request limiters (default: the process-wide registry).
        meter: workspace request meter for remote batches; ``None`` keeps unmetered standalone use.
    """

    def __init__(
        self,
        model: ModelRef,
        resolver: ProviderResolver,
        *,
        dimensions: int,
        request_dimensions: bool = False,
        batch_size: int = 64,
        model_factory: EmbeddingModelFactory | None = None,
        limiters: ProviderLimiterRegistry | None = None,
        meter: RequestMeter | None = None,
    ) -> None:
        if dimensions < 1:
            raise ValueError("dimensions must be positive")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.model_ref = model
        self.dimensions = dimensions
        self.request_dimensions = request_dimensions
        self.batch_size = batch_size
        self.model_id = f"{model.ref}@{dimensions}" if request_dimensions else model.ref
        self._resolver = resolver
        self._factory = model_factory or build_embedding_model
        self._embedder: _PAIEmbedder | None = None
        self._limiter: ProviderLimiter | None = None
        self._limiters = limiters or global_provider_limiters()
        self._meter = meter

    def _get(self) -> _PAIEmbedder:
        if self._embedder is None:
            provider = self._resolver.resolve(self.model_ref.provider)
            model = self._factory(self.model_ref, provider)
            settings = EmbeddingSettings(dimensions=self.dimensions) if self.request_dimensions else None
            self._limiter = self._limiters.for_provider(provider)
            self._embedder = _PAIEmbedder(model, settings=settings, instrument=False)
        return self._embedder

    def _validate(self, result: EmbeddingResult, batch: list[str]) -> list[list[float]]:
        if len(result.embeddings) != len(batch):
            raise RuntimeFailure(
                f"embedding model {self.model_ref.ref} returned {len(result.embeddings)} vectors for {len(batch)} texts"
            )
        vectors: list[list[float]] = []
        for vector in result.embeddings:
            if len(vector) != self.dimensions:
                raise RuntimeFailure(
                    f"embedding model {self.model_ref.ref} returned {len(vector)} dimensions, expected {self.dimensions}",
                    details={
                        "model": self.model_ref.ref,
                        "expected": self.dimensions,
                        "got": len(vector),
                    },
                )
            vectors.append([float(x) for x in vector])
        return vectors

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        """Embed ``texts`` (``kind``: ``"document"`` or ``"query"``), batching requests."""
        if kind not in ("document", "query"):
            raise ValueError(f"kind must be 'document' or 'query', got {kind!r}")
        if not texts:
            return []
        embedder = self._get()
        assert self._limiter is not None
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            result: EmbeddingResult | None = None
            request_id = self._meter.next_request_id() if _remote(self._meter, self.model_ref) else None
            await _check(self._meter, self.model_ref)
            try:
                async with self._limiter.slot():
                    result = await embedder.embed(batch, input_type=kind)  # type: ignore[arg-type]
                    batch_vectors = self._validate(result, batch)
            except ModelAPIError as exc:
                await _charge(
                    self._meter,
                    self.model_ref,
                    None,
                    batch,
                    request_id=request_id,
                    failed=True,
                    reported=_exception_usage(exc),
                )
                raise ModelUnavailable(
                    f"embedding request to {self.model_ref.ref} failed ({type(exc).__name__})",
                    details={
                        "model": self.model_ref.ref,
                        "transient": is_transient_api_error(exc),
                        "errors": [api_error_summary(exc)],
                    },
                ) from exc
            except UserError as exc:
                await _charge(
                    self._meter,
                    self.model_ref,
                    None,
                    batch,
                    request_id=request_id,
                    failed=True,
                    reported=_exception_usage(exc),
                )
                raise ModelUnavailable(
                    f"embedding model {self.model_ref.ref} is misconfigured: {redact(str(exc))[:300]}",
                    details={"model": self.model_ref.ref},
                ) from exc
            except Exception as exc:
                await _charge(
                    self._meter,
                    self.model_ref,
                    result,
                    batch,
                    request_id=request_id,
                    failed=True,
                    reported=_exception_usage(exc),
                )
                raise
            await _charge(
                self._meter, self.model_ref, result, batch, request_id=request_id, failed=False
            )
            vectors.extend(batch_vectors)
        return vectors


async def probe_dimensions(
    model: ModelRef,
    resolver: ProviderResolver,
    *,
    model_factory: EmbeddingModelFactory | None = None,
    limiters: ProviderLimiterRegistry | None = None,
    meter: RequestMeter | None = None,
) -> int:
    """The vector size ``model`` returns, found by embedding one short text (one API request, holding a
    slot of the provider's request limiter like every other request: ``limiters``, default the
    process-wide registry). Raises :class:`ModelUnavailable` when the model cannot be reached or returns
    no vector. Orange's own local models (``local:…``) know their size: no request, nothing started."""
    if is_local_ref(model):
        size = local_model(model, kind="embedding").dimensions
        if not size:  # pragma: no cover - every local embedding model declares its size
            raise ModelUnavailable(f"embedding model {model.ref} has no known vector size", details={"model": model.ref})
        return size
    provider = resolver.resolve(model.provider)
    embedding_model = (model_factory or build_embedding_model)(model, provider)
    limiter = (limiters or global_provider_limiters()).for_provider(provider)
    texts = ["dimension probe"]
    request_id = meter.next_request_id() if _remote(meter, model) else None
    await _check(meter, model)
    try:
        async with limiter.slot():
            result = await _PAIEmbedder(embedding_model, instrument=False).embed(texts, input_type="document")
    except ModelAPIError as exc:
        await _charge(meter, model, None, texts, request_id=request_id, failed=True, reported=_exception_usage(exc))
        raise ModelUnavailable(
            f"embedding request to {model.ref} failed ({type(exc).__name__})",
            details={
                "model": model.ref,
                "transient": is_transient_api_error(exc),
                "errors": [api_error_summary(exc)],
            },
        ) from exc
    except UserError as exc:
        await _charge(meter, model, None, texts, request_id=request_id, failed=True, reported=_exception_usage(exc))
        raise ModelUnavailable(
            f"embedding model {model.ref} is misconfigured: {redact(str(exc))[:300]}",
            details={"model": model.ref},
        ) from exc
    if not result.embeddings or not len(result.embeddings[0]):
        await _charge(meter, model, result, texts, request_id=request_id, failed=True)
        raise ModelUnavailable(
            f"embedding model {model.ref} returned no vector", details={"model": model.ref}
        )
    await _charge(meter, model, result, texts, request_id=request_id, failed=False)
    return len(result.embeddings[0])


# --- factories of the embedder / reranker roles -------------------------------------------------------


def local_dimensions(ref: ModelRef | str) -> int | None:
    """The native vector size of a local embedding model (``local:…``), ``None`` for any other reference.
    Raises ``components.unknown_model`` for a ``local:`` name Orange does not have."""
    if not is_local_ref(ref):
        return None
    return local_model(ref, kind="embedding").dimensions


def build_embedder(
    ref: ModelRef | str,
    resolver: ProviderResolver | None = None,
    *,
    dimensions: int | None = None,
    request_dimensions: bool = False,
    batch_size: int = 64,
    model_factory: EmbeddingModelFactory | None = None,
    manager: ComponentManager | None = None,
    meter: RequestMeter | None = None,
) -> Embedder:
    """The :class:`~orange_core.runtime_api.Embedder` for ``ref`` (the ``embedder`` role's model; the
    knowledge-base wiring, ``orange_server.knowledge``, calls it).

    ``local:…`` → ``LocalEmbedder`` (``dimensions``: optional Matryoshka truncation, ``None`` = the model's
    own size; raises ``components.not_installed`` when its component is missing — nothing is ever
    downloaded here; ``manager``: the component manager, default the process-wide one); any other
    provider → :class:`PydanticAIEmbedder`, which needs ``dimensions`` (configured or probed:
    :func:`probe_dimensions`) and a ``resolver``."""
    model = ModelRef.parse(ref) if isinstance(ref, str) else ref
    if is_local_ref(model):
        return LocalEmbedder(model, dimensions=dimensions, manager=manager)
    if resolver is None or dimensions is None:
        raise ModelUnavailable(
            f"embedding model {model.ref} needs a provider resolver and its vector size",
            details={"model": model.ref, "reason": "no_resolver" if dimensions is not None else "dimensions_unknown"},
        )
    return PydanticAIEmbedder(
        model,
        resolver,
        dimensions=dimensions,
        request_dimensions=request_dimensions,
        batch_size=batch_size,
        model_factory=model_factory,
        meter=meter,
    )


def build_reranker(
    ref: ModelRef | str,
    resolver: ProviderResolver | None = None,
    *,
    manager: ComponentManager | None = None,
    meter: RequestMeter | None = None,
) -> Reranker:
    """The :class:`~orange_core.runtime_api.Reranker` for ``ref`` (the ``reranker`` role's model).

    ``local:…`` → ``LocalReranker`` (``components.not_installed`` when its component is missing);
    any other provider → :class:`~orange_runtime.rerankers.HttpReranker` over its ``/rerank`` endpoint
    (vLLM, Jina, Xinference, LocalAI…). A provider without one raises :class:`ModelUnavailable` with
    ``details.reason = "no_rerank"``; so does a missing ``resolver``."""
    model = ModelRef.parse(ref) if isinstance(ref, str) else ref
    if is_local_ref(model):
        return LocalReranker(model, manager=manager)
    from orange_runtime.rerankers import HttpReranker, check_rerank_provider

    if resolver is None:
        raise ModelUnavailable(
            f"reranking model {model.ref} needs a provider resolver",
            details={"model": model.ref, "provider": model.provider, "reason": "no_resolver"},
        )
    check_rerank_provider(model, resolver.resolve(model.provider))
    return HttpReranker(model, resolver, meter=meter)


# --- hash embeddings --------------------------------------------------------------------------------

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_WORD_WEIGHT = 1.0
_TRIGRAM_WEIGHT = 0.5
_CJK_BIGRAM_WEIGHT = 1.0


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3040 <= code <= 0x30FF  # Hiragana, Katakana
        or 0x3400 <= code <= 0x4DBF  # CJK Extension A
        or 0x4E00 <= code <= 0x9FFF  # CJK Unified Ideographs
        or 0xAC00 <= code <= 0xD7AF  # Hangul syllables
        or 0xF900 <= code <= 0xFAFF  # CJK Compatibility Ideographs
    )


def _features(text: str) -> list[tuple[str, float]]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    features: list[tuple[str, float]] = []
    for token in _WORD_RE.findall(normalized):
        latin = "".join(" " if _is_cjk(ch) else ch for ch in token).split()
        for word in latin:
            features.append(("w:" + word, _WORD_WEIGHT))
            padded = f"<{word}>"
            features.extend(("t:" + padded[i : i + 3], _TRIGRAM_WEIGHT) for i in range(len(padded) - 2))
        cjk = [ch for ch in token if _is_cjk(ch)]
        features.extend(("c:" + ch, _WORD_WEIGHT) for ch in cjk)
        runs = re.findall(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]+", token)
        for run in runs:
            features.extend(("b:" + run[i : i + 2], _CJK_BIGRAM_WEIGHT) for i in range(len(run) - 1))
    return features


def hash_embedding(text: str, dimensions: int) -> list[float]:
    """Deterministic unit vector for ``text`` (feature hashing with signed buckets).

    Empty or feature-less text maps to a fixed unit vector (``e_0``), never to the zero vector, so
    cosine similarity stays defined.
    """
    if dimensions < 1:
        raise ValueError("dimensions must be positive")
    vector = [0.0] * dimensions
    for feature, weight in _features(text):
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % dimensions
        sign = 1.0 if (value >> 63) & 1 else -1.0
        vector[index] += sign * weight
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


class HashEmbedder:
    """Offline :class:`~orange_core.runtime_api.Embedder` with real (lexical) similarity behaviour."""

    def __init__(self, dimensions: int = 256) -> None:
        if dimensions < 1:
            raise ValueError("dimensions must be positive")
        self.dimensions = dimensions
        self.model_id = f"orange-hash-v1@{dimensions}"
        self.calls: list[tuple[str, int]] = []

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        if kind not in ("document", "query"):
            raise ValueError(f"kind must be 'document' or 'query', got {kind!r}")
        self.calls.append((kind, len(texts)))
        return [hash_embedding(t, self.dimensions) for t in texts]


class HashEmbeddingModel(EmbeddingModel):
    """:func:`hash_embedding` as a ``pydantic_ai`` embedding model (for :class:`PydanticAIEmbedder` tests)."""

    def __init__(self, dimensions: int = 64, *, name: str = "orange-hash-v1") -> None:
        super().__init__()
        self._dimensions = dimensions
        self._name = name

    @property
    def model_name(self) -> str:
        return self._name

    @property
    def system(self) -> str:
        return "orange-fake"

    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: Literal["query", "document"],
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        texts, merged = self.prepare_embed(inputs, settings)
        dims = int((merged or {}).get("dimensions") or self._dimensions)
        vectors = [hash_embedding(t, dims) for t in texts]
        return EmbeddingResult(
            vectors,
            inputs=texts,
            input_type=input_type,
            model_name=self.model_name,
            provider_name=self.system,
            usage=RequestUsage(input_tokens=sum(len(t.split()) for t in texts)),
        )
