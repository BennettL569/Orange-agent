"""End to end in DEMO mode through the HTTP API: the real exploration engine on DBOS.

direction -> explore job -> (analysis, domain scan) -> blocking scope question -> answer via the API
-> rounds -> candidates -> verification -> report. The demo runtime and literature are offline.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("orange_core.explore.demo")
pytest.importorskip("orange_core.explore.pipelines")

COARSE_DIRECTION = "Machine learning for structural engineering."


async def set_direction(server: Any, ws: str, text: str) -> None:
    r = await server.client.get(f"/api/workspaces/{ws}/direction")
    assert r.status_code == 200, r.text
    revision = r.json().get("revision", 0)
    r = await server.client.put(f"/api/workspaces/{ws}/direction", json={"text": text, "revision": revision})
    assert r.status_code == 200, r.text


async def drive_to_end(
    server: Any, ws: str, jid: str, limit_s: float = 60.0
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Answer every blocking question the job asks (first option) until it reaches a final state."""
    answered: list[dict[str, Any]] = []
    deadline = time.monotonic() + limit_s
    job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = await server.job(ws, jid)
        if job["state"] in ("completed", "failed", "cancelled", "paused"):
            return job, answered
        for q in await server.open_questions(ws):
            if not q["blocking"]:
                continue
            body: dict[str, Any] = {"answer": q["options"][0] if q["options"] else "Use your best judgement."}
            if q["options"]:
                body["option_index"] = 0
            r = await server.client.post(f"/api/workspaces/{ws}/questions/{q['id']}/answer", json=body)
            if r.status_code == 200:
                answered.append(q)
        await asyncio.sleep(0.05)
    raise AssertionError(f"job did not finish: {job}")


async def resume_when_stopped(server: Any, ws: str, jid: str, limit_s: float = 10.0) -> Any:
    """Resume a paused job. The job reports ``paused`` as soon as the pipeline stops, while its workflow
    may still be finishing; the server then refuses with 409 "the job is still stopping; try again in a
    moment" — so try again, as a client would."""
    deadline = time.monotonic() + limit_s
    while True:
        r = await server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
        stopping = r.status_code == 409 and "still stopping" in r.text
        if not stopping or time.monotonic() > deadline:
            return r
        await asyncio.sleep(0.05)


def event_log(root: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for path in sorted((root / ".orange" / "events").glob("*.jsonl")):
        events += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return events


async def test_explore_end_to_end_in_demo_mode(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    await set_direction(demo_server, ws, COARSE_DIRECTION)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "explore",
            "params": {"max_rounds": 2, "hours": 2, "budget": 20, "depth": "quick", "prevent_sleep": False},
        },
    )
    assert r.status_code == 202, r.text
    jid = r.json()["id"]

    # the coarse direction is scanned first; the job waits for the scope answer
    q = await demo_server.wait_question(ws, limit_s=30)
    waiting = await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    assert waiting["workflow_id"] == f"{ws}:{jid}:1"
    assert q["blocking"] is True

    job, answered = await drive_to_end(demo_server, ws, jid)
    assert job["state"] == "completed", job
    assert answered and answered[0]["id"] == q["id"]
    assert job["has_report"] is True
    assert job["rounds_completed"] == 2 and job["reason"] == "max_rounds"
    assert job["progress"]["points_added"] > 0
    # job contract (plan D1′): the acceptance criteria hold for a correct run; started by the user
    job = await demo_server.wait_job(ws, jid, lambda j: j.get("receipt") is not None)
    assert [c["id"] for c in job["contract"]["acceptance_criteria"]] == [
        "report_written",
        "needs_input_asked",
        "within_budget",
    ]
    assert job["receipt"]["passed"] is True, job["receipt"]
    assert job["receipt"]["state"] == "completed" and job["receipt"]["status"] == "ok"
    assert job["delegation"] == {"via": "user"} and job["created_by"]["kind"] == "user"
    assert job["queued"] is False

    r = await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert r.text.strip()

    by_id: dict[str, dict[str, Any]] = {}
    for archived in ("true", "false"):
        r = await demo_server.client.get(f"/api/workspaces/{ws}/points", params={"archived": archived})
        by_id.update({p["id"]: p for p in r.json()["items"]})
    points = list(by_id.values())
    assert points, "the exploration created candidate points"
    titles = Counter(p["title"] for p in points)
    assert not [t for t, n in titles.items() if n > 1], "no duplicated candidates"

    events = event_log(Path(demo_server.ows(ws).workspace.root))
    idems = Counter(e["idem"] for e in events if e.get("idem"))
    assert not [k for k, n in idems.items() if n > 1]
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(seqs) + 1))


async def test_budget_pause_then_raise_and_resume_in_demo_mode(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    await set_direction(demo_server, ws, COARSE_DIRECTION)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/jobs",
        json={"kind": "explore", "params": {"max_rounds": 3, "hours": 2, "budget": 0.3, "depth": "quick"}},
    )
    assert r.status_code == 202, r.text
    jid = r.json()["id"]
    job, _ = await drive_to_end(demo_server, ws, jid)
    assert job["state"] == "paused", job
    assert job["reason"] == "budget"
    rounds_before = job["rounds_completed"]
    assert rounds_before < 3

    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/budget/raise", json={"amount": 100, "scope": "job", "scope_id": jid}
    )
    assert r.status_code == 200, r.text
    r = await resume_when_stopped(demo_server, ws, jid)
    assert r.status_code == 200, r.text
    job, _ = await drive_to_end(demo_server, ws, jid)
    assert job["state"] == "completed", job
    assert job["rounds_completed"] == 3
    assert job["resumes"] == 1 and job["workflow_id"] == f"{ws}:{jid}:2"
    events = event_log(Path(demo_server.ows(ws).workspace.root))
    idems = Counter(e["idem"] for e in events if e.get("idem"))
    assert not [k for k, n in idems.items() if n > 1]


async def test_delete_workspace_refused_with_waiting_job_and_allowed_when_paused(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    await set_direction(demo_server, ws, COARSE_DIRECTION)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "explore",
            "params": {"max_rounds": 2, "hours": 2, "budget": 20, "depth": "quick", "prevent_sleep": False},
        },
    )
    assert r.status_code == 202, r.text
    jid = r.json()["id"]

    await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)

    # waiting_input job blocks removal with workspace.remove_jobs_active
    refused = await demo_server.client.delete(f"/api/workspaces/{ws}")
    assert refused.status_code == 409, refused.text
    err = refused.json()["error"]
    assert err["code"] == "workspace.remove_jobs_active"
    assert jid in err["details"]["jobs"]
    assert jid in err["details"]["ids"]

    # pause the job and wait for its live execution to stop
    paused = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    assert paused.status_code == 200, paused.text
    await demo_server.wait_state(ws, jid, "paused", limit_s=30)
    deadline = time.monotonic() + 10.0
    while True:
        if not demo_server.state.workspaces.host_active_jobs(ws) or time.monotonic() > deadline:
            break
        await asyncio.sleep(0.05)

    # a paused job does NOT block removal
    removed = await demo_server.client.delete(f"/api/workspaces/{ws}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["id"] == ws
    after = await demo_server.client.get(f"/api/workspaces/{ws}")
    assert after.status_code == 404
    assert after.json()["error"]["code"] == "workspace.not_found"
