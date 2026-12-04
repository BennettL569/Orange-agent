"""Card drafts with durable jobs (plan §5.2.1): ``POST …/points {draft: true}`` starts a ``draft`` job, an
answer to the draft's question drafts it again, ``POST …/points:import`` imports notes as drafts."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from orange_server.jobs.errors import InvalidJobParams
from orange_server.jobs.workflows import JOB_KINDS, WORKFLOWS, normalize_params


def test_the_registry_knows_the_draft_job() -> None:
    assert "draft" in JOB_KINDS and "draft" in WORKFLOWS
    assert normalize_params("draft", {"ids": ["P0001"]})["point_ids"] == ["P0001"]
    with pytest.raises(InvalidJobParams):
        normalize_params("draft", {})


def _draft_jobs(server: Any, ws: str) -> list[Any]:
    return [j for j in server.ows(ws).jobs.list() if getattr(j.kind, "value", j.kind) == "draft"]


async def test_add_a_draft_then_answer_then_confirm(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    r = await client.post(
        f"/api/workspaces/{ws}/points",
        json={"idea": "Contrastive pre-training for triage", "papers": ["arXiv:1706.03762"], "draft": True},
    )
    assert r.status_code == 201, r.text
    point = r.json()
    assert point["status"] == "draft" and point["draft_job"]
    job = await demo_server.wait_state(ws, point["draft_job"], "completed", limit_s=30)
    assert job["kind"] == "draft" and job["progress"]["outcomes"] == {point["id"]: "needs_input"}

    # the demo explorer asks for a dataset; the answer starts a new draft job that completes the card
    question = (await demo_server.open_questions(ws))[0]
    assert question["point_id"] == point["id"] and question["stage"] == "draft.complete_card"
    answered = await client.post(
        f"/api/workspaces/{ws}/questions/{question['id']}/answer", json={"answer": "A public benchmark"}
    )
    assert answered.status_code == 200, answered.text
    jobs = _draft_jobs(demo_server, ws)
    assert len(jobs) == 2
    redraft = next(j for j in jobs if j.id != point["draft_job"])
    await demo_server.wait_state(ws, redraft.id, "completed", limit_s=30)
    drafted = (await client.get(f"/api/workspaces/{ws}/points/{point['id']}")).json()
    assert drafted["status"] == "draft" and drafted["draft"]["completed"] is True
    assert drafted["hypothesis"].startswith("[DEMO]")
    assert drafted["user_inputs"]["references"][0]["status"] == "resolved"
    assert drafted["closest_work"][0]["key"] == "arxiv:1706.03762"

    confirmed = await client.post(
        f"/api/workspaces/{ws}/points/{point['id']}/confirm", json={"revision": drafted["revision"]}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "queued"  # verify_mode = "auto"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({}, "no_source"),
        ({"text": "- idea", "content_base64": _b64(b"- idea")}, "two_sources"),
        ({"name": "notes.docx", "content_base64": _b64(b"x")}, "unsupported_type"),
        ({"text": "   "}, "empty"),
        ({"name": "notes.md", "content_base64": _b64(b"\xff\xfe bad")}, "not_utf8"),
        ({"name": "paper.pdf", "content_base64": _b64(b"not a pdf")}, "not_pdf"),
        ({"path": "/nonexistent/notes.md"}, "not_a_file"),
        ({"name": "notes.md", "content_base64": "%%%"}, "invalid_base64"),
    ],
)
async def test_import_refusals(jobs_server: Any, body: dict[str, Any], reason: str) -> None:
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/points:import", json=body)
    assert r.status_code == 422, r.text
    error = r.json()["error"]
    assert error["code"] == "points.import_rejected" and error["details"]["reason"] == reason
    assert _draft_jobs(jobs_server, ws) == []


async def test_import_notes_as_drafts(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    bad = await client.post(f"/api/workspaces/{ws}/points:import", json={"text": "- idea", "venue": "nowhere"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "venues.not_found"
    existing = await client.post(f"/api/workspaces/{ws}/points", json={"idea": "Graph transformers for toxicity data"})
    notes = "- Sparse attention for protein folding data\n- Graph transformers for toxicity data\n"
    r = await client.post(
        f"/api/workspaces/{ws}/points:import",
        json={"text": notes, "name": "ideas.md", "venue": "tier/ccf-b-ai-ml-conf", "max_points": 5},
    )
    assert r.status_code == 202, r.text
    job = await demo_server.wait_state(ws, r.json()["id"], "completed", limit_s=30)
    progress = job["progress"]
    assert len(progress["created"]) == 1
    assert progress["duplicates"][0]["duplicate_of"] == existing.json()["id"]
    created = (await client.get(f"/api/workspaces/{ws}/points/{progress['created'][0]}")).json()
    assert created["status"] == "draft" and created["user_inputs"]["venue"] == "tier/ccf-b-ai-ml-conf"
    assert created["user_inputs"]["source"]["name"] == "ideas.md"
    assert created["draft"]["completed"] is True


def test_an_answer_redrafts_unless_another_live_job_will() -> None:
    """The job that asked the draft's question is done with the point (it never waits for answers): an
    answer while it still drafts other points starts a new draft job. Another live job that lists the
    point will draft it with the answer, so then nothing is started."""
    from types import SimpleNamespace

    from orange_core.jobs import JobState
    from orange_core.points import PointStatus
    from orange_server.routes.questions import _needs_new_draft

    jobs: list[Any] = []
    open_questions: list[str] = []
    ow = SimpleNamespace(
        points=SimpleNamespace(
            exists=lambda pid: pid == "P0001", get=lambda pid: SimpleNamespace(status=PointStatus.DRAFT)
        ),
        questions=SimpleNamespace(open_blocking_for_point=lambda pid: list(open_questions)),
        jobs=SimpleNamespace(list=lambda kind=None: list(jobs)),
    )
    question = SimpleNamespace(point_id="P0001", job_id="J0001", job_ids=["J0001"])
    jobs.append(SimpleNamespace(id="J0001", state=JobState.RUNNING, params={"point_ids": ["P0001", "P0002"]}))
    assert _needs_new_draft(ow, question) == "P0001"
    jobs.append(SimpleNamespace(id="J0002", state=JobState.PENDING, params={"point_ids": ["P0001"]}))
    assert _needs_new_draft(ow, question) is None
    jobs[1].state = JobState.COMPLETED
    assert _needs_new_draft(ow, question) == "P0001"
    open_questions.append("Q0002")
    assert _needs_new_draft(ow, question) is None
