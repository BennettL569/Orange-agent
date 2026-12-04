"""build_embedder / build_reranker: the factories the ``embedder`` / ``reranker`` roles call (plan D8).

``local:…`` models go to the optional components (fake runner, fake backends: nothing installed or
downloaded); other providers to PydanticAIEmbedder / HttpReranker (never contacted here)."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.components import (
    LocalEmbedder,
    LocalReranker,
    NotInstalled,
    UnknownLocalModel,
    set_default_manager,
)
from orange_core.components.testing import fake_manager, write_install_record
from orange_core.runtime_api import (
    ApiProtocol,
    Embedder,
    ModelRef,
    ModelUnavailable,
    Reranker,
    ResolvedProvider,
)
from orange_runtime.embeddings import PydanticAIEmbedder, build_embedder, build_reranker
from orange_runtime.rerankers import HttpReranker
from orange_runtime.testing import FakeResolver


def test_cloud_refs_build_a_pydantic_ai_embedder() -> None:
    embedder = build_embedder("openai:text-embedding-3-small", FakeResolver(), dimensions=1536)
    assert isinstance(embedder, PydanticAIEmbedder) and isinstance(embedder, Embedder)
    assert embedder.model_id == "openai:text-embedding-3-small"
    with pytest.raises(ModelUnavailable) as exc:
        build_embedder("openai:text-embedding-3-small", FakeResolver())
    assert exc.value.details["reason"] == "dimensions_unknown"
    with pytest.raises(ModelUnavailable) as exc2:
        build_embedder(ModelRef.parse("openai:text-embedding-3-small"), None, dimensions=1536)
    assert exc2.value.details["reason"] == "no_resolver"


def test_local_refs_need_the_installed_component(orange_home: Path) -> None:
    manager = fake_manager(orange_home)
    set_default_manager(manager)
    with pytest.raises(NotInstalled) as exc:
        build_embedder("local:qwen3-embedding-0.6b")
    assert exc.value.details["component"] == "qwen3-embedding"
    with pytest.raises(NotInstalled):
        build_reranker("local:qwen3-reranker-0.6b")
    with pytest.raises(UnknownLocalModel):
        build_embedder("local:nomic-embed")


async def test_local_refs_build_local_models(orange_home: Path) -> None:
    manager = fake_manager(orange_home)
    set_default_manager(manager)
    write_install_record(manager, "qwen3-embedding")
    write_install_record(manager, "qwen3-reranker")
    embedder = build_embedder("local:qwen3-embedding-0.6b", FakeResolver(), dimensions=512)
    assert isinstance(embedder, LocalEmbedder) and embedder.model_id == "local:qwen3-embedding-0.6b@512"
    [vector] = await embedder.embed(["hello"])
    assert len(vector) == 512
    reranker = build_reranker(ModelRef.parse("local:qwen3-reranker-0.6b"))
    assert isinstance(reranker, LocalReranker) and isinstance(reranker, Reranker)
    assert len(await reranker.rerank("q", ["a", "b"])) == 2


def test_other_providers_rerank_through_their_rerank_endpoint() -> None:
    """Merged with the knowledge-base wiring: a provider's own ``/rerank`` server (vLLM, Jina, Xinference,
    LocalAI) is an :class:`HttpReranker` (built, never contacted here); a provider without such an API is
    refused with the reason the knowledge base reports (``no_rerank``)."""
    reranker = build_reranker("vllm:bge-reranker-v2-m3", FakeResolver())
    assert isinstance(reranker, HttpReranker) and isinstance(reranker, Reranker)
    assert reranker.model_id == "vllm:bge-reranker-v2-m3"
    anthropic = ResolvedProvider(id="anthropic", protocol=ApiProtocol.ANTHROPIC_MESSAGES, api_key="k")
    with pytest.raises(ModelUnavailable) as exc:
        build_reranker("anthropic:claude", FakeResolver({"anthropic": anthropic}, allow_any=False))
    assert exc.value.details == {"model": "anthropic:claude", "provider": "anthropic", "reason": "no_rerank"}
    with pytest.raises(ModelUnavailable) as exc2:
        build_reranker("vllm:bge-reranker-v2-m3")
    assert exc2.value.details["reason"] == "no_resolver"
