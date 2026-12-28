from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.kb.errors import KbEmbedderMissing, KbIndexError
from orange_core.kb.ingest import ChunkingOptions
from orange_core.kb.model import Chunk, Document, KbLayer, KbProblemCode, MediaType
from orange_core.kb.retriever import (
    FTS_LANCE,
    FTS_PYTHON,
    LanceRetriever,
    Retriever,
    SearchFilters,
    SourceFile,
    rrf_fuse,
)
from orange_core.kb.testing import HashEmbedder

DOCS = {
    "gnn.md": "# Graph learning\n\nGraph neural networks predict molecular properties from atoms and bonds.\n",
    "zh/分子.md": "# 分子性质\n\n基于图神经网络的分子性质预测方法研究，适用于药物发现。\n",
    "fem.txt": "有限元方法在计算力学中的应用，以及网格自适应加密。The finite element method (FEM) discretizes PDEs.",
    "attention.md": "# Attention\n\nTransformers are running faster with flash attention kernels on GPUs.\n",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Layer:
    """A source folder + retriever pair for tests."""

    def __init__(self, tmp_path: Path, **kwargs: Any) -> None:
        self.root = tmp_path / "src"
        self.db = tmp_path / "db"
        self.root.mkdir(parents=True, exist_ok=True)
        self.kwargs = kwargs
        self.packs: dict[str, str] = {}

    def retriever(self, **overrides: Any) -> LanceRetriever:
        return LanceRetriever(self.db, KbLayer.PROJECT, self.root, **{**self.kwargs, **overrides})

    def write(self, rel: str, content: str | bytes) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def sources(self) -> list[SourceFile]:
        out = []
        for path in sorted(self.root.rglob("*")):
            if path.is_file():
                rel = path.relative_to(self.root).as_posix()
                out.append(
                    SourceFile(relpath=rel, path=path, content_sha256=_sha(path), pack_id=self.packs.get(rel))
                )
        return out


@pytest.fixture(params=["lance", "python"])
def backend(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def layer(tmp_path: Path, backend: str) -> Layer:
    lay = Layer(tmp_path, fts_backend=backend)
    for rel, text in DOCS.items():
        lay.write(rel, text)
    return lay


def ids(hits: list[Any]) -> list[str]:
    return [h.doc_id for h in hits]


async def test_build_and_search_bilingual(layer: Layer, backend: str) -> None:
    r = layer.retriever()
    assert isinstance(r, Retriever)
    report = await r.sync(layer.sources())
    assert sorted(report.added) == sorted(DOCS)
    assert report.updated == report.removed == [] and report.unchanged == 0
    assert report.docs == 4 and report.chunks >= 4 and not report.rebuilt
    assert report.fts_backend == (FTS_LANCE if backend == "lance" else FTS_PYTHON)

    hits = await r.search("神经网络", k=3)
    assert ids(hits)[0] == "project:zh/分子.md"
    assert (await r.search("网格", k=3))[0].doc_id == "project:fem.txt"
    assert (await r.search("networks", k=3))[0].doc_id == "project:gnn.md"
    top = (await r.search("flash attention", k=2))[0]
    assert top.doc_id == "project:attention.md"
    assert top.layer is KbLayer.PROJECT and top.matched_by == ["bm25"]
    assert top.source_path == str(layer.root / "attention.md")
    assert top.heading_path == ["Attention"] and top.media_type is MediaType.MARKDOWN
    assert top.title == "Attention" and top.pack_id is None
    assert top.score == pytest.approx(1 / 61)
    assert await r.search("   ", k=3) == []
    assert await r.search("networks", k=0) == []

    status = r.status()
    assert status.exists and status.docs == 4 and not status.needs_rebuild and status.failed == 0
    assert status.embedder_model_id is None


async def test_incremental_sync_by_content_hash(layer: Layer) -> None:
    r = layer.retriever()
    await r.sync(layer.sources())
    again = await r.sync(layer.sources())
    assert not again.changed and again.unchanged == 4

    layer.write("gnn.md", "# Graph learning\n\nMessage passing networks for crystals.\n")
    (layer.root / "attention.md").unlink()
    layer.write("new.txt", "Domain decomposition preconditioners for elliptic problems.")
    rep = await r.sync(layer.sources())
    assert rep.added == ["new.txt"] and rep.updated == ["gnn.md"] and rep.removed == ["attention.md"]
    assert rep.unchanged == 2 and rep.changed
    assert all(h.doc_id != "project:attention.md" for h in await r.search("flash attention", k=3))
    assert (await r.search("crystals", k=3))[0].doc_id == "project:gnn.md"
    assert all("molecular" not in h.text for h in await r.search("molecular", k=3))
    assert (await r.search("preconditioners", k=3))[0].doc_id == "project:new.txt"

    # a pack move (same bytes, different pack) re-indexes the document
    layer.packs["new.txt"] = "pk"
    rep = await r.sync(layer.sources())
    assert rep.updated == ["new.txt"]
    hit = (await r.search("preconditioners", k=1))[0]
    assert hit.pack_id == "pk"


async def test_touching_without_change_is_not_reindexed(layer: Layer) -> None:
    r = layer.retriever()
    await r.sync(layer.sources())
    path = layer.root / "gnn.md"
    path.write_bytes(path.read_bytes())  # new mtime, same bytes
    rep = await r.sync(layer.sources())
    assert not rep.changed


async def test_filters(layer: Layer) -> None:
    layer.packs["gnn.md"] = "graphs"
    r = layer.retriever()
    await r.sync(layer.sources())
    q = "graph neural networks 神经网络"
    assert set(ids(await r.search(q, 8))) >= {"project:gnn.md", "project:zh/分子.md"}
    assert ids(await r.search(q, 8, SearchFilters(pack_ids=["graphs"]))) == ["project:gnn.md"]
    assert ids(await r.search(q, 8, SearchFilters(doc_ids=["project:zh/分子.md"]))) == ["project:zh/分子.md"]
    assert await r.search(q, 8, SearchFilters(media_types=[MediaType.PDF])) == []
    assert await r.search(q, 8, SearchFilters(pack_ids=[])) == []
    assert await r.search(q, 8, SearchFilters(layers=[KbLayer.USER])) == []
    assert await r.search(q, 8, SearchFilters(layers=[KbLayer.PROJECT]))
    # SQL quoting of odd ids
    assert await r.search(q, 8, SearchFilters(doc_ids=["x' OR '1'='1"])) == []


async def test_quotes_in_file_names(tmp_path: Path, backend: str) -> None:
    lay = Layer(tmp_path, fts_backend=backend)
    lay.write("it's notes.md", "# Q\n\nquoting apostrophes safely\n")
    r = lay.retriever()
    await r.sync(lay.sources())
    assert (await r.search("apostrophes", 1))[0].doc_id == "project:it's notes.md"
    lay.write("it's notes.md", "# Q\n\nreplaced content entirely\n")
    rep = await r.sync(lay.sources())
    assert rep.updated == ["it's notes.md"]
    assert await r.search("apostrophes", 1) == []
    (lay.root / "it's notes.md").unlink()
    rep = await r.sync(lay.sources())
    assert rep.removed == ["it's notes.md"] and rep.chunks == 0


async def test_failed_ingest_is_recorded_and_not_retried(
    tmp_path: Path, make_pdf: Callable[..., bytes], backend: str
) -> None:
    lay = Layer(tmp_path, fts_backend=backend)
    lay.write("ok.md", "fine document about meshes")
    lay.write("broken.pdf", b"%PDF-1.4 garbage")
    lay.write("bad.txt", b"\xff\xfe\xfd")
    r = lay.retriever()
    rep = await r.sync(lay.sources())
    assert set(rep.failed) == {"broken.pdf", "bad.txt"} and rep.docs == 1
    assert rep.failed["bad.txt"].code == "ingest_failed" and rep.failed["bad.txt"].args == {
        "reason": "not_utf8"
    }
    assert rep.failed["broken.pdf"].args == {"reason": "invalid_pdf"}
    assert rep.failed["bad.txt"].localized("zh-CN") == "无法读取 bad.txt：文件不是 UTF-8 编码的文本。"
    assert (
        rep.failed["broken.pdf"].localized("en")
        == "Could not read broken.pdf: the PDF file is damaged or not a PDF."
    )
    meta = r.read_meta()
    assert meta is not None and meta.docs["bad.txt"].error_reason == "not_utf8"
    assert r.status().failed == 2
    rep2 = await r.sync(lay.sources())
    assert not rep2.changed and rep2.failed == {}
    lay.write("broken.pdf", make_pdf([["Now a readable PDF about turbulence models."]]))
    rep3 = await r.sync(lay.sources())
    assert rep3.updated == ["broken.pdf"] and rep3.failed == {}
    hit = (await r.search("turbulence", 1))[0]
    assert hit.media_type is MediaType.PDF and hit.page_start == 1 and hit.page_end == 1


async def test_hybrid_search_with_embedder(layer: Layer, hash_embedder: HashEmbedder) -> None:
    r = layer.retriever(embedder=hash_embedder)
    rep = await r.sync(layer.sources())
    assert rep.embedder_model_id == hash_embedder.model_id
    assert hash_embedder.calls[0][0] == "document"
    hits = await r.search("molecular properties", 4)
    assert hits[0].doc_id == "project:gnn.md"
    assert set(hits[0].matched_by) == {"bm25", "vector"}
    assert hits[0].score == pytest.approx(2 / 61)
    assert ("query", 1) in hash_embedder.calls
    # vector-only matches still show up (no shared keyword with the query term "molecule")
    assert any("vector" in h.matched_by for h in await r.search("zzzz unrelated", 4))
    meta = json.loads(r.meta_path.read_text())
    assert meta["embedder_model_id"] == hash_embedder.model_id and meta["embedder_dimensions"] == 64


async def test_embedder_change_needs_rebuild(layer: Layer, hash_embedder: HashEmbedder) -> None:
    await layer.retriever(embedder=hash_embedder).sync(layer.sources())
    other = HashEmbedder(model_id="test:other", dimensions=32)
    r2 = layer.retriever(embedder=other)
    assert r2.needs_rebuild and r2.rebuild_reasons() == ["embedder"]
    status = r2.status()
    assert status.needs_rebuild and status.reasons == ["embedder"]
    hits = await r2.search("networks", 3)  # BM25 still works; vectors of the old model are not used
    assert hits and all(h.matched_by == ["bm25"] for h in hits)
    assert other.calls == []
    rep = await r2.sync(layer.sources())
    assert rep.rebuilt and rep.rebuild_reasons == ["embedder"] and sorted(rep.added) == sorted(DOCS)
    assert not r2.needs_rebuild
    assert "vector" in (await r2.search("networks", 3))[0].matched_by
    # no embedder is NOT a model change (regression: it used to rebuild and drop every vector)
    r3 = layer.retriever()
    assert r3.rebuild_reasons() == [] and not r3.needs_rebuild
    st = r3.status()
    assert st.embedder_missing and st.embedder_model_id == "test:other" and not st.needs_rebuild
    assert (await r3.search("networks", 3))[0].matched_by == ["bm25"]  # keyword search still works
    with pytest.raises(KbEmbedderMissing) as info:
        await r3.sync(layer.sources())
    assert info.value.details == {"layer": "project", "model_id": "test:other"}
    assert r3.read_meta().embedder_model_id == "test:other"  # type: ignore[union-attr]
    # an explicit rebuild goes keyword-only
    forced = await r3.sync(layer.sources(), rebuild=True)
    assert forced.rebuilt and forced.embedder_model_id is None and not r3.status().embedder_missing
    await r2.sync(layer.sources())  # back to vectors
    # same model id but other dimensions
    r4 = layer.retriever(embedder=HashEmbedder(model_id="test:other", dimensions=16))
    assert r4.rebuild_reasons() == ["embedder"]


async def test_other_rebuild_reasons(layer: Layer, backend: str) -> None:
    r = layer.retriever()
    assert r.rebuild_reasons() == []  # no index yet is not a reason
    await r.sync(layer.sources())
    assert layer.retriever(chunking=ChunkingOptions(max_tokens=400, overlap_tokens=50)).rebuild_reasons() == [
        "chunker"
    ]
    other_backend = "python" if backend == "lance" else "lance"
    assert layer.retriever(fts_backend=other_backend).rebuild_reasons() == ["fts_backend"]
    assert layer.retriever(fts_backend="auto").rebuild_reasons() == []
    meta = json.loads(r.meta_path.read_text())
    meta["schema_version"] = 0
    r.meta_path.write_text(json.dumps(meta))
    assert r.rebuild_reasons() == ["schema"]
    rep = await r.sync(layer.sources(), rebuild=False)
    assert rep.rebuilt and rep.rebuild_reasons == ["schema"]
    assert not r.needs_rebuild
    forced = await r.sync(layer.sources(), rebuild=True)
    assert forced.rebuilt and forced.rebuild_reasons == [] and len(forced.added) == 4


async def test_missing_table_and_corrupt_meta(layer: Layer) -> None:
    r = layer.retriever()
    await r.sync(layer.sources())
    import shutil

    name = r.table_name
    assert name.startswith("chunks_project_")
    shutil.rmtree(layer.db / f"{name}.lance")
    assert r.rebuild_reasons() == ["missing_table"]
    assert await r.search("networks", 3) == []
    rep = await r.sync(layer.sources())
    assert rep.rebuilt and "missing_table" in rep.rebuild_reasons
    assert await r.search("networks", 3)
    r.meta_path.write_text("{not json")
    assert r.read_meta() is None
    rep = await r.sync(layer.sources())
    assert len(rep.added) == 4  # rebuilt from scratch


class BadEmbedder:
    def __init__(self, mode: str) -> None:
        self.model_id = "test:bad"
        self.dimensions = 8
        self.mode = mode

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        if self.mode == "count":
            return [[0.1] * 8 for _ in range(len(texts) + 1)]
        if self.mode == "dims":
            return [[0.1] * 7 for _ in texts]
        return [[float("nan")] * 8 for _ in texts]


def _count_ingests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from orange_core.kb import retriever as retriever_mod

    real = retriever_mod.ingest_file
    seen: list[str] = []

    def counting(path: Path, **kwargs: Any) -> Any:
        seen.append(path.name)
        return real(path, **kwargs)

    monkeypatch.setattr(retriever_mod, "ingest_file", counting)
    return seen


@pytest.mark.parametrize("mode", ["count", "dims", "nan"])
async def test_a_failing_embedder_indexes_new_files_without_vectors(
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "stable content about solvers")
    good = lay.retriever(embedder=HashEmbedder(model_id="test:bad", dimensions=8))
    await good.sync(lay.sources())
    lay.write("b.md", "new content about multigrid")
    bad = lay.retriever(embedder=BadEmbedder(mode))
    rep = await bad.sync(lay.sources())  # never raises for the model: keyword rows are written
    assert rep.added == ["b.md"] and rep.vectors_pending == ["b.md"] and rep.changed
    assert rep.embed_failed is not None and rep.embed_failed.code is KbProblemCode.EMBED_FAILED
    assert rep.embed_failed.args == {"model_id": "test:bad", "count": 1}
    assert "1 file (This project)" in rep.embed_failed.localized("en")
    assert bad.status().vectors_pending == 1 and bad.status().docs == 2
    keep = lay.retriever(embedder=HashEmbedder(model_id="test:bad", dimensions=8))
    assert (await keep.search("solvers", 2))[0].doc_id == "project:a.md"
    found = {h.doc_id: h for h in await keep.search("multigrid", 2)}
    assert found["project:b.md"].matched_by == ["bm25"]  # searchable at once, by keywords
    # the model answers again: its vectors are added from the stored rows, the file is not read again
    ingested = _count_ingests(monkeypatch)
    rep2 = await keep.sync(lay.sources())
    assert rep2.vectors_added == ["b.md"] and rep2.vectors_pending == [] and rep2.embed_failed is None
    assert rep2.changed and not rep2.added and not rep2.updated and ingested == []
    assert keep.status().vectors_pending == 0 and keep.status().chunks == 2
    found = {h.doc_id: h for h in await keep.search("multigrid", 2)}
    assert "vector" in found["project:b.md"].matched_by
    assert len(_chunk_ids(keep)) == len(set(_chunk_ids(keep))) == 2
    assert not (await keep.sync(lay.sources())).changed  # nothing left to do


async def test_a_rebuild_with_a_failing_embedder_stays_keyword_searchable(tmp_path: Path) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "content about solvers")
    await lay.retriever().sync(lay.sources())
    bad = lay.retriever(embedder=BadEmbedder("dims"))
    rep = await bad.sync(lay.sources())  # full rebuild (embedder changed): rows without vectors
    assert rep.rebuilt and rep.vectors_pending == ["a.md"] and rep.embed_failed is not None
    meta = bad.read_meta()
    assert meta is not None and meta.embedder_model_id == "test:bad" and meta.docs["a.md"].vectors_pending
    assert (await bad.search("solvers", 1))[0].doc_id == "project:a.md"
    assert (await lay.retriever().search("solvers", 1))[0].doc_id == "project:a.md"


async def test_rows_lost_by_an_interrupted_write_are_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "content about solvers")
    emb = HashEmbedder(model_id="test:flaky", dimensions=8)
    real_embed = emb.embed

    async def down(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        raise ConnectionError("offline")

    emb.embed = down  # type: ignore[method-assign]
    r = lay.retriever(embedder=emb)
    assert (await r.sync(lay.sources())).vectors_pending == ["a.md"]
    table = r._open_table()
    assert table is not None
    table.delete("doc_id = 'project:a.md'")  # as if a catch-up stopped between delete and add
    emb.embed = real_embed  # type: ignore[method-assign]
    ingested = _count_ingests(monkeypatch)
    rep = await r.sync(lay.sources())
    assert rep.updated == ["a.md"] and ingested == ["a.md"] and rep.vectors_pending == []
    assert (await r.search("solvers", 1))[0].doc_id == "project:a.md"


async def test_embedding_stops_at_the_first_failing_batch(tmp_path: Path) -> None:
    from orange_core.kb.retriever import EMBED_BATCH

    lay = Layer(tmp_path)
    for i in range(6):
        paragraphs = (f"Paragraph {j} of document {i} about solvers." for j in range(EMBED_BATCH))
        lay.write(f"d{i}.md", "\n\n".join(paragraphs))
    emb = HashEmbedder(model_id="test:flaky", dimensions=8)
    calls: list[int] = []

    async def down(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        calls.append(len(texts))
        raise TimeoutError("rate limited")

    emb.embed = down  # type: ignore[method-assign]
    r = lay.retriever(embedder=emb, chunking=ChunkingOptions(max_tokens=32, overlap_tokens=0))
    rep = await r.sync(lay.sources())
    assert len(calls) == 1 and rep.vectors_pending == [f"d{i}.md" for i in range(6)]
    assert r.status().chunks > EMBED_BATCH
    # for a while, search does not call the model that just failed
    assert (await r.search("solvers", 2)) and len(calls) == 1


async def test_partial_vector_recovery_stores_each_successful_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.kb.retriever import EMBED_BATCH

    lay = Layer(tmp_path, fts_backend="python")
    lay.write("a.md", "stored rows are used instead of reading this source again")
    count = 2 * EMBED_BATCH + 21
    document = Document(
        doc_id="project:a.md",
        layer=KbLayer.PROJECT,
        relpath="a.md",
        media_type=MediaType.MARKDOWN,
        content_sha256="unused",
    )
    chunks = [
        Chunk(
            chunk_id=f"project:a.md#{i:04d}",
            doc_id="project:a.md",
            ordinal=i,
            text=f"Paragraph {i} about solver variant {i}.",
        )
        for i in range(count)
    ]
    monkeypatch.setattr("orange_core.kb.retriever.ingest_file", lambda *args, **kwargs: (document, chunks))
    emb = HashEmbedder(model_id="test:partial", dimensions=8)
    calls: list[int] = []
    embedded: list[str] = []

    async def fail_every_second_batch(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        calls.append(len(texts))
        if len(calls) % 2 == 0:
            raise TimeoutError("rate limited")
        embedded.extend(texts)
        return [emb.vector(text) for text in texts]

    emb.embed = fail_every_second_batch  # type: ignore[method-assign]
    r = lay.retriever(embedder=emb)
    first = await r.sync(lay.sources())
    assert first.vectors_pending == ["a.md"] and calls == [EMBED_BATCH, EMBED_BATCH]

    second = await r.sync(lay.sources())
    assert calls[2:] == [EMBED_BATCH, 21]
    assert second.vectors_added == ["a.md"] and second.vectors_pending == ["a.md"]
    assert second.embed_failed is not None
    table = r._open_table()
    assert table is not None
    rows = table.search().select(["vector"]).limit(2 * EMBED_BATCH + 21).to_list()
    assert sum(row["vector"] is not None for row in rows) == 2 * EMBED_BATCH

    third = await r.sync(lay.sources())
    assert calls[4:] == [21]
    assert third.vectors_added == ["a.md"] and third.vectors_pending == []
    assert len(embedded) == len(set(embedded)) == 2 * EMBED_BATCH + 21


async def test_a_failed_vector_write_keeps_the_passages_and_the_paid_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = Layer(tmp_path, fts_backend="python")
    lay.write("a.md", "# A\n\nalpha beta gamma\n")
    emb = HashEmbedder(model_id="test:disk", dimensions=8)
    real = emb.embed
    down = True

    async def embed(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        if down:
            raise TimeoutError("offline")
        return await real(texts, kind=kind)

    emb.embed = embed  # type: ignore[method-assign]
    r = lay.retriever(embedder=emb)
    assert (await r.sync(lay.sources())).vectors_pending == ["a.md"]
    down = False

    class DiskFull:
        def __init__(self, table: object) -> None:
            self._table = table

        def __getattr__(self, name: str) -> object:
            if name in ("add", "merge_insert"):
                raise OSError("no space left on device")
            return getattr(self._table, name)

    open_table = r._open_table
    with monkeypatch.context() as patch:
        patch.setattr(r, "_open_table", lambda *args: DiskFull(open_table(*args)))
        with pytest.raises(KbIndexError):
            await r.sync(lay.sources())
    table = r._open_table()
    assert table is not None and table.count_rows() == 1  # still there, found by keywords
    done = await r.sync(lay.sources())
    assert done.vectors_added == ["a.md"] and done.vectors_pending == []
    table = r._open_table()
    assert table is not None and table.count_rows() == 1


async def test_icu_index_failure_falls_back_to_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "基于图神经网络的分子性质预测")

    def boom(self: LanceRetriever, table: Any) -> None:
        raise RuntimeError("icu tokenizer not available")

    monkeypatch.setattr(LanceRetriever, "_create_fts_index", boom)
    r = lay.retriever()
    rep = await r.sync(lay.sources())
    assert rep.fts_backend == FTS_PYTHON and r.status().fts_backend == FTS_PYTHON
    assert (await r.search("神经网络", 1))[0].doc_id == "project:a.md"
    strict = Layer(tmp_path / "strict", fts_backend="lance")
    strict.write("a.md", "text")
    with pytest.raises(KbIndexError):
        await strict.retriever().sync(strict.sources())


async def test_lance_query_failure_falls_back(
    layer: Layer, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if backend != "lance":
        pytest.skip("only the LanceDB backend runs native FTS queries")
    r = layer.retriever()
    await r.sync(layer.sources())
    real_open = r._open_table

    class Broken:
        def __init__(self, table: Any) -> None:
            self._t = table

        def __getattr__(self, name: str) -> Any:
            return getattr(self._t, name)

        def search(self, *args: Any, **kwargs: Any) -> Any:
            if kwargs.get("query_type") == "fts":
                raise RuntimeError("fts broken")
            return self._t.search(*args, **kwargs)

    monkeypatch.setattr(r, "_open_table", lambda name=None: Broken(real_open(name)))
    assert (await r.search("神经网络", 2))[0].doc_id == "project:zh/分子.md"


async def test_clear_and_empty_layer(tmp_path: Path) -> None:
    lay = Layer(tmp_path)
    r = lay.retriever()
    assert await r.search("anything", 3) == []
    assert not r.status().exists
    rep = await r.sync([])
    assert rep.docs == 0 and not rep.rebuilt
    assert r.status().exists and await r.search("anything", 3) == []
    lay.write("x.md", "something searchable")
    await r.sync(lay.sources())
    r.clear()
    assert not r.meta_path.exists() and await r.search("searchable", 3) == []


def test_rrf_fuse() -> None:
    fused = rrf_fuse([("bm25", ["a", "b", "c"]), ("vector", ["c", "a", "d"])])
    order = [x[0] for x in fused]
    assert order[0] == "a"  # 1/61 + 1/62
    assert set(order) == {"a", "b", "c", "d"}
    scores = {i: s for i, s, _ in fused}
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["d"] == pytest.approx(1 / 63)
    assert dict((i, r) for i, _, r in fused)["c"] == ["bm25", "vector"]
    # duplicates inside one list count once; ties broken by id
    dup = rrf_fuse([("x", ["b", "b", "a"])])
    assert [i for i, _, _ in dup] == ["b", "a"]
    tie = rrf_fuse([("x", ["b"]), ("y", ["a"])])
    assert [i for i, _, _ in tie] == ["a", "b"]
    assert rrf_fuse([]) == []


async def test_concurrent_syncs_do_not_deadlock(tmp_path: Path) -> None:
    import asyncio

    lay = Layer(tmp_path)
    for i in range(6):
        lay.write(f"d{i}.md", f"# D{i}\n\nDocument number {i} about sparse solvers.\n")
    a, b = lay.retriever(), lay.retriever()
    ra, rb = await asyncio.wait_for(asyncio.gather(a.sync(lay.sources()), b.sync(lay.sources())), timeout=60)
    assert sorted([len(ra.added), len(rb.added)]) == [0, 6]  # the second one found the work done
    assert a.status().docs == 6


async def test_lock_timeout_raises_index_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from filelock import FileLock
    from orange_core.kb import retriever as retriever_mod

    lay = Layer(tmp_path)
    lay.write("a.md", "text")
    r = lay.retriever()
    monkeypatch.setattr(retriever_mod, "_LOCK_TIMEOUT_S", 0.2)
    holder = FileLock(str(r.lock_path), thread_local=False)
    r.db_dir.mkdir(parents=True, exist_ok=True)
    holder.acquire()
    try:
        with pytest.raises(KbIndexError) as info:
            await r.sync(lay.sources())
        assert "busy" in info.value.message
    finally:
        holder.release()
    assert (await r.sync(lay.sources())).added == ["a.md"]


async def test_query_embedding_failure_degrades_to_bm25(tmp_path: Path) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "keyword search still works")
    emb = HashEmbedder(model_id="test:flaky", dimensions=8)
    r = lay.retriever(embedder=emb)
    await r.sync(lay.sources())

    async def down(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        raise ConnectionError("embedding service unreachable")

    emb.embed = down  # type: ignore[method-assign]
    hits = await r.search("keyword", 2)
    assert hits[0].doc_id == "project:a.md" and hits[0].matched_by == ["bm25"]


# --- regressions (review round 2) -------------------------------------------------------------


def _table_names(db: Path) -> list[str]:
    return sorted(p.stem for p in db.glob("*.lance"))


def _chunk_ids(r: LanceRetriever) -> list[str]:
    table = r._open_table()
    assert table is not None
    return sorted(table.to_arrow().column("chunk_id").to_pylist())


async def test_one_bad_file_never_aborts_a_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: an AttributeError from pypdf escaped sync() and nothing in the layer was indexed."""
    lay = Layer(tmp_path)
    lay.write("good.md", "# Good\n\nfinite element method notes\n")
    lay.write("broken.pdf", (Path(__file__).parent / "data" / "malformed_attributeerror.pdf").read_bytes())
    r = lay.retriever()
    rep = await r.sync(lay.sources())
    assert set(rep.failed) == {"broken.pdf"} and rep.added == ["broken.pdf", "good.md"]
    assert (await r.search("finite element", 1))[0].doc_id == "project:good.md"
    # any unexpected exception of the ingester is a per-file failure too
    from orange_core.kb import retriever as retriever_mod

    real = retriever_mod.ingest_file

    def flaky(path: Path, **kwargs: Any) -> Any:
        if path.name == "odd.md":
            raise RecursionError("maximum recursion depth exceeded")
        return real(path, **kwargs)

    monkeypatch.setattr(retriever_mod, "ingest_file", flaky)
    lay.write("odd.md", "x")
    lay.write("fine.md", "# Fine\n\nspectral methods\n")
    rep2 = await r.sync(lay.sources())
    assert set(rep2.failed) == {"odd.md"} and rep2.failed["odd.md"].args == {"reason": "error"}
    assert (await r.search("spectral", 1))[0].doc_id == "project:fine.md"


async def test_interrupted_incremental_sync_is_replayed_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: rows added before an interruption (Ctrl-C during index creation) were added
    again by the next sync, and edited text stayed searchable under the same chunk id."""
    lay = Layer(tmp_path, fts_backend="auto")
    lay.write("a.md", "# T\n\nneural network training\n")
    r = lay.retriever()
    await r.sync(lay.sources())
    lay.write("b.md", "# U\n\nzebra quagga version one\n")
    real = LanceRetriever._create_fts_index

    def interrupted(self: LanceRetriever, table: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(LanceRetriever, "_create_fts_index", interrupted)
    with pytest.raises(KeyboardInterrupt):
        await r.sync(lay.sources())
    monkeypatch.setattr(LanceRetriever, "_create_fts_index", real)
    lay.write("b.md", "# U\n\nokapi giraffe version two\n")  # edited before the next refresh
    rep = await r.sync(lay.sources())
    assert rep.added == ["b.md"]
    assert await r.search("zebra quagga", 5) == []
    assert (await r.search("okapi giraffe", 1))[0].doc_id == "project:b.md"
    ids = _chunk_ids(r)
    assert len(ids) == len(set(ids)) == 2


async def test_failure_after_add_does_not_duplicate_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = Layer(tmp_path, fts_backend="lance")
    lay.write("a.md", "# T\n\nneural network training\n")
    r = lay.retriever()
    await r.sync(lay.sources())
    lay.write("b.md", "# U\n\ngraph neural operators\n")
    real = LanceRetriever._create_fts_index

    def boom(self: LanceRetriever, table: Any) -> None:
        raise RuntimeError("transient FTS failure")

    monkeypatch.setattr(LanceRetriever, "_create_fts_index", boom)
    with pytest.raises(KbIndexError):
        await r.sync(lay.sources())
    monkeypatch.setattr(LanceRetriever, "_create_fts_index", real)
    await r.sync(lay.sources())
    ids = _chunk_ids(r)
    assert len(ids) == len(set(ids)) == 2


@pytest.mark.parametrize("exc", [RuntimeError("index build failed"), KeyboardInterrupt()])
async def test_failed_rebuild_keeps_the_previous_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    """Regression: a full rebuild dropped the old table and meta first, so a failure left no index."""
    lay = Layer(tmp_path, fts_backend="lance")
    lay.write("a.md", "# T\n\nneural network training\n")
    r = lay.retriever()
    await r.sync(lay.sources())
    before = r.read_meta()
    assert before is not None and await r.search("neural", 3)

    def boom(self: LanceRetriever, table: Any) -> None:
        raise exc

    monkeypatch.setattr(LanceRetriever, "_create_fts_index", boom)
    with pytest.raises((KbIndexError, KeyboardInterrupt)):
        await r.sync(lay.sources(), rebuild=True)
    monkeypatch.undo()
    after = r.read_meta()
    assert after is not None and after.table == before.table and after.index_id == before.index_id
    assert (await r.search("neural", 3))[0].doc_id == "project:a.md"
    assert _table_names(lay.db) == [before.table]  # the half-built table was dropped
    # a successful rebuild switches tables and removes the old one
    rep = await r.sync(lay.sources(), rebuild=True)
    new = r.read_meta()
    assert rep.rebuilt and new is not None and new.table != before.table and new.index_id != before.index_id
    assert _table_names(lay.db) == [new.table]
    assert (await r.search("neural", 3))[0].doc_id == "project:a.md"


async def test_orphan_tables_of_interrupted_builds_are_removed(tmp_path: Path) -> None:
    lay = Layer(tmp_path)
    lay.write("a.md", "content about solvers")
    r = lay.retriever()
    await r.sync(lay.sources())
    import shutil

    current = r.table_name
    shutil.copytree(lay.db / f"{current}.lance", lay.db / "chunks_project_deadbeefdeadbeef.lance")
    shutil.copytree(lay.db / f"{current}.lance", lay.db / "chunks_project.lance")  # a legacy table
    other_layer = LanceRetriever(lay.db, KbLayer.USER, lay.root)
    await other_layer.sync(lay.sources())  # shares the folder; must never be touched
    user_table = other_layer.table_name
    await r.sync(lay.sources(), rebuild=True)
    assert _table_names(lay.db) == sorted([r.table_name, user_table])
    r.clear()
    assert _table_names(lay.db) == [user_table] and r.read_meta() is None


async def test_bm25_cache_follows_a_rebuild_by_another_retriever(tmp_path: Path) -> None:
    """Regression: the fallback BM25 cache was keyed on (table version, meta path); a rebuild
    recreated the table with the same version number and a long-lived server served old rows."""
    lay = Layer(tmp_path, fts_backend="python")
    f = lay.write("a.md", "# T\n\nalpha beta gamma\n")
    server, cli = lay.retriever(), lay.retriever()
    await cli.sync(lay.sources())
    assert (await server.search("alpha", 3))[0].doc_id == "project:a.md"
    f.write_text("# T\n\ndelta epsilon zeta\n")
    await cli.sync(lay.sources(), rebuild=True)
    assert await server.search("alpha", 3) == []
    assert (await server.search("epsilon", 3))[0].doc_id == "project:a.md"


async def test_embedder_errors_are_wrapped(tmp_path: Path) -> None:
    """Regression: a ConnectionError from the embedder escaped sync() unwrapped. Its text (which may
    hold an endpoint or a key) never reaches a problem or an error."""
    lay = Layer(tmp_path)
    lay.write("a.md", "hello world")
    emb = HashEmbedder(model_id="test:down", dimensions=8)

    async def down(texts: list[str], *, kind: str = "document") -> list[list[float]]:
        raise ConnectionError("https://user:secret@embeddings.example/v1 unreachable")

    emb.embed = down  # type: ignore[method-assign]
    r = lay.retriever(embedder=emb)
    rep = await r.sync(lay.sources())
    problem = rep.embed_failed
    assert problem is not None and problem.args == {"model_id": "test:down", "count": 1}
    assert "ConnectionError" in problem.message
    for text in (problem.message, problem.localized("en"), problem.localized("zh-CN")):
        assert "secret" not in text
    meta = r.read_meta()
    assert meta is not None and meta.docs["a.md"].vectors_pending
    with pytest.raises(KbIndexError) as info:
        await r._embed(["hello"], "query")
    assert info.value.code == "kb.index_failed"
    assert info.value.details == {"model_id": "test:down", "error": "ConnectionError"}
    assert "secret" not in info.value.message


async def test_sync_and_search_do_not_block_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: LanceDB writes and searches ran on the event-loop thread."""
    import threading

    lay = Layer(tmp_path)
    lay.write("a.md", "# T\n\nneural network training\n")
    r = lay.retriever()
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}
    real_write, real_kw = LanceRetriever._write_locked, LanceRetriever._keyword_search

    def write(self: LanceRetriever, *args: Any, **kwargs: Any) -> Any:
        seen["write"] = threading.get_ident()
        return real_write(self, *args, **kwargs)

    def keyword(self: LanceRetriever, *args: Any, **kwargs: Any) -> Any:
        seen["search"] = threading.get_ident()
        return real_kw(self, *args, **kwargs)

    monkeypatch.setattr(LanceRetriever, "_write_locked", write)
    monkeypatch.setattr(LanceRetriever, "_keyword_search", keyword)
    await r.sync(lay.sources())
    assert await r.search("neural", 1)
    assert seen["write"] != loop_thread and seen["search"] != loop_thread


async def test_search_follows_a_concurrent_rebuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A search that read the metadata just before another process switched tables retries once."""
    lay = Layer(tmp_path, fts_backend="python")
    lay.write("a.md", "# T\n\nalpha beta gamma\n")
    r = lay.retriever()
    await r.sync(lay.sources())
    stale = r.read_meta()
    await lay.retriever().sync(lay.sources(), rebuild=True)  # drops the table `stale` points at
    real = LanceRetriever.read_meta
    calls = {"n": 0}

    def first_stale(self: LanceRetriever) -> Any:
        calls["n"] += 1
        return stale if calls["n"] == 1 else real(self)

    monkeypatch.setattr(LanceRetriever, "read_meta", first_stale)
    assert (await r.search("alpha", 1))[0].doc_id == "project:a.md"
    assert calls["n"] >= 2
