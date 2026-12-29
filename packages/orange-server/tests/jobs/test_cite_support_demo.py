"""Citation support check through the HTTP API in DEMO mode, on DBOS
(``docs/dev/WRITING.md`` part 5): read-only GET estimate (no writes), POST -> 202 -> completion and
receipt, cached follow-up estimate, refusals before a job exists (404, cancelled paper, linked
``cite-support/``, 409 second active check), and concurrent execution alongside a review job
(C8, C10, C11, C14)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from orange_core.literature.library import Library
from orange_core.literature.model import Author, Work, WorkIds
from orange_core.literature.service import VerificationMethod, VerificationResult
from orange_core.papers import cite_support as cs
from orange_core.papers.cite_support_schemas import CiteSupportResult
from orange_core.papers.review_schemas import ReviewResult
from orange_core.prompts import PromptRegistry
from orange_core.references.fulltext import parsed_document
from orange_server.jobs.workflows import clear_pipeline_overrides, set_pipeline_override


def _seed_paper(server: Any, ws: str) -> str:
    """Create a paper with synthetic references (full text, abstract only, no text) and citing sentences."""
    ows = server.ows(ws)
    lib = Library.for_workspace(ows.workspace)

    def add_ref(citekey: str, *, title: str, abstract: str | None = None, body: str | None = None) -> None:
        work = Work(
            ids=WorkIds(doi=f"10.9999/{citekey}"),
            title=title,
            authors=[Author.parse("Alex Synthetic")],
            year=2025,
            abstract=abstract,
        )
        ver = VerificationResult(exists=True, verified=True, method=VerificationMethod.DOI, work=work)
        lib.add(work, citekey=citekey, verification=ver)
        if body is not None:
            parsed_dir = ows.workspace.paths.references_parsed
            parsed_dir.mkdir(parents=True, exist_ok=True)
            (parsed_dir / f"{citekey}.md").write_text(
                parsed_document({"title": title, "citekey": citekey}, body), encoding="utf-8"
            )
            lib.set_fulltext(
                citekey,
                {"origin": "arxiv_source", "parsed": f"references/parsed/{citekey}.md", "chars": len(body)},
            )

    add_ref(
        "ft_ref",
        title="Fulltext Synthetic Work",
        body=(
            "# Method\n\n"
            "SynthOpt cuts GPU memory usage by half during sparse training on synthetic benchmarks.\n"
        ),
    )
    add_ref(
        "abs_ref",
        title="Abstract Synthetic Work",
        abstract="We study graph message passing on synthetic molecular lattices.",
    )
    add_ref("empty_ref", title="No Text Synthetic Work")

    paper = ows.papers.create(title="Synthetic Citation Paper", authors=["Ada Lovelace"])
    folder = ows.papers.paper_dir(paper)
    (folder / "sections" / "introduction.tex").write_text(
        "\\section{Introduction}\n"
        "SynthOpt cuts GPU memory usage by half during sparse training [@ft_ref]. "
        "Earlier work claims a cubic schedule for pruning [@abs_ref]. "
        "Another baseline lacks stored text [@empty_ref].\n",
        encoding="utf-8",
    )
    return paper.id


def _workspace_snapshot(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if ".git" not in p.relative_to(root).parts
    }


async def test_cite_support_http_flow_and_get_writes_nothing(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    ows = demo_server.ows(ws)
    client = demo_server.client

    # C8: GET writes nothing (no events, no files) and reports exact estimate
    events_before = len(ows.workspace.events.read_all())
    files_before = _workspace_snapshot(ows.workspace.root)

    r = await client.get(f"/api/workspaces/{ws}/papers/{pid}/cite-support")
    assert r.status_code == 200, r.text
    before = r.json()
    assert before["report"] is None
    assert before["markdown"] is None
    assert before["fresh"] == []
    est = before["estimate"]
    assert est == {
        "pairs": 3,
        "calls": 2,
        "cached": 0,
        "skipped": 0,
        "cannot_check": {"no_text": 1},
        "by_basis": {"fulltext": 1, "abstract": 1},
    }
    assert len(ows.workspace.events.read_all()) == events_before
    assert _workspace_snapshot(ows.workspace.root) == files_before

    # POST starts the durable job on DBOS (C14)
    r = await client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-support", json={})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "cite_support" and job["params"]["paper_id"] == pid

    final = await demo_server.wait_state(ws, job["id"], "completed", "failed", "paused", "cancelled", limit_s=60)
    assert final["state"] == "completed", final
    assert final["progress"]["phase"] == "done" and final["has_report"] is True
    done = await demo_server.wait_job(ws, job["id"], lambda j: j.get("receipt") is not None)
    assert done["receipt"]["passed"] is True, done["receipt"]
    assert [c["id"] for c in done["receipt"]["criteria"]] == ["cite_support_recorded", "within_budget"]

    # After completion: GET returns report, markdown, fresh ids, and 0 planned calls (cached)
    r = await client.get(f"/api/workspaces/{ws}/papers/{pid}/cite-support")
    assert r.status_code == 200, r.text
    after = r.json()
    report = after["report"]
    assert report is not None and report["kind"] == "citation_support_check"
    assert report["job_id"] == job["id"]
    assert report["calls"] == est["calls"]  # C8: API estimate == job's planned calls
    assert report["pairs"] == 3
    assert after["markdown"] and "W0001" in after["markdown"]
    keyed_ids = [i["id"] for i in report["items"] if i["key"] is not None]
    assert set(after["fresh"]) == set(keyed_ids)
    assert after["estimate"]["calls"] == 0 and after["estimate"]["cached"] == 2

    # ?refresh=true estimates full re-check without writing anything
    r_ref = await client.get(f"/api/workspaces/{ws}/papers/{pid}/cite-support", params={"refresh": "true"})
    assert r_ref.status_code == 200, r_ref.text
    assert r_ref.json()["estimate"]["calls"] == 2

    # Paper projection has last_cite_support and history entry (C10)
    paper_view = (await client.get(f"/api/workspaces/{ws}/papers/{pid}")).json()
    assert paper_view["last_cite_support"]["job_id"] == job["id"]
    assert any(h["type"] == "cite_support_checked" for h in paper_view["history"])


async def test_cite_support_refusals_and_concurrency_with_review(demo_server: Any, tmp_path: Path) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    ows = demo_server.ows(ws)
    client = demo_server.client

    # Unknown paper -> 404
    r = await client.get(f"/api/workspaces/{ws}/papers/W0099/cite-support")
    assert r.status_code == 404 and r.json()["error"]["code"] == "papers.not_found"
    r = await client.post(f"/api/workspaces/{ws}/papers/W0099/cite-support", json={})
    assert r.status_code == 404 and r.json()["error"]["code"] == "papers.not_found"

    # Linked cite-support/ folder -> 422 papers.file_link BEFORE a job exists (C11)
    paper = ows.papers.get(pid)
    folder = ows.papers.paper_dir(paper)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = folder / "cite-support"
    os.symlink(outside, link)
    try:
        r = await client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-support", json={})
        assert r.status_code == 422 and r.json()["error"]["code"] == "papers.file_link"
        jobs = (await client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "cite_support"})).json()["items"]
        assert jobs == []
    finally:
        link.unlink()

    # Put paper in a reviewable state (drafting) so check_reviewable accepts review
    from orange_core.events import Actor, NewEvent
    from orange_core.papers.events import PAPER_STATUS_CHANGED

    (folder / "outline.md").write_text("# Outline\n\n## Introduction\nSynthetic claim.\n", encoding="utf-8")
    ows.papers.mark(pid, "confirm_outline", actor=Actor.user())
    ows.workspace.commit(
        [
            NewEvent(
                type=PAPER_STATUS_CHANGED,
                actor=Actor.user(),
                subject=pid,
                data={"from": "outline_confirmed", "to": "drafting", "action": "start_drafting"},
            )
        ]
    )

    # Second active cite_support -> 409 papers.cite_support_running; concurrent review -> allowed (C11)
    hold = asyncio.Event()

    async def hold_cs(ctx: Any, services: Any, params: Any) -> CiteSupportResult:
        await hold.wait()
        return CiteSupportResult(job_id=ctx.job_id, outcome="done", paper_id=params.paper_id)

    async def quick_review(ctx: Any, services: Any, params: Any) -> ReviewResult:
        return ReviewResult(job_id=ctx.job_id, outcome="done", paper_id=params.paper_id, rounds=[])

    # Mark a section written so check_reviewable allows starting review
    set_pipeline_override("cite_support", hold_cs)
    set_pipeline_override("review", quick_review)
    try:
        first = await client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-support", json={})
        assert first.status_code == 202, first.text
        jid = first.json()["id"]
        await demo_server.wait_state(ws, jid, "running")

        second = await client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-support", json={})
        assert second.status_code == 409 and second.json()["error"]["code"] == "papers.cite_support_running"

        # Review job can run at the same time as cite_support
        rev = await client.post(f"/api/workspaces/{ws}/papers/{pid}/review", json={})
        assert rev.status_code == 202, rev.text
        await demo_server.wait_state(ws, rev.json()["id"], "completed", limit_s=30)

        hold.set()
        await demo_server.wait_state(ws, jid, "completed", limit_s=30)
    finally:
        hold.set()
        clear_pipeline_overrides()

    # Cancelled paper -> 409 papers.invalid_transition before a job exists
    r = await client.post(f"/api/workspaces/{ws}/papers/{pid}/mark", json={"action": "cancel"})
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-support", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.invalid_transition"


async def test_get_and_job_use_the_same_prompt(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    url = f"/api/workspaces/{ws}/papers/{pid}/cite-support"

    async def run() -> dict[str, Any]:
        job = (await demo_server.client.post(url, json={})).json()
        await demo_server.wait_state(ws, job["id"], "completed", limit_s=60)
        return (await demo_server.client.get(url)).json()

    await run()
    folder = demo_server.ows(ws).workspace.paths.prompts_dir / "citation_reviewer"
    _write_override(folder / "support.md", Path(PromptRegistry().get(cs.PROMPT_ID).source))
    planned = (await demo_server.client.get(url)).json()["estimate"]["calls"]
    after = await run()
    assert after["report"]["calls"] == planned
    assert after["estimate"]["calls"] == 0 and len(after["fresh"]) == 2


def _write_override(target: Path, source: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding="utf-8") + "\nBe brief.\n", encoding="utf-8")


async def test_get_shows_last_report_when_section_unreadable_while_post_stays_refused(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    url = f"/api/workspaces/{ws}/papers/{pid}/cite-support"

    job = (await demo_server.client.post(url, json={})).json()
    await demo_server.wait_state(ws, job["id"], "completed", limit_s=60)

    # Corrupt a section file with invalid UTF-8
    ows = demo_server.ows(ws)
    sec = ows.papers.paper_dir(ows.papers.get(pid)) / "sections" / "introduction.tex"
    sec.write_bytes(sec.read_bytes() + b"\xff")

    # GET still returns the intact report with source_error and fresh/estimate = null
    r_get = await demo_server.client.get(url)
    assert r_get.status_code == 200, r_get.text
    data = r_get.json()
    assert data["report"] is not None and data["report"]["job_id"] == job["id"]
    assert data["markdown"] and pid in data["markdown"]
    assert data["fresh"] is None
    assert data["estimate"] is None
    assert data["source_error"]["code"] == "papers.source_unreadable"
    assert data["source_error"]["details"]["file"] == "sections/introduction.tex"

    # POST stays refused with 422 papers.source_unreadable
    r_post = await demo_server.client.post(url, json={})
    assert r_post.status_code == 422
    assert r_post.json()["error"]["code"] == "papers.source_unreadable"



async def test_estimate_counts_no_call_for_a_pair_without_passages(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    ows = demo_server.ows(ws)
    folder = ows.papers.paper_dir(ows.papers.get(pid))
    # nothing in ft_ref's text matches, it has no abstract, and no embedding model is configured
    (folder / "sections" / "introduction.tex").write_text(
        "\\section{Introduction}\nQuantum botany charts alpine lichens [@ft_ref].\n", encoding="utf-8"
    )
    url = f"/api/workspaces/{ws}/papers/{pid}/cite-support"

    estimate = (await demo_server.client.get(url)).json()["estimate"]
    assert estimate["calls"] == 0 and estimate["cannot_check"]["no_passage"] == 1
    job = (await demo_server.client.post(url, json={})).json()
    await demo_server.wait_state(ws, job["id"], "completed", limit_s=60)
    after = (await demo_server.client.get(url)).json()
    assert after["report"]["calls"] == 0 and after["estimate"]["calls"] == 0


async def test_local_only_refuses_cite_support_when_calls_needed_but_allows_cached(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    pid = _seed_paper(demo_server, ws)
    client = demo_server.client
    url = f"/api/workspaces/{ws}/papers/{pid}/cite-support"

    # local_models_only refuses cite-support before creating any job when model calls are planned
    res = await client.patch(f"/api/workspaces/{ws}/config", json={"privacy": {"local_models_only": True}})
    assert res.status_code == 200, res.text
    refused = await client.post(url, json={})
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "models.local_only"
    jobs = (await client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "cite_support"})).json()["items"]
    assert jobs == []

    # Populate the cache with local_models_only off, then turn it back on
    assert (await client.patch(f"/api/workspaces/{ws}/config", json={"privacy": {"local_models_only": False}})).status_code == 200
    first = await client.post(url, json={})
    assert first.status_code == 202, first.text
    await demo_server.wait_state(ws, first.json()["id"], "completed", limit_s=60)

    assert (await client.patch(f"/api/workspaces/{ws}/config", json={"privacy": {"local_models_only": True}})).status_code == 200
    # Cached run needs 0 model calls -> still runs and completes
    cached_run = await client.post(url, json={})
    assert cached_run.status_code == 202, cached_run.text
    await demo_server.wait_state(ws, cached_run.json()["id"], "completed", limit_s=60)

    # Refresh needs model calls -> refused before a job exists
    before_count = len((await client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "cite_support"})).json()["items"])
    refreshed = await client.post(url, json={"refresh": True})
    assert refreshed.status_code == 422 and refreshed.json()["error"]["code"] == "models.local_only"
    after_count = len((await client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "cite_support"})).json()["items"])
    assert after_count == before_count
