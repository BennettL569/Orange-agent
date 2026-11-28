"""Regressions from the acceptance run, server side with durable jobs (integrator pass):

* a point question answered after the verify job that asked it ended starts a new verification;
* a scope answer is applied when it is given (no exploration needed), and one naming nothing is
  asked again at once;
* an exploration without a direction is refused up front (``direction.empty``);
* resuming a job paused for budget while the budget is still used up is refused;
* a job cancelled while it waits for an answer still gets its report and a final progress;
* demo mode shows the demo routing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from orange_core.events import Actor
from orange_core.explore.contracts import ExploreResult
from orange_core.jobs import JobState
from orange_server.jobs.workflows import set_pipeline_override


async def _until(predicate: Any, limit_s: float = 20.0) -> Any:
    for _ in range(int(limit_s / 0.05)):
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def test_answering_a_point_question_after_the_verify_job_ended_verifies_the_point(
    demo_server: Any,
) -> None:
    """Regression: the verify job created the question and completed; the answer did nothing and the
    point stayed queued with an empty hypothesis."""
    ws = await demo_server.new_workspace()
    client = demo_server.client
    added = await client.post(f"/api/workspaces/{ws}/points", json={"idea": "Use graph transformers for toxicity"})
    assert added.status_code == 201, added.text
    pid = added.json()["id"]
    r = await client.post(f"/api/workspaces/{ws}/points:verify", json={"ids": [pid]})
    assert r.status_code == 202, r.text
    first = r.json()["id"]
    await demo_server.wait_state(ws, first, "completed", limit_s=30)
    questions = [q for q in await demo_server.open_questions(ws) if q.get("point_id") == pid]
    assert questions, "the demo card completion asks for the dataset"
    point = (await client.get(f"/api/workspaces/{ws}/points/{pid}")).json()
    assert point["status"] == "queued" and point["flags"]["needs_input"] is True
    q = questions[0]
    answered = await client.post(
        f"/api/workspaces/{ws}/questions/{q['id']}/answer", json={"answer": "Tox21", "option_index": 0}
    )
    assert answered.status_code == 200, answered.text

    def second_job() -> Any:
        jobs = demo_server.ows(ws).jobs.list(kind="verify")
        return next((j for j in jobs if j.id != first), None)

    job = await _until(second_job)
    assert job.params["point_ids"] == [pid]
    await demo_server.wait_state(ws, job.id, "completed", limit_s=30)
    point = (await client.get(f"/api/workspaces/{ws}/points/{pid}")).json()
    assert point["status"] != "queued" and point["hypothesis"].strip()


async def test_scope_answer_is_applied_when_answered(demo_server: Any) -> None:
    ws = await demo_server.new_workspace(direction="Machine learning for structural engineering.")
    client = demo_server.client
    r = await client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r.status_code == 202, r.text
    await demo_server.wait_state(ws, r.json()["id"], "completed", limit_s=30)
    direction = (await client.get(f"/api/workspaces/{ws}/direction")).json()
    qid = direction["scope_question_id"]
    # an answer that names no sub-direction: asked again at once (the inbox is not empty)
    await client.post(f"/api/workspaces/{ws}/questions/{qid}/answer", json={"answer": "I care about speed"})
    open_qs = await demo_server.open_questions(ws)
    assert len(open_qs) == 1 and open_qs[0]["id"] != qid
    # "1,3" selects the sub-directions right away
    await client.post(f"/api/workspaces/{ws}/questions/{open_qs[0]['id']}/answer", json={"answer": "1,3"})
    direction = (await client.get(f"/api/workspaces/{ws}/direction")).json()
    assert [s["selected"] for s in direction["subdirections"]][:3] == [True, False, True]


async def test_exploration_without_a_direction_is_refused(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace(direction=None)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "direction.empty"
    assert jobs_server.ows(ws).jobs.list() == []


async def test_resume_while_the_budget_is_still_used_up_is_refused(jobs_server: Any) -> None:
    from orange_core.budget import ChargeData

    calls: list[str] = []

    async def explore(ctx: Any, services: Any, params: Any) -> Any:
        calls.append(params.job_id)
        return ExploreResult(job_id=ctx.job_id, outcome="done")

    set_pipeline_override("explore", explore)
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    job = ows.jobs.create("explore", {"budget": 1.0}, actor=Actor.user())
    ows.budget.set_limit("job", job.id, 1.0)
    ows.budget.record_charge(ChargeData(role="explorer", cost_usd=1.0, job_id=job.id, stage="explore", model="a:b"))
    ows.jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("t"))
    ows.jobs.set_state(job.id, JobState.PAUSED, reason="budget", actor=Actor.system("t"))
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{job.id}/resume")
    assert r.status_code == 409, r.text
    body = r.json()["error"]
    assert body["code"] == "jobs.budget_exhausted" and body["details"]["scope"] == "job"
    assert ows.jobs.get(job.id).state is JobState.PAUSED and calls == []
    # after a raise (limit 1 + 10 CNY > 7.2 CNY spent) it continues
    raised = await jobs_server.client.post(
        f"/api/workspaces/{ws}/budget/raise", json={"amount": 10, "scope": "job", "scope_id": job.id}
    )
    assert raised.status_code == 200, raised.text
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{job.id}/resume")
    assert r.status_code == 200, r.text
    await jobs_server.wait_state(ws, job.id, "completed")
    # a finished job's budget cannot be raised any more
    late = await jobs_server.client.post(
        f"/api/workspaces/{ws}/budget/raise", json={"amount": 5, "scope": "job", "scope_id": job.id}
    )
    assert late.status_code == 409 and late.json()["error"]["code"] == "budget.job_finished"


async def test_exploration_cancelled_while_waiting_gets_a_report(demo_server: Any) -> None:
    """Regression: a cancelled exploration had no report (``explore report`` failed) and kept its
    last phase."""
    ws = await demo_server.new_workspace(direction="Machine learning for structural engineering.")
    client = demo_server.client
    r = await client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {"max_rounds": 1}})
    assert r.status_code == 202, r.text
    jid = r.json()["id"]
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    cancelled = await client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    await demo_server.wait_state(ws, jid, "cancelled", limit_s=30)
    job = await _until(lambda: (demo_server.ows(ws).jobs.get(jid).has_report and demo_server.ows(ws).jobs.get(jid)))
    assert job.progress["phase"] == "done"
    report = await client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
    assert report.status_code == 200 and jid in report.text


async def test_demo_mode_shows_the_demo_routing(demo_server: Any) -> None:
    routing = (await demo_server.client.get("/api/models/routing")).json()
    assert routing["demo"] is True
    explorer = next(r for r in routing["roles"] if r["role"] == "explorer")
    assert explorer["source"] == "demo" and explorer["model"].startswith("demo:")
