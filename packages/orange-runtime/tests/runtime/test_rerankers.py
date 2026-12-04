"""orange_runtime.rerankers (the ``reranker`` role, plan §D8) and the embedder's vector-size probe."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from orange_core.runtime_api import ApiProtocol, ModelRef, ModelUnavailable, Reranker, ResolvedProvider
from orange_runtime.embeddings import HashEmbeddingModel, probe_dimensions
from orange_runtime.limits import ProviderLimiterRegistry
from orange_runtime.rerankers import HttpReranker, check_rerank_provider
from orange_runtime.testing import FakeResolver

SECRET = "sk-rerank-0123456789abcdef"


def _resolver(*, key: str | None = SECRET, protocol: ApiProtocol = ApiProtocol.OPENAI_CHAT) -> FakeResolver:
    return FakeResolver(
        {
            # a user's own rerank server ("local" is reserved for Orange's own models: the components)
            "vllm": ResolvedProvider(
                id="vllm", protocol=protocol, base_url="http://127.0.0.1:8001/v1", api_key=key
            )
        },
        allow_any=False,
    )


@respx.mock
async def test_the_rerank_request_and_its_scores() -> None:
    route = respx.post("http://127.0.0.1:8001/v1/rerank").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"index": 2, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.1},
                    {"index": 1, "score": 0.5},  # some servers say "score"
                ]
            },
        )
    )
    reranker = HttpReranker(ModelRef.parse("vllm:qwen3-reranker-0.6b"), _resolver())
    assert isinstance(reranker, Reranker) and reranker.model_id == "vllm:qwen3-reranker-0.6b"
    scores = await reranker.rerank("meshing", ["a", "b", "c"])
    assert scores == [0.1, 0.5, 0.9]
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert json.loads(request.content) == {
        "model": "qwen3-reranker-0.6b",
        "query": "meshing",
        "documents": ["a", "b", "c"],
        "top_n": 3,
    }
    assert await reranker.rerank("meshing", []) == []
    assert route.call_count == 1  # nothing to rank: no request


@respx.mock
async def test_a_keyless_local_server_gets_no_authorization_header() -> None:
    route = respx.post("http://127.0.0.1:8001/v1/rerank").mock(
        return_value=httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]})
    )
    await HttpReranker(ModelRef.parse("vllm:r"), _resolver(key=None)).rerank("q", ["a"])
    assert "authorization" not in route.calls.last.request.headers


@respx.mock
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text=f"upstream failed for key {SECRET}"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": [{"relevance_score": 1.0}]}),
    ],
)
async def test_failures_raise_model_unavailable_without_the_key(response: httpx.Response) -> None:
    respx.post("http://127.0.0.1:8001/v1/rerank").mock(return_value=response)
    with pytest.raises(ModelUnavailable) as info:
        await HttpReranker(ModelRef.parse("vllm:r"), _resolver()).rerank("q", ["a", "b"])
    assert SECRET not in str(info.value) and SECRET not in json.dumps(info.value.details, default=str)


@respx.mock
async def test_a_network_error_is_transient() -> None:
    respx.post("http://127.0.0.1:8001/v1/rerank").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(ModelUnavailable) as info:
        await HttpReranker(ModelRef.parse("vllm:r"), _resolver()).rerank("q", ["a"])
    assert info.value.details["transient"] is True


def test_providers_without_a_rerank_api_are_refused() -> None:
    for protocol in (ApiProtocol.ANTHROPIC_MESSAGES, ApiProtocol.GEMINI):
        provider = ResolvedProvider(id="x", protocol=protocol, base_url="https://example.invalid", api_key="k")
        with pytest.raises(ModelUnavailable) as info:
            check_rerank_provider(ModelRef.parse("x:m"), provider)
        assert info.value.details["reason"] == "no_rerank"


async def test_probe_dimensions_embeds_one_text() -> None:
    seen: list[tuple[str, str]] = []

    def factory(ref: ModelRef, provider: ResolvedProvider) -> HashEmbeddingModel:
        seen.append((ref.ref, provider.id))
        return HashEmbeddingModel(48)

    dims = await probe_dimensions(ModelRef.parse("vllm:qwen3-embedding"), _resolver(), model_factory=factory)
    assert dims == 48 and seen == [("vllm:qwen3-embedding", "vllm")]


async def test_probe_dimensions_of_a_local_model_sends_nothing() -> None:
    """Orange's own local models know their vector size: no request, no worker, no resolver lookup."""

    def factory(ref: ModelRef, provider: ResolvedProvider) -> HashEmbeddingModel:
        raise AssertionError("a local model is never probed")

    resolver = FakeResolver({}, allow_any=False)
    assert await probe_dimensions(ModelRef.parse("local:qwen3-embedding-0.6b"), resolver, model_factory=factory) == 1024


async def test_probe_dimensions_reports_an_unreachable_provider() -> None:
    with pytest.raises(ModelUnavailable):
        await probe_dimensions(ModelRef.parse("absent:e"), _resolver(), model_factory=lambda r, p: HashEmbeddingModel(8))


def _limited_resolver() -> FakeResolver:
    return FakeResolver(
        {
            "vllm": ResolvedProvider(
                id="vllm",
                protocol=ApiProtocol.OPENAI_CHAT,
                base_url="http://127.0.0.1:8001/v1",
                api_key=SECRET,
                max_concurrent=2,
                requests_per_minute=60,
            )
        },
        allow_any=False,
    )


@respx.mock
async def test_a_rerank_request_holds_a_slot_of_the_provider_limiter() -> None:
    """``[providers.<id>]`` limits cover rerank requests too (shared with the provider's other models)."""
    registry = ProviderLimiterRegistry()
    in_flight: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        limiter = registry.get("vllm")
        in_flight.append(limiter.in_flight if limiter is not None else -1)
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]})

    respx.post("http://127.0.0.1:8001/v1/rerank").mock(side_effect=answer)
    reranker = HttpReranker(ModelRef.parse("vllm:r"), _limited_resolver(), limiters=registry)
    assert await reranker.rerank("q", ["a"]) == [1.0]
    limiter = registry.get("vllm")
    assert limiter is not None and (limiter.max_concurrent, limiter.requests_per_minute) == (2, 60)
    assert in_flight == [1] and limiter.in_flight == 0


async def test_the_vector_size_probe_holds_a_slot_of_the_provider_limiter() -> None:
    registry = ProviderLimiterRegistry()
    in_flight: list[int] = []

    class Recording(HashEmbeddingModel):
        async def embed(self, *args: object, **kwargs: object) -> object:
            limiter = registry.get("vllm")
            in_flight.append(limiter.in_flight if limiter is not None else -1)
            return await super().embed(*args, **kwargs)  # type: ignore[arg-type]

    dims = await probe_dimensions(
        ModelRef.parse("vllm:e"), _limited_resolver(), model_factory=lambda r, p: Recording(8), limiters=registry
    )
    limiter = registry.get("vllm")
    assert dims == 8 and in_flight == [1]
    assert limiter is not None and limiter.max_concurrent == 2 and limiter.in_flight == 0
