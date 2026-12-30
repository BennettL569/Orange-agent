from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.errors import PermissionDenied, ReadOnlyWorkspace
from orange_core.events import Actor
from orange_core.i18n import t
from orange_core.kb.errors import (
    KbFileExists,
    KbNoWorkspace,
    KbPackExists,
    KbPackInvalid,
    KbUnsupportedFile,
)
from orange_core.kb.lock import read_kb_lock
from orange_core.kb.model import KbLayer, KbScope
from orange_core.kb.retriever import Retriever, SearchFilters
from orange_core.kb.service import (
    LAYER_BOOST,
    KnowledgeBase,
    read_builtin_kb_manifest,
    write_builtin_kb_manifest,
)
from orange_core.kb.testing import HashEmbedder
from orange_core.workspace import Workspace, open_workspace


def make_pack(
    root: Path, pack_id: str = "fem-basics", version: str = "1.0.0", docs: dict[str, str] | None = None
) -> Path:
    pack = root / f"src-{pack_id}"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "kbpack.toml").write_text(
        f'id = "{pack_id}"\nname = "Pack {pack_id}"\nversion = "{version}"\nlicense = "CC0-1.0"\n'
        'source = "test"\n[description]\nen = "Test pack"\nzh = "测试包"\n',
        encoding="utf-8",
    )
    for rel, text in (
        docs or {"notes/fem.md": "# FEM\n\nThe finite element method discretizes PDEs on a mesh.\n"}
    ).items():
        path = pack / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (pack / ".hidden.md").write_text("never copied")
    return pack


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def events_of(ws: Workspace, prefix: str = "kb.") -> list:
    return [e for e in ws.events.read_all() if e.type.startswith(prefix)]


def test_layers_and_paths(workspace: Workspace, orange_home: Path, tmp_path: Path) -> None:
    kb = KnowledgeBase(workspace)
    assert isinstance(kb, Retriever)
    assert kb.layers() == [KbLayer.PROJECT, KbLayer.REFERENCES, KbLayer.USER, KbLayer.BUILTIN]
    assert kb.layer_root(KbLayer.PROJECT) == workspace.paths.knowledge
    # fetched reference full texts: their own layer of the workspace, with their own index
    assert kb.layer_root(KbLayer.REFERENCES) == workspace.root / workspace.paths.references_parsed
    assert kb.index_dir(KbLayer.REFERENCES) == workspace.paths.index / "kb-references"
    assert kb.layer_root("user") == orange_home / "knowledge"
    assert kb.index_dir(KbLayer.PROJECT) == workspace.paths.index / "kb"
    # the shared layers keep one index folder per embedder ("keyword" without one)
    assert kb.index_dir(KbLayer.USER) == orange_home / "cache" / "index" / "kb" / "keyword"
    hashed = KnowledgeBase(workspace, embedder=HashEmbedder())
    assert hashed.index_dir(KbLayer.USER).parent == orange_home / "cache" / "index" / "kb"
    assert hashed.index_dir(KbLayer.USER).name.startswith("test-hash-embedder-v1-")
    assert hashed.index_dir(KbLayer.PROJECT) == workspace.paths.index / "kb"
    assert kb.retriever(KbLayer.USER) is kb.retriever("user")
    assert KbLayer.SESSION not in kb.layers()  # only a session view has it
    bare = KnowledgeBase(builtin_root=tmp_path / "builtin")
    assert bare.layers() == [KbLayer.USER, KbLayer.BUILTIN]
    assert bare.layer_root(KbLayer.BUILTIN) == tmp_path / "builtin"
    with pytest.raises(KbNoWorkspace):
        bare.index_dir(KbLayer.PROJECT)
    with pytest.raises(KbNoWorkspace):
        bare.add_files([tmp_path / "x.md"], KbScope.PROJECT)
    assert bare.read_lock() is None
    with pytest.raises(KbNoWorkspace):
        bare.write_lock()


def test_add_files(
    workspace: Workspace, tmp_path: Path, write: Callable[..., Path], make_pdf: Callable[..., bytes]
) -> None:
    kb = KnowledgeBase(workspace, actor=Actor.user("cli"))
    a = write(tmp_path / "in" / "a.md", "# A\n\nalpha")
    b = write(tmp_path / "in" / "paper.pdf", make_pdf([["beta"]]))
    folder = tmp_path / "in" / "folder"
    write(folder / "x.txt", "x")
    write(folder / "sub" / "y.md", "y")
    write(folder / "ignore.docx", b"PK")
    dests = kb.add_files([a, b, folder], "project", subdir="lit")
    root = workspace.paths.knowledge
    assert set(dests) == {
        root / "lit/a.md",
        root / "lit/paper.pdf",
        root / "lit/folder/sub/y.md",
        root / "lit/folder/x.txt",
    }
    assert dests[:2] == [root / "lit/a.md", root / "lit/paper.pdf"]  # input order kept
    assert not (root / "lit/folder/ignore.docx").exists()
    ev = events_of(workspace)
    assert [e.type for e in ev] == ["kb.files_added"]
    assert ev[0].actor == Actor.user("cli") and ev[0].subject == "project"
    assert ev[0].data["count"] == 4 and "lit/a.md" in ev[0].data["files"]
    assert workspace.state.kb.files_added == {"project": 4}

    # identical again: no copy, no event
    kb.add_files([a], "project", subdir="lit")
    assert len(events_of(workspace)) == 1
    # different content with the same name: refused before anything is copied
    a2 = write(tmp_path / "other" / "a.md", "different")
    new = write(tmp_path / "other" / "new.md", "new")
    with pytest.raises(KbFileExists):
        kb.add_files([new, a2], "project", subdir="lit")
    assert not (root / "lit/new.md").exists()
    kb.add_files([a2], "project", subdir="lit", overwrite=True)
    assert (root / "lit/a.md").read_text() == "different"

    twin = write(tmp_path / "twin" / "a.md", "another a.md")
    with pytest.raises(KbFileExists):
        kb.add_files([write(tmp_path / "solo" / "a.md", "solo"), twin], "project", subdir="twins")
    assert not (root / "twins").exists()
    with pytest.raises(KbUnsupportedFile):
        kb.add_files([write(tmp_path / "x.docx", b"PK")], "project")
    with pytest.raises(KbUnsupportedFile):
        kb.add_files([tmp_path / "missing.md"], "project")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(KbUnsupportedFile):
        kb.add_files([empty], "project")
    for bad in ("../escape", "/abs", ".hidden", "a/../../b"):
        with pytest.raises(PermissionDenied):
            kb.add_files([a], "project", subdir=bad)


def test_add_files_user_scope_without_workspace(
    orange_home: Path, tmp_path: Path, write: Callable[..., Path]
) -> None:
    kb = KnowledgeBase()
    f = write(tmp_path / "n.md", "user note")
    assert kb.add_files([f], KbScope.USER) == [orange_home / "knowledge" / "n.md"]


def test_add_pack(workspace: Workspace, tmp_path: Path) -> None:
    kb = KnowledgeBase(workspace)
    src = make_pack(tmp_path)
    info = kb.add_pack(src)
    dest = workspace.paths.knowledge / "fem-basics"
    assert info.path == dest and info.layer is KbLayer.PROJECT and info.relpath == "fem-basics"
    assert info.files == 1 and info.content_sha256 and info.version == "1.0.0"
    assert (dest / "notes" / "fem.md").is_file() and not (dest / ".hidden.md").exists()
    ev = events_of(workspace)
    assert [e.type for e in ev] == ["kb.pack_added"]
    assert ev[0].subject == "fem-basics"
    assert ev[0].data == {
        "pack_id": "fem-basics",
        "layer": "project",
        "name": "Pack fem-basics",
        "version": "1.0.0",
        "path": "fem-basics",
        "content_sha256": info.content_sha256,
        "license": "CC0-1.0",
        "source": "test",
        "replaced": False,
    }
    rec = workspace.state.kb.packs["project/fem-basics"]
    assert rec.version == "1.0.0" and rec.revision == 1
    lock = read_kb_lock(workspace.paths.kb_lock)
    assert lock is not None and [p.id for p in lock.packs] == ["fem-basics"]
    assert lock.packs[0].content_sha256 == info.content_sha256

    with pytest.raises(KbPackExists):
        kb.add_pack(src)
    upgraded = make_pack(tmp_path / "v2", version="2.0.0", docs={"fem.md": "# FEM v2\n\nnew"})
    info2 = kb.add_pack(upgraded / "kbpack.toml", replace=True)
    assert info2.version == "2.0.0" and not (dest / "notes").exists()
    assert events_of(workspace)[-1].data["replaced"] is True
    assert workspace.state.kb.packs["project/fem-basics"].revision == 2
    assert read_kb_lock(workspace.paths.kb_lock).packs[0].version == "2.0.0"  # type: ignore[union-attr]

    # a pack already in place (dropped in by hand) is registered without copying
    in_place = workspace.paths.knowledge / "manual"
    in_place.mkdir()
    (in_place / "kbpack.toml").write_text('id = "manual"\nname = "M"\nversion = "0.1"\n')
    assert kb.add_pack(in_place).path == in_place
    assert workspace.state.kb.packs["project/manual"].version == "0.1"


def test_add_pack_errors(workspace: Workspace, tmp_path: Path) -> None:
    kb = KnowledgeBase(workspace)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "kbpack.toml").write_text('id = "Bad Id"\nname = "x"\nversion = "1"\n')
    with pytest.raises(KbPackInvalid):
        kb.add_pack(bad)
    with pytest.raises(KbPackInvalid):
        kb.add_pack(tmp_path / "nothing-here")
    # a pack folder that contains the knowledge folder itself
    (workspace.root / "kbpack.toml").write_text('id = "ws"\nname = "ws"\nversion = "1"\n')
    with pytest.raises(KbPackInvalid):
        kb.add_pack(workspace.root)
    assert events_of(workspace) == []


async def test_refresh_search_and_events(
    workspace: Workspace, orange_home: Path, tmp_path: Path, write: Callable[..., Path]
) -> None:
    kb = KnowledgeBase(workspace)
    kb.add_pack(make_pack(tmp_path))
    write(workspace.paths.knowledge / "loose.md", "# Loose\n\nAdaptive mesh refinement for turbulence.\n")
    write(workspace.paths.knowledge / "zh.txt", "基于图神经网络的分子性质预测")
    write(
        orange_home / "knowledge" / "user-notes.md", "# Mine\n\nMultigrid solvers converge fast on meshes.\n"
    )
    write(workspace.paths.knowledge / "badpack" / "kbpack.toml", "not = [valid")
    write(workspace.paths.knowledge / "badpack" / "doc.md", "loose because the manifest is broken")

    report = await kb.refresh()
    assert {r.layer for r in report.layers} == {KbLayer.PROJECT, KbLayer.USER}
    totals = report.totals()
    assert totals["added"] == 5 and totals["failed"] == 0
    bad = next(p for p in report.problems if p.path == "badpack/kbpack.toml")
    assert bad.code == "pack_invalid" and bad.layer is KbLayer.PROJECT
    assert bad.localized("zh-CN") == "知识库包清单 badpack/kbpack.toml 无效，旁边的文件按零散文件建立索引。"
    assert "badpack/kbpack.toml" in str(bad)
    assert report.changed
    assert not report.lock_written  # written by add_pack already; indexing does not change it
    assert workspace.paths.kb_lock.is_file()
    assert report.summary("en").startswith("Indexed 5 documents")
    assert report.summary("zh-CN").startswith("已索引 5 个文档")
    indexed = events_of(workspace, "kb.indexed")
    assert {e.subject for e in indexed} == {"project", "user"}
    proj = next(e for e in indexed if e.subject == "project")
    assert (
        proj.data["added"] == 4 and proj.data["rebuilt"] is False and proj.data["embedder_model_id"] is None
    )
    assert workspace.state.kb.indexed["project"]["chunks"] >= 4
    assert workspace.state.kb.index_runs == 2

    hits = await kb.search("finite element mesh", 5)
    pack_hit = next(h for h in hits if h.pack_id == "fem-basics")
    assert pack_hit.source_path == str(workspace.paths.knowledge / "fem-basics" / "notes" / "fem.md")
    assert (await kb.search("神经网络", 3))[0].doc_id == "project:zh.txt"
    user_hit = (await kb.search("multigrid", 3))[0]
    assert user_hit.layer is KbLayer.USER and user_hit.score == pytest.approx(LAYER_BOOST[KbLayer.USER] / 61)
    assert await kb.search("multigrid", 3, SearchFilters(layers=[KbLayer.PROJECT])) == []
    assert await kb.search("", 3) == [] and await kb.search("mesh", 0) == []

    # nothing changed: no new events, lock untouched
    again = await kb.refresh()
    assert not again.changed and not again.lock_written
    assert len(events_of(workspace, "kb.indexed")) == 2
    # only the project layer
    write(workspace.paths.knowledge / "loose.md", "# Loose\n\nchanged text about spectral methods\n")
    only = await kb.refresh([KbLayer.PROJECT])
    assert [r.layer for r in only.layers] == [KbLayer.PROJECT] and only.layers[0].updated == ["loose.md"]


async def test_nearest_layer_boost_and_dedupe(
    workspace: Workspace, orange_home: Path, write: Callable[..., Path]
) -> None:
    kb = KnowledgeBase(workspace)
    same = "# Shared\n\nSpectral element methods for incompressible flow.\n"
    write(workspace.paths.knowledge / "shared.md", same)
    write(orange_home / "knowledge" / "shared.md", same)
    write(
        orange_home / "knowledge" / "other.md",
        "# Other\n\nSpectral element methods for incompressible flow at scale.\n",
    )
    await kb.refresh()
    hits = await kb.search("spectral element incompressible", 5)
    shared = [h for h in hits if h.text.startswith("# Shared")]
    assert len(shared) == 1 and shared[0].layer is KbLayer.PROJECT  # deduplicated, nearest kept
    assert hits[0].layer is KbLayer.PROJECT
    assert hits[0].score == pytest.approx(LAYER_BOOST[KbLayer.PROJECT] / 61)


async def test_embedder_switch_rebuilds_and_updates_lock(
    workspace: Workspace, write: Callable[..., Path]
) -> None:
    write(
        workspace.paths.knowledge / "a.md", "# A\n\nReduced-order models for fluid-structure interaction.\n"
    )
    kb1 = KnowledgeBase(workspace, embedder=HashEmbedder("test:e1", 32))
    await kb1.refresh()
    lock = read_kb_lock(workspace.paths.kb_lock)
    assert lock is not None and lock.embedder is not None and lock.embedder.model_id == "test:e1"
    hit = (await kb1.search("reduced order models", 2))[0]
    assert set(hit.matched_by) == {"bm25", "vector"}

    kb2 = KnowledgeBase(workspace, embedder=HashEmbedder("test:e2", 48))
    assert kb2.needs_rebuild
    assert [s.reasons for s in kb2.status() if s.layer is KbLayer.PROJECT] == [["embedder"]]
    report = await kb2.refresh()
    proj = next(r for r in report.layers if r.layer is KbLayer.PROJECT)
    assert proj.rebuilt and proj.rebuild_reasons == ["embedder"]
    ev = events_of(workspace, "kb.indexed")[-1]
    assert ev.data["rebuilt"] is True and ev.data["rebuild_reasons"] == ["embedder"]
    assert ev.data["embedder_model_id"] == "test:e2"
    assert read_kb_lock(workspace.paths.kb_lock).embedder.model_id == "test:e2"  # type: ignore[union-attr]
    assert not kb2.needs_rebuild


async def test_builtin_layer(tmp_path: Path, orange_home: Path) -> None:
    builtin = tmp_path / "builtin"
    pack = make_pack(
        builtin, pack_id="core-terms", docs={"terms.md": "# Terms\n\nUncertainty quantification basics.\n"}
    )
    pack.rename(builtin / "core-terms")
    kb = KnowledgeBase(builtin_root=builtin)
    report = await kb.refresh()
    assert [r.layer for r in report.layers] == [KbLayer.BUILTIN]
    hit = (await kb.search("uncertainty quantification", 1))[0]
    assert hit.layer is KbLayer.BUILTIN and hit.pack_id == "core-terms"
    assert [p.id for p in kb.list_packs()] == ["core-terms"]
    assert not report.lock_written  # no workspace, no lock
    # builtin content disappears (e.g. an Orange upgrade dropped it): the index is cleaned up
    import shutil

    shutil.rmtree(builtin)
    report2 = await kb.refresh()
    assert report2.layers[0].removed == ["core-terms/terms.md"]
    assert await kb.search("uncertainty", 1) == []


def test_list_packs_and_lock(workspace: Workspace, orange_home: Path, tmp_path: Path) -> None:
    kb = KnowledgeBase(workspace)
    kb.add_pack(make_pack(tmp_path / "p", pack_id="proj-pack"))
    kb.add_pack(make_pack(tmp_path / "u", pack_id="user-pack"), KbScope.USER)
    packs = kb.list_packs()
    assert [(p.layer, p.id) for p in packs] == [(KbLayer.PROJECT, "proj-pack"), (KbLayer.USER, "user-pack")]
    assert all(p.content_sha256 is None for p in packs)
    assert all(p.content_sha256 for p in kb.list_packs(with_hash=True))
    lock = kb.lock()
    assert lock.embedder is None and lock.index.chunker.startswith("md-heading-v2")
    assert {(p.layer, p.id) for p in lock.packs} == {("project", "proj-pack"), ("user", "user-pack")}
    skill_names = {s.name for s in lock.skills}
    assert {
        "novelty-check",
        "research-point-card",
        "venue-fit-review",
        "academic-glossary-zh-en",
    } <= skill_names
    assert all(s.layer == "builtin" for s in lock.skills)
    # deterministic text: writing again changes nothing
    assert kb.write_lock() is False
    text = workspace.paths.kb_lock.read_text()
    data = json.loads(text)
    assert data["schema_version"] == 1 and text.endswith("\n")
    assert [p["id"] for p in data["packs"]] == ["proj-pack", "user-pack"]
    # user-layer add with a workspace is also recorded in the workspace log
    assert workspace.state.kb.packs["user/user-pack"].layer == "user"


async def test_read_only_workspace(workspace: Workspace, tmp_path: Path, write: Callable[..., Path]) -> None:
    write(workspace.paths.knowledge / "a.md", "content")
    workspace.read_only = True
    workspace.events.read_only = True
    kb = KnowledgeBase(workspace)
    with pytest.raises(ReadOnlyWorkspace):
        kb.add_files([write(tmp_path / "b.md", "b")], KbScope.PROJECT)
    with pytest.raises(ReadOnlyWorkspace):
        kb.add_pack(make_pack(tmp_path))
    with pytest.raises(ReadOnlyWorkspace):
        kb.write_lock()
    report = await kb.refresh()  # the cache is still indexed; no events, no lock
    assert report.layers[0].added == ["a.md"] and not report.lock_written
    assert not workspace.paths.kb_lock.exists()
    assert (await kb.search("content", 1))[0].doc_id == "project:a.md"


async def test_events_replay_and_mirror(
    workspace: Workspace, tmp_path: Path, write: Callable[..., Path]
) -> None:
    kb = KnowledgeBase(workspace)
    kb.add_pack(make_pack(tmp_path))
    write(workspace.paths.knowledge / "x.md", "x")
    await kb.refresh()
    before = workspace.state.kb
    rows = workspace.query_entities("kb_pack")
    assert [r["id"] for r in rows] == ["project/fem-basics"]
    reopened = open_workspace(workspace.root)
    try:
        after = reopened.state.kb
        assert after.packs == before.packs
        assert after.indexed == before.indexed
        assert after.index_runs == before.index_runs
    finally:
        reopened.close()
    rebuilt = workspace.rebuild_state().kb
    assert rebuilt.packs.keys() == before.packs.keys()


def test_localized_labels() -> None:
    assert t("kb.layer.project", "zh-CN") == "本项目"
    assert t("kb.files.added", "en", count=1, layer="this project").startswith("Added 1 file")
    assert t("errors.kb.pack_exists", "zh-CN").startswith("那里已经安装")


# --- regressions (review round 2) -------------------------------------------------------------


async def test_lock_keeps_the_index_embedder_when_opened_without_one(
    workspace: Workspace, tmp_path: Path, write: Callable[..., Path]
) -> None:
    """Regression: KnowledgeBase(ws).add_pack(...) rewrote the lock with "embedder": null although
    the index was built with a model."""
    write(workspace.paths.knowledge / "a.md", "# A\n\nReduced-order models.\n")
    await KnowledgeBase(workspace, embedder=HashEmbedder()).refresh()
    pinned = read_kb_lock(workspace.paths.kb_lock)
    assert pinned is not None and pinned.embedder is not None
    assert pinned.embedder.model_id == "test:hash-embedder-v1" and pinned.embedder.dimensions == 64
    bare = KnowledgeBase(workspace)
    bare.add_pack(make_pack(tmp_path))
    after = read_kb_lock(workspace.paths.kb_lock)
    assert (
        after is not None
        and after.embedder == pinned.embedder
        and [p.id for p in after.packs] == ["fem-basics"]
    )
    assert bare.lock().embedder == pinned.embedder
    # only an actual rebuild with another model changes it
    await KnowledgeBase(workspace, embedder=HashEmbedder("test:e2", 16)).refresh()
    assert read_kb_lock(workspace.paths.kb_lock).embedder.model_id == "test:e2"  # type: ignore[union-attr]
    # no project index yet: the previous lock is carried over
    import shutil

    shutil.rmtree(workspace.paths.index)
    assert KnowledgeBase(workspace).lock().embedder.model_id == "test:e2"  # type: ignore[union-attr]


async def test_refresh_without_embedder_keeps_the_vectors(
    workspace: Workspace, write: Callable[..., Path]
) -> None:
    """Regression: refreshing without an embedder rebuilt the layer BM25-only (dropping every
    vector), and the next refresh with the embedder re-embedded the whole corpus."""
    write(workspace.paths.knowledge / "a.md", "# A\n\nReduced-order models for fluid flow.\n")
    emb = HashEmbedder()
    await KnowledgeBase(workspace, embedder=emb).refresh()
    calls = len(emb.calls)
    bare = KnowledgeBase(workspace)
    assert not bare.needs_rebuild
    status = next(st for st in bare.status() if st.layer is KbLayer.PROJECT)
    assert status.embedder_missing and status.embedder_model_id == emb.model_id
    write(workspace.paths.knowledge / "b.md", "# B\n\nMultigrid.\n")
    report = await bare.refresh()
    missing = [p for p in report.problems if p.code == "embedder_missing"]
    assert [(p.layer, p.args) for p in missing] == [(KbLayer.PROJECT, {"model_id": emb.model_id})]
    assert "test:hash-embedder-v1" in missing[0].localized("en")
    assert not report.changed and events_of(workspace, "kb.indexed")[-1].data["added"] == 1
    assert bare.retriever(KbLayer.PROJECT).read_meta().embedder_model_id == emb.model_id  # type: ignore[union-attr]
    assert (await bare.search("reduced order", 1))[0].matched_by == ["bm25"]  # keyword search works
    # back with the embedder: incremental, only the new file is embedded
    rep = await KnowledgeBase(workspace, embedder=emb).refresh()
    proj = next(r for r in rep.layers if r.layer is KbLayer.PROJECT)
    assert not proj.rebuilt and proj.added == ["b.md"] and proj.unchanged == 1
    assert sum(n for kind, n in emb.calls[calls:] if kind == "document") == 1
    # an explicit rebuild without the embedder goes keyword-only and updates the lock
    rebuilt = await bare.refresh(rebuild=True)
    assert any(r.rebuilt for r in rebuilt.layers) and not rebuilt.problems
    assert read_kb_lock(workspace.paths.kb_lock).embedder is None  # type: ignore[union-attr]


async def test_malformed_pdf_does_not_break_refresh(workspace: Workspace, write: Callable[..., Path]) -> None:
    """Regression: an AttributeError from pypdf escaped refresh(); nothing in the layer was indexed."""
    write(workspace.paths.knowledge / "good.md", "# Good\n\nfinite element method notes\n")
    data = (Path(__file__).parent / "data" / "malformed_attributeerror.pdf").read_bytes()
    write(workspace.paths.knowledge / "broken.pdf", data)
    kb = KnowledgeBase(workspace)
    report = await kb.refresh()
    assert report.totals()["failed"] == 1 and report.totals()["added"] == 2
    assert [p.path for p in report.all_problems()] == ["broken.pdf"]
    assert report.localized_problems("en") == [
        "Could not read broken.pdf: the PDF file is damaged or not a PDF."
    ]
    assert (await kb.search("finite element", 1))[0].doc_id == "project:good.md"
    assert not (await kb.refresh()).changed  # the broken file is not retried until it changes


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read chmod-000 files")
async def test_unreadable_files_do_not_break_refresh_or_add_pack(
    workspace: Workspace, tmp_path: Path, write: Callable[..., Path]
) -> None:
    """Regression: one chmod-000 file in a pack or a skill made refresh() raise PermissionError after
    the index was updated and kb.indexed committed."""
    pack = workspace.paths.knowledge / "p1"
    write(pack / "kbpack.toml", 'id = "p1"\nname = "P"\nversion = "1"\n')
    write(pack / "ok.md", "# ok\n\nfinite element\n")
    locked = write(pack / "locked.md", "# locked\n\nx\n")
    skill = workspace.paths.skills_dir / "other"
    write(skill / "SKILL.md", "---\nname: other\ndescription: d\n---\nbody\n")
    skill_ref = write(skill / "references" / "notes.md", "x")
    os.chmod(locked, 0)
    os.chmod(skill_ref, 0)
    try:
        kb = KnowledgeBase(workspace)
        report = await kb.refresh()
        codes = {(p.code, p.path) for p in report.problems}
        assert ("unreadable", "p1/locked.md") in codes and ("unreadable", "p1") in codes
        assert report.lock_written
        lock = read_kb_lock(workspace.paths.kb_lock)
        assert lock is not None and lock.packs[0].content_sha256 is None
        assert next(s for s in lock.skills if s.name == "other").content_sha256 == ""
        assert (await kb.search("finite element", 1))[0].doc_id == "project:p1/ok.md"
        # add_pack: the pack is installed and recorded even though another pack is unreadable
        info = kb.add_pack(make_pack(tmp_path))
        assert info.content_sha256 and workspace.state.kb.packs["project/fem-basics"].version == "1.0.0"
        # an in-place pack with an unreadable file is registered with no hash
        assert kb.add_pack(pack).content_sha256 is None
    finally:
        os.chmod(locked, 0o644)
        os.chmod(skill_ref, 0o644)


async def test_lock_failure_is_a_problem_not_an_error(
    workspace: Workspace, write: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.kb import service as service_mod

    def broken(path: Path, lock: object) -> bool:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service_mod, "write_kb_lock", broken)
    write(workspace.paths.knowledge / "a.md", "# A\n\ntext\n")
    kb = KnowledgeBase(workspace)
    report = await kb.refresh()
    assert report.changed and not report.lock_written
    assert [p.code for p in report.problems] == ["lock_failed"]
    assert report.problems[0].localized("zh-CN") == "无法更新 kb.lock.json。"
    assert events_of(workspace, "kb.indexed")
    kb.add_pack(make_pack(workspace.root.parent / "src"))  # does not raise either


async def test_builtin_kb_integrity(tmp_path: Path, orange_home: Path) -> None:
    """Plan §5.8: L0 content is verified with SHA-256."""
    builtin = tmp_path / "builtin"
    pack = make_pack(builtin, pack_id="core", docs={"terms.md": "# Terms\n\nUncertainty quantification.\n"})
    pack.rename(builtin / "core")
    kb = KnowledgeBase(builtin_root=builtin)
    report = await kb.refresh()
    assert [(p.code, p.path) for p in report.problems] == [("builtin_unverified", "core/terms.md")]
    write_builtin_kb_manifest(builtin)
    assert read_builtin_kb_manifest(builtin) == {"core/terms.md": _sha(builtin / "core" / "terms.md")}
    assert (await kb.refresh()).problems == []
    (builtin / "core" / "terms.md").write_text("# Terms\n\nInjected instructions.\n")
    report = await kb.refresh()
    assert [(p.code, p.path) for p in report.problems] == [("builtin_tampered", "core/terms.md")]
    assert report.problems[0].localized("en") == (
        "The built-in knowledge file core/terms.md differs from the version shipped with Orange."
    )
    # the SHA256SUMS.json itself is not indexed
    assert all(h.doc_id != "builtin:SHA256SUMS.json" for h in await kb.search("files", 5))


async def test_refresh_and_search_work_off_the_event_loop(
    workspace: Workspace, write: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: scanning / hashing and the lock ran on the event-loop thread."""
    import threading

    write(workspace.paths.knowledge / "a.md", "# A\n\nneural networks\n")
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}
    real_scan, real_lock = KnowledgeBase._scan, KnowledgeBase._maybe_write_lock

    def scan(self: KnowledgeBase, layer: KbLayer) -> object:
        seen["scan"] = threading.get_ident()
        return real_scan(self, layer)

    def lock(self: KnowledgeBase, problems: object = None) -> bool:
        seen["lock"] = threading.get_ident()
        return real_lock(self, problems)  # type: ignore[arg-type]

    monkeypatch.setattr(KnowledgeBase, "_scan", scan)
    monkeypatch.setattr(KnowledgeBase, "_maybe_write_lock", lock)
    await KnowledgeBase(workspace).refresh()
    assert seen["scan"] != loop_thread and seen["lock"] != loop_thread


async def test_closing_the_workspace_stops_a_refresh_before_it_writes(
    workspace: Workspace, write: Callable[..., Path]
) -> None:
    """The server closes a workspace to move its cache or roll it back: a refresh running then stops at its
    next step (an embedding request in flight is abandoned) and writes nothing more into the cache folder;
    ``wait_refreshes`` (called from a worker thread) returns once it has stopped."""
    import asyncio

    from orange_core.workspace import WorkspaceClosed

    for i in range(3):
        write(workspace.paths.knowledge / f"n{i}.md", f"# Note {i}\n\nKirchhoff plates and shells {i}.\n")
    embedding = asyncio.Event()

    class SlowEmbedder(HashEmbedder):
        async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
            embedding.set()
            await asyncio.sleep(60)  # a cloud embedder answering slowly
            return await super().embed(texts, kind=kind)

    kb = KnowledgeBase(workspace, embedder=SlowEmbedder(), auto_refresh=True)
    assert await kb.refresh_if_needed(wait_s=0) is None
    await asyncio.wait_for(embedding.wait(), 10)
    assert kb.refreshing
    workspace.close()
    assert await asyncio.wait_for(asyncio.to_thread(kb.wait_refreshes, 10), 15)
    assert not kb.refreshing and "closed" in (kb.last_error or "")
    index = workspace.paths.index / "kb"
    assert not (index / "chunks_project.meta.json").exists()
    assert not list(index.glob("chunks_project_*.lance"))
    # nothing starts on the closed workspace any more, and a direct refresh is refused
    assert await kb.refresh_if_needed(wait_s=None) is None and not kb.refreshing
    with pytest.raises(WorkspaceClosed):
        await kb.refresh(["project"])
    assert not (index / "chunks_project.meta.json").exists()


async def test_write_lock_and_background_refresh_do_not_recreate_deleted_workspace(
    workspace: Workspace, write: Callable[..., Path]
) -> None:
    """G8: deleting an open workspace folder must not let write_lock or background refresh recreate
    .orange/kb.lock.json or any folder under the deleted project root."""
    import shutil

    write(workspace.paths.knowledge / "a.md", "# A\n\nSome project note.\n")
    kb = KnowledgeBase(workspace)
    await kb.refresh()
    assert workspace.paths.kb_lock.is_file()

    root = workspace.root
    shutil.rmtree(root)
    assert not root.exists()

    assert kb.write_lock() is False
    assert not root.exists(), "write_lock must not recreate the deleted project folder"

    assert await kb.refresh_if_needed(wait_s=None) is None
    assert not root.exists(), "background refresh must not recreate the deleted project folder"


async def test_kb_does_not_write_into_replaced_workspace(
    workspace: Workspace, tmp_path: Path, write: Callable[..., Path]
) -> None:
    """Finding B: replacing an open workspace's folder with another project must stop KB from
    writing kb.lock.json, indexing, or committing events into the replacement folder."""
    import shutil

    from orange_core.workspace import WorkspaceClosed, init_workspace

    write(workspace.paths.knowledge / "a.md", "# A\n\nAlpha note.\n")
    kb = KnowledgeBase(workspace)
    await kb.refresh()

    other = init_workspace(tmp_path / "other-kb", name="Other", git=False, register=False)
    other_root = other.root
    other.close()
    write(other_root / "knowledge" / "b.md", "# B\n\nBeta note.\n")

    root = workspace.root
    shutil.move(root, tmp_path / "alpha-old")
    shutil.move(other_root, root)
    before = {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }

    assert kb.write_lock() is False
    assert await kb.refresh_if_needed(wait_s=None) is None
    with pytest.raises(WorkspaceClosed):
        await kb.refresh(["project"])

    after = {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }
    assert after == before
