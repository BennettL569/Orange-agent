"""The ``local`` provider (LocalEmbedder / LocalReranker) and the tier-1 PDF parser over component workers
(the runner's fake backends: no model, no network)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from orange_core.components import (
    ComponentManager,
    LocalEmbedder,
    LocalReranker,
    NotInstalled,
    UnknownLocalModel,
    is_local_ref,
    local_model_entries,
)
from orange_core.components.pdf import MinerUParser, tier1_pdf_parser
from orange_core.components.testing import write_install_record
from orange_core.config import AppConfig, ComponentsSection
from orange_core.runtime_api import Embedder, ModelRef, Reranker


def _norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def test_is_local_ref() -> None:
    assert is_local_ref("local:qwen3-embedding-0.6b")
    assert is_local_ref(ModelRef.parse("local:qwen3-reranker-0.6b"))
    assert not is_local_ref("openai:text-embedding-3-small")
    assert not is_local_ref("ollama:qwen3-embedding")


def test_constructors_refuse_missing_components_and_unknown_models(manager: ComponentManager) -> None:
    with pytest.raises(NotInstalled) as exc:
        LocalEmbedder("local:qwen3-embedding-0.6b", manager=manager)
    assert exc.value.details == {"component": "qwen3-embedding", "model": "local:qwen3-embedding-0.6b"}
    assert "orange component install qwen3-embedding" in exc.value.message
    with pytest.raises(NotInstalled):
        LocalReranker(manager=manager)
    with pytest.raises(UnknownLocalModel) as exc2:
        LocalEmbedder("local:bge-m3", manager=manager)
    assert exc2.value.details["model"] == "local:bge-m3"
    with pytest.raises(UnknownLocalModel):
        LocalEmbedder("local:qwen3-reranker-0.6b", manager=manager)  # a reranker is no embedder


async def test_local_embedder(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-embedding")
    embedder = LocalEmbedder(manager=manager, batch_size=2)
    assert isinstance(embedder, Embedder)
    assert embedder.model_id == "local:qwen3-embedding-0.6b" and embedder.dimensions == 1024
    texts = ["Finite element analysis of shells", "壳体的有限元分析", "Bananas", "Fourth text"]
    vectors = await embedder.embed(texts)
    assert len(vectors) == 4 and all(len(v) == 1024 for v in vectors)
    assert all(abs(_norm(v) - 1.0) < 1e-6 for v in vectors)
    query = await embedder.embed(["shells"], kind="query")
    assert len(query[0]) == 1024
    assert await embedder.embed([]) == []
    with pytest.raises(ValueError):
        await embedder.embed(["x"], kind="other")


async def test_matryoshka_truncation(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-embedding")
    embedder = LocalEmbedder(manager=manager, dimensions=256)
    assert embedder.model_id == "local:qwen3-embedding-0.6b@256" and embedder.dimensions == 256
    [vector] = await embedder.embed(["truncated and normalised again"])
    assert len(vector) == 256 and abs(_norm(vector) - 1.0) < 1e-6
    with pytest.raises(ValueError):
        LocalEmbedder(manager=manager, dimensions=16)
    with pytest.raises(ValueError):
        LocalEmbedder(manager=manager, dimensions=2048)


async def test_local_reranker(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-reranker")
    reranker = LocalReranker(manager=manager)
    assert isinstance(reranker, Reranker)
    assert reranker.model_id == "local:qwen3-reranker-0.6b"
    scores = await reranker.rerank(
        "shell buckling", ["a paper on shell buckling", "a recipe", "buckling of thin shells"]
    )
    assert len(scores) == 3 and scores[0] > scores[1] and scores[2] > scores[1]
    assert await reranker.rerank("q", []) == []


def test_local_model_entries(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-reranker")
    entries = {e["ref"]: e for e in local_model_entries(manager)}
    assert entries["local:qwen3-embedding-0.6b"]["installed"] is False
    assert entries["local:qwen3-embedding-0.6b"]["type"] == "embedding"
    assert entries["local:qwen3-embedding-0.6b"]["dimensions"] == 1024
    assert entries["local:qwen3-reranker-0.6b"]["installed"] is True
    assert entries["local:qwen3-reranker-0.6b"]["component"] == "qwen3-reranker"


def test_tier1_parser_follows_the_settings(manager: ComponentManager, tmp_path: Path) -> None:
    assert tier1_pdf_parser(AppConfig(), manager) is None  # not installed: the built-in reader
    write_install_record(manager, "mineru")
    parser = tier1_pdf_parser(AppConfig(), manager)
    assert isinstance(parser, MinerUParser) and parser.reader_id == "mineru-4.2.3"
    off = AppConfig(components=ComponentsSection(pdf_parser="pypdf"))
    assert tier1_pdf_parser(off, manager) is None
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    result = parser.parse(pdf)
    assert result.pages == ["[fake tier 1] paper.pdf"]
