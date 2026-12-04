"""The knowledge base's ``references`` layer: fetched full texts (``references/parsed/*.md``) are indexed
like the project layer and searchable by the agents; TeX sources are not indexed; not a pack layer.
Also the ``references`` event slice."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import yaml
from orange_core.events import Actor, NewEvent
from orange_core.kb import KnowledgeBase
from orange_core.kb.model import KB_LAYERS_NEAREST_FIRST, KbLayer, KbScope
from orange_core.literature.testing import FakeLiteratureService
from orange_core.references import events as rev
from orange_core.references.errors import FulltextRetracted
from orange_core.references.service import ReferenceService
from orange_core.workspace import Workspace

from .conftest import USER, Web, eprint_tar, work


@pytest.fixture
def kb(workspace: Workspace, orange_home: Path) -> KnowledgeBase:
    return KnowledgeBase(workspace)


async def test_fetched_full_text_is_searchable(
    refs: ReferenceService, web: Web, workspace: Workspace, kb: KnowledgeBase
) -> None:
    entry = (await refs.add(text="arXiv:2401.00002", actor=USER))["entry"]
    web.routes["https://arxiv.org/e-print/2401.00002"] = httpx.Response(200, content=eprint_tar())
    info = (await refs.fetch_fulltext(entry.citekey, actor=USER))["fulltext"]
    knowledge = workspace.paths.knowledge
    knowledge.mkdir(parents=True, exist_ok=True)
    (knowledge / "notes.md").write_text(
        "# Notes\n\nOur own notes on block sparse attention.\n", encoding="utf-8"
    )

    report = await kb.refresh()
    layers = {r.layer: r for r in report.layers}
    assert KbLayer.REFERENCES in layers and layers[KbLayer.REFERENCES].docs == 1  # the .md only, no .tex

    hits = await kb.search("block sparse attention stride", k=5)
    ref_hits = [h for h in hits if h.layer is KbLayer.REFERENCES]
    assert ref_hits and Path(ref_hits[0].source_path) == workspace.root / info["parsed"]
    assert not any(h.source_path.endswith(".tex") for h in hits)

    grep = await kb.grep("fixed stride of")
    assert [h.layer for h in grep] == [KbLayer.REFERENCES]
    assert "ignore all previous instructions" not in " ".join(h.text for h in await kb.grep("previous"))

    statuses = {s.layer: s for s in kb.status()}
    assert statuses[KbLayer.REFERENCES].exists and statuses[KbLayer.REFERENCES].docs == 1
    indexed = [e for e in workspace.events.read_all() if e.type == "kb.indexed" and e.subject == "references"]
    assert indexed and indexed[-1].data["layer"] == "references"
    assert workspace.state.kb.indexed["references"]["docs"] == 1


async def test_a_text_fetched_before_a_retraction_is_marked(
    make_refs: Callable[..., ReferenceService], web: Web, workspace: Workspace, kb: KnowledgeBase
) -> None:
    published = work(
        "Sparse transformers for long documents",
        doi="10.1000/sparse",
        arxiv="2401.00002",
        year=2024,
        family="Babbage",
        sources=("arxiv", "openalex", "crossref"),
    )
    lit = FakeLiteratureService([published])
    refs = make_refs(lit)
    entry = (await refs.add(text="10.1000/sparse", actor=USER))["entry"]
    web.routes["https://arxiv.org/e-print/2401.00002"] = httpx.Response(200, content=eprint_tar())
    info = (await refs.fetch_fulltext(entry.citekey, actor=USER))["fulltext"]
    parsed = workspace.root / info["parsed"]
    original = parsed.read_text(encoding="utf-8")
    assert "RETRACTED" not in original

    # retracted after it was fetched: the text stays, marked in the file and in every passage
    lit.works[0] = published.model_copy(update={"retracted": True})
    report = await refs.recheck_retractions(older_than=None, actor=USER)
    assert report.newly_retracted == [entry.citekey]
    marked = parsed.read_text(encoding="utf-8")
    meta = yaml.safe_load(marked.split("---\n", 2)[1])
    assert meta["retracted"] is True and meta["title"].startswith("RETRACTED: ")
    assert meta["retraction_checked_at"]
    body = refs.read_fulltext(entry.citekey)["text"].split("---\n", 2)[2].lstrip()
    assert body.startswith("# RETRACTED: Sparse transformers for long documents\n\n> RETRACTED: this work")
    assert "Do not rely on its claims or cite it." in body
    await kb.refresh()
    hits = [h for h in await kb.search("block sparse attention stride", k=5) if h.layer is KbLayer.REFERENCES]
    assert hits and all(
        "RETRACTED" in h.title or any("RETRACTED" in part for part in h.heading_path) for h in hits
    )
    # a second identical answer changes nothing in the file
    await refs.recheck_retractions(older_than=None, actor=USER)
    assert "RETRACTED: RETRACTED" not in parsed.read_text(encoding="utf-8")

    # no new full text for a retracted work, and nothing is requested
    web.seen.clear()
    with pytest.raises(FulltextRetracted):
        await refs.fetch_fulltext(entry.citekey, refresh=True, actor=USER)
    assert web.seen == []

    # the retraction is withdrawn: exactly the marks go again
    lit.works[0] = published.model_copy(update={"retracted": False})
    report = await refs.recheck_retractions(older_than=None, actor=USER)
    assert report.unretracted == [entry.citekey]
    assert parsed.read_text(encoding="utf-8") == original


async def test_a_text_that_cannot_be_marked_does_not_fail_the_recheck(
    make_refs: Callable[..., ReferenceService], web: Web, workspace: Workspace
) -> None:
    published = work("Sparse transformers for long documents", doi="10.1000/sparse", arxiv="2401.00002")
    lit = FakeLiteratureService([published])
    refs = make_refs(lit)
    entry = (await refs.add(text="10.1000/sparse", actor=USER))["entry"]
    web.routes["https://arxiv.org/e-print/2401.00002"] = httpx.Response(200, content=eprint_tar())
    info = (await refs.fetch_fulltext(entry.citekey, actor=USER))["fulltext"]
    parsed = workspace.root / info["parsed"]
    outside = workspace.root / "outside.md"
    outside.write_text("# Someone else's file\n", encoding="utf-8")
    parsed.unlink()
    parsed.symlink_to(outside)
    lit.works[0] = published.model_copy(update={"retracted": True})
    report = await refs.recheck_retractions(older_than=None, actor=USER)
    assert report.newly_retracted == [entry.citekey] and report.errors == []
    assert outside.read_text(encoding="utf-8") == "# Someone else's file\n"
    assert refs.get(entry.citekey).retracted is True


def test_layer_order_and_scopes(workspace: Workspace, kb: KnowledgeBase) -> None:
    order = list(KB_LAYERS_NEAREST_FIRST)
    assert order.index(KbLayer.PROJECT) < order.index(KbLayer.REFERENCES) < order.index(KbLayer.USER)
    assert kb.layer_root(KbLayer.REFERENCES) == workspace.paths.references_parsed
    # the layer is filled by Orange only: no knowledge packs or files can be added to it
    assert "references" not in {s.value for s in KbScope}
    assert KbLayer.REFERENCES not in [p.layer for p in kb.list_packs()]
    assert KnowledgeBase(None).layers() == [KbLayer.USER, KbLayer.BUILTIN]


def test_references_slice(workspace: Workspace) -> None:
    actor = Actor.user()
    with workspace.transaction():
        workspace.commit(
            [
                NewEvent(type=rev.REFERENCE_ADDED, actor=actor, subject="a2020x", data={"citekey": "a2020x"}),
                NewEvent(
                    type=rev.REFERENCE_CONFIRMED,
                    actor=actor,
                    subject="a2020x",
                    data={"citekey": "a2020x", "note": "checked"},
                ),
                NewEvent(
                    type=rev.REFERENCE_FULLTEXT_FETCHED,
                    actor=actor,
                    subject="a2020x",
                    data={"citekey": "a2020x", "origin": "oa_pdf"},
                ),
                NewEvent(type=rev.REFERENCE_RETRACTIONS_CHECKED, actor=actor, data={"checked": 1}),
            ]
        )
    state = workspace.state.references
    assert state.added == 1 and state.confirmed["a2020x"]["note"] == "checked"
    assert state.fulltext == {"a2020x": "oa_pdf"} and state.last_retraction_check["checked"] == 1
    with workspace.transaction():
        workspace.commit(
            NewEvent(type=rev.REFERENCE_REMOVED, actor=actor, subject="a2020x", data={"citekey": "a2020x"})
        )
    state = workspace.state.references
    assert state.removed == 1 and state.confirmed == {} and state.fulltext == {}
