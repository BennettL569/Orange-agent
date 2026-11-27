"""orange_runtime.embeddings: provider-backed embedder and the hash embedder."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from orange_core.runtime_api import (
    ApiProtocol,
    Embedder,
    ModelRef,
    ModelUnavailable,
    ResolvedProvider,
    RuntimeFailure,
)
from orange_runtime.embeddings import (
    HashEmbedder,
    HashEmbeddingModel,
    PydanticAIEmbedder,
    build_embedding_model,
    hash_embedding,
)
from orange_runtime.testing import FakeResolver
from pydantic_ai import ModelHTTPError
from pydantic_ai.embeddings import EmbeddingResult
from pydantic_ai.embeddings.google import GoogleEmbeddingModel
from pydantic_ai.embeddings.openai import OpenAIEmbeddingModel


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# --- hash embeddings ---------------------------------------------------------------------------------


async def test_hash_embedder_satisfies_protocol_and_is_deterministic() -> None:
    embedder = HashEmbedder(64)
    assert isinstance(embedder, Embedder)
    assert embedder.dimensions == 64 and embedder.model_id == "orange-hash-v1@64"
    first = await embedder.embed(["graph neural networks"])
    second = await HashEmbedder(64).embed(["graph neural networks"], kind="query")
    assert first == second
    assert len(first[0]) == 64
    assert math.isclose(sum(x * x for x in first[0]), 1.0, rel_tol=1e-9)
    assert embedder.calls == [("document", 1)]


async def test_hash_embedder_has_similarity_behaviour() -> None:
    texts = [
        "graph neural networks for molecular property prediction",
        "molecular property prediction with graph neural network models",
        "a recipe for baking sourdough bread at home",
        "图神经网络用于分子性质预测",
        "分子性质预测的图神经网络方法",
        "在家烘焙酸面包的食谱",
    ]
    v = await HashEmbedder(256).embed(texts)
    assert cosine(v[0], v[1]) > cosine(v[0], v[2]) + 0.3
    assert cosine(v[3], v[4]) > cosine(v[3], v[5]) + 0.3
    assert cosine(v[0], v[0]) == pytest.approx(1.0)


def test_morphological_variants_are_close() -> None:
    a, b, c = (hash_embedding(t, 128) for t in ("transformer", "transformers", "potato"))
    assert cosine(a, b) > cosine(a, c)


def test_empty_text_is_a_unit_vector() -> None:
    vector = hash_embedding("", 8)
    assert vector == [1.0, 0, 0, 0, 0, 0, 0, 0]
    assert hash_embedding("  !!! ", 8) == vector


async def test_kind_is_validated() -> None:
    with pytest.raises(ValueError):
        await HashEmbedder(8).embed(["x"], kind="passage")
    with pytest.raises(ValueError):
        HashEmbedder(0)
    with pytest.raises(ValueError):
        hash_embedding("x", 0)


@settings(max_examples=60)
@given(st.text(max_size=200), st.integers(min_value=1, max_value=96))
def test_hash_embedding_is_a_unit_vector(text: str, dims: int) -> None:
    vector = hash_embedding(text, dims)
    assert len(vector) == dims
    assert math.isclose(sum(x * x for x in vector), 1.0, rel_tol=1e-9)
    assert vector == hash_embedding(text, dims)


# --- PydanticAIEmbedder ---------------------------------------------------------------------------------


class CountingModel(HashEmbeddingModel):
    def __init__(self, dimensions: int, *, wrong: int | None = None, fail: Exception | None = None) -> None:
        super().__init__(dimensions)
        self.batches: list[int] = []
        self.wrong = wrong
        self.fail = fail
        self.settings_seen: list[Any] = []

    async def embed(self, inputs: Any, *, input_type: Any, settings: Any = None) -> EmbeddingResult:
        if self.fail is not None:
            raise self.fail
        self.settings_seen.append(settings)
        result = await super().embed(inputs, input_type=input_type, settings=settings)
        self.batches.append(len(result.embeddings))
        if self.wrong is not None:
            result.embeddings = [v[: self.wrong] for v in result.embeddings]
        return result


async def test_provider_embedder_batches_and_matches_hash_vectors() -> None:
    model = CountingModel(16)
    embedder = PydanticAIEmbedder(
        ModelRef.parse("local:hash"),
        FakeResolver(),
        dimensions=16,
        batch_size=2,
        model_factory=lambda r, p: model,
    )
    assert isinstance(embedder, Embedder)
    assert embedder.model_id == "local:hash"
    texts = ["a", "b", "c", "d", "e"]
    vectors = await embedder.embed(texts, kind="query")
    assert model.batches == [2, 2, 1]
    assert vectors == [hash_embedding(t, 16) for t in texts]
    assert await embedder.embed([]) == []


async def test_requested_dimensions_are_sent_and_part_of_the_model_id() -> None:
    model = CountingModel(64)
    embedder = PydanticAIEmbedder(
        ModelRef.parse("x:e"),
        FakeResolver(),
        dimensions=8,
        request_dimensions=True,
        model_factory=lambda r, p: model,
    )
    assert embedder.model_id == "x:e@8"
    vectors = await embedder.embed(["hello"])
    assert len(vectors[0]) == 8


async def test_dimension_mismatch_is_a_runtime_failure() -> None:
    embedder = PydanticAIEmbedder(
        ModelRef.parse("x:e"),
        FakeResolver(),
        dimensions=16,
        model_factory=lambda r, p: CountingModel(16, wrong=4),
    )
    with pytest.raises(RuntimeFailure) as info:
        await embedder.embed(["x"])
    assert info.value.details == {"model": "x:e", "expected": 16, "got": 4}


async def test_provider_errors_and_missing_keys_are_model_unavailable() -> None:
    failing = CountingModel(4, fail=ModelHTTPError(status_code=503, model_name="e", body="down"))
    embedder = PydanticAIEmbedder(
        ModelRef.parse("x:e"), FakeResolver(), dimensions=4, model_factory=lambda r, p: failing
    )
    with pytest.raises(ModelUnavailable) as info:
        await embedder.embed(["x"])
    assert info.value.details["transient"] is True
    missing = PydanticAIEmbedder(
        ModelRef.parse("nokey:e"), FakeResolver(missing_keys={"nokey"}), dimensions=4
    )
    with pytest.raises(ModelUnavailable):
        await missing.embed(["x"])


@pytest.mark.parametrize(
    ("status", "transient"),
    [(400, False), (401, False), (403, False), (404, False), (429, True), (500, True)],
)
async def test_only_retryable_provider_errors_are_transient(status: int, transient: bool) -> None:
    """A bad key or request is not transient: an indexer retrying on ``transient`` must stop."""
    failing = CountingModel(4, fail=ModelHTTPError(status_code=status, model_name="e", body="x"))
    embedder = PydanticAIEmbedder(
        ModelRef.parse("p:e"), FakeResolver(), dimensions=4, model_factory=lambda r, p: failing
    )
    with pytest.raises(ModelUnavailable) as info:
        await embedder.embed(["hello"])
    assert info.value.details["transient"] is transient
    assert info.value.details["errors"] == [{"type": "ModelHTTPError", "status_code": status, "model": "e"}]


async def test_embedder_argument_validation() -> None:
    with pytest.raises(ValueError):
        PydanticAIEmbedder(ModelRef.parse("x:e"), FakeResolver(), dimensions=0)
    with pytest.raises(ValueError):
        PydanticAIEmbedder(ModelRef.parse("x:e"), FakeResolver(), dimensions=4, batch_size=0)
    embedder = PydanticAIEmbedder(
        ModelRef.parse("x:e"), FakeResolver(), dimensions=4, model_factory=lambda r, p: CountingModel(4)
    )
    with pytest.raises(ValueError):
        await embedder.embed(["x"], kind="other")


# --- building real embedding models (offline) ---------------------------------------------------------


def test_build_openai_protocol_embedding_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-sentinel")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env-sentinel")
    p = ResolvedProvider(
        id="dashscope",
        protocol=ApiProtocol.OPENAI_CHAT,
        native="alibaba",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="sk-orange-embed-1234",
        headers={"X-A": "1"},
    )
    model = build_embedding_model(ModelRef.parse("dashscope:text-embedding-v4"), p)
    assert isinstance(model, OpenAIEmbeddingModel)
    assert model.model_name == "text-embedding-v4"
    assert model.settings == {"extra_headers": {"X-A": "1"}}
    client = model._provider.client  # type: ignore[attr-defined]
    assert client.api_key == "sk-orange-embed-1234"


def test_openai_protocol_embeddings_drop_environment_request_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "org-env-sentinel")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-env-sentinel")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Env-Openai: env-sentinel")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://env-openai.invalid/v1")
    p = ResolvedProvider(
        id="openai", protocol=ApiProtocol.OPENAI_CHAT, native="openai", api_key="sk-orange-1234"
    )
    model = build_embedding_model(ModelRef.parse("openai:text-embedding-3-small"), p)
    client = model._provider.client  # type: ignore[attr-defined]
    assert str(client.base_url) == "https://api.openai.com/v1/"
    sent = {k: v for k, v in client.default_headers.items() if isinstance(v, str)}
    assert not {"openai-organization", "openai-project", "x-env-openai"} & {k.lower() for k in sent}
    assert not any("sentinel" in v for v in sent.values())


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [(None, "https://generativelanguage.googleapis.com/"), ("https://gemini-proxy.example/", None)],
)
def test_build_gemini_embedding_model(
    monkeypatch: pytest.MonkeyPatch, base_url: str | None, expected: str | None
) -> None:
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://env-gemini.invalid/")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza-env-sentinel")
    p = ResolvedProvider(
        id="google", protocol=ApiProtocol.GEMINI, api_key="AIza-orange-key-123", base_url=base_url
    )
    model = build_embedding_model(ModelRef.parse("google:gemini-embedding-001"), p)
    assert isinstance(model, GoogleEmbeddingModel)
    assert model.base_url == (expected or base_url)  # never GOOGLE_GEMINI_BASE_URL
    assert model._provider.client._api_client.api_key == "AIza-orange-key-123"  # type: ignore[attr-defined]


def test_anthropic_has_no_embeddings() -> None:
    p = ResolvedProvider(id="anthropic", protocol=ApiProtocol.ANTHROPIC_MESSAGES, api_key="sk-ant-123456")
    with pytest.raises(ModelUnavailable) as info:
        build_embedding_model(ModelRef.parse("anthropic:x"), p)
    assert info.value.details["reason"] == "no_embeddings"


def test_keyless_cloud_embeddings_are_refused() -> None:
    p = ResolvedProvider(id="openai", protocol=ApiProtocol.OPENAI_CHAT, native="openai")
    with pytest.raises(ModelUnavailable):
        build_embedding_model(ModelRef.parse("openai:text-embedding-3-small"), p)
