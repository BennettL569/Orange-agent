"""Shared integration contract, durable-jobs side (DBOS on a fresh SQLite per test):

* (g) ``PUT /direction`` with a changed text starts an ``analyze`` job; the checklist fills in and
  ``direction.analyzed`` reaches the event stream;
* (c) an orphaned job (no registry entry needed) blocks a second exploration and is resumed or
  cancelled through the job routes;
* ``mark_running`` no longer re-issues a pending pause / cancel: the request survives the state
  change by itself (the job slice never resets ``control``) and is still honoured.
"""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreResult
from orange_core.jobs import Control, JobState
from orange_server.jobs import runner
from orange_server.jobs.host import get_host
from orange_server.jobs.workflows import mark_running, set_pipeline_override

DETAILED = (
    "Problem: predict crack growth with a neural operator model; data: public fatigue benchmark; "
    "metric: RMSE error."
)
COARSE = "Machine learning for structural engineering."


def _events(ows: Any, job_id: str | None = None, kind: str | None = None) -> list[Any]:
    return [
        e
        for e in ows.workspace.events.iter_events()
        if (kind is None or e.type == kind) and (job_id is None or e.subject == job_id)
    ]


async def _put_direction(server: Any, ws: str, text: str) -> dict[str, Any]:
    current = (await server.client.get(f"/api/workspaces/{ws}/direction")).json()
    r = await server.client.put(
        f"/api/workspaces/{ws}/direction", json={"text": text, "revision": current["revision"]}
    )
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# --- (g) PUT /direction starts the analysis ----------------------------------------------------------


async def test_put_direction_starts_an_analysis_job(demo_server: Any) -> None:
    pytest.importorskip("orange_core.explore.demo")
    ws = await demo_server.new_workspace()
    put = await _put_direction(demo_server, ws, DETAILED)
    assert put["text"].strip() == DETAILED and put["analysis_pending"] is True
    jid = put["analyze_job_id"]
    assert jid

    done = await demo_server.wait_state(ws, jid, "completed", limit_s=30)
    assert done["kind"] == "analyze" and done["progress"]["phase"] == "done"
    direction = (await demo_server.client.get(f"/api/workspaces/{ws}/direction")).json()
    assert direction["kind"] == "detailed" and direction["analyzed"] is True
    assert [c["item"] for c in direction["checklist"]] == [
        "domain",
        "problem",
        "method",
        "data",
        "metric",
        "compute",
    ]
    ows = demo_server.ows(ws)
    analyzed = _events(ows, kind="direction.analyzed")
    # one direction.analyzed event (the SSE stream sends every committed event to the clients)
    assert len(analyzed) == 1 and analyzed[0].data["job_id"] == jid
    # clarification questions of the missing items are in the inbox
    questions = await demo_server.open_questions(ws)
    assert {q["id"] for q in questions} >= set(direction["clarification_questions"].values())

    # the same text again: nothing to analyse
    again = await _put_direction(demo_server, ws, DETAILED)
    assert again["analysis_pending"] is False and again["analyze_job_id"] is None
    # a new text: a new analysis
    changed = await _put_direction(demo_server, ws, COARSE)
    assert changed["analysis_pending"] is True and changed["analyze_job_id"] != jid
    await demo_server.wait_state(ws, changed["analyze_job_id"], "completed", limit_s=30)
    direction = (await demo_server.client.get(f"/api/workspaces/{ws}/direction")).json()
    assert direction["kind"] == "rough" and direction["analyzed"] is True
    jobs = (await demo_server.client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "analyze"})).json()[
        "items"
    ]
    assert len(jobs) == 2


async def test_analyze_jobs_can_be_started_through_the_jobs_route(jobs_server: Any) -> None:
    seen: list[str] = []

    async def analyze(ctx: Any, services: Any, params: Any) -> Any:
        seen.append(params.job_id)
        return ExploreResult(job_id=ctx.job_id, outcome="done")

    set_pipeline_override("analyze", analyze)
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "analyze", "params": {}})
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == "analyze"
    await jobs_server.wait_state(ws, r.json()["id"], "completed")
    assert seen == [r.json()["id"]]


async def test_starting_an_exploration_stops_a_running_analysis(jobs_server: Any) -> None:
    """The exploration analyses the direction itself: a background analysis still running would ask
    the same clarification questions a second time, so it is stopped."""
    import asyncio

    started = asyncio.Event()

    async def slow_analysis(ctx: Any, services: Any, params: Any) -> Any:
        async def call() -> str:
            started.set()
            await asyncio.Event().wait()  # a model call that never returns
            return "never"

        await ctx.step("analyze:llm", call)
        return ExploreResult(job_id=ctx.job_id, outcome="done")

    set_pipeline_override("analyze", slow_analysis)
    set_pipeline_override("explore", _checkpointing)
    ws = await jobs_server.new_workspace()
    put = await _put_direction(jobs_server, ws, DETAILED)
    analysis = put["analyze_job_id"]
    assert put["analysis_pending"] is True and analysis
    await asyncio.wait_for(started.wait(), 10)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
    assert r.status_code == 202, r.text
    stopped = await jobs_server.job(ws, analysis)
    assert stopped["state"] == "cancelled" and stopped["reason"] == runner.REASON_SUPERSEDED
    assert not get_host().live_workflow_ids_for(ws, analysis)
    await jobs_server.wait_state(ws, r.json()["id"], "completed")


# --- (c) orphaned jobs ----------------------------------------------------------------------------------


async def _checkpointing(ctx: Any, services: Any, params: Any) -> ExploreResult:
    await ctx.checkpoint()
    await ctx.step("work", lambda: "done")
    await ctx.checkpoint()
    return ExploreResult(job_id=ctx.job_id, outcome="done")


def _orphaned_job(ows: Any) -> str:
    job = ows.jobs.create("explore", {}, actor=Actor.user())
    ows.jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("t"))
    ows.jobs.set_state(job.id, JobState.ORPHANED, reason="jobs.orphaned", actor=Actor.system("t"))
    return str(job.id)


async def test_orphaned_job_blocks_exploration_and_is_resumed(jobs_server: Any) -> None:
    set_pipeline_override("explore", _checkpointing)
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    jid = _orphaned_job(ows)
    summary = (await jobs_server.client.get(f"/api/workspaces/{ws}")).json()
    assert [j["id"] for j in summary["running_jobs"]] == [jid]

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "job.already_running"
    assert r.json()["error"]["details"] == {"job_id": jid, "state": "orphaned"}

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "running" and r.json()["resumes"] == 1
    done = await jobs_server.wait_state(ws, jid, "completed")
    assert done["workflow_id"] == f"{ws}:{jid}:1"


async def test_orphaned_job_is_cancelled_at_once(jobs_server: Any) -> None:
    set_pipeline_override("explore", _checkpointing)
    ws = await jobs_server.new_workspace()
    jid = _orphaned_job(jobs_server.ows(ws))
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "cancelled"
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
    assert r.status_code == 202, r.text  # nothing blocks a new exploration any more


# --- mark_running keeps a pending control request without re-issuing it -----------------------------


async def test_mark_running_keeps_a_pending_request_without_writing_it_again(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    host = get_host()

    pending = ows.jobs.create("verify", {"point_ids": ["P0001"]}, actor=Actor.user())
    ows.jobs.request_control(pending.id, Control.PAUSE, actor=Actor.user())
    assert mark_running(host, ows, pending.id, only_from=frozenset({JobState.PENDING}))
    view = ows.jobs.get(pending.id)
    assert view.state is JobState.RUNNING and view.control is Control.PAUSE
    assert len(_events(ows, pending.id, "job.control_requested")) == 1  # only the user's request

    waiting = ows.jobs.create("scan", {}, actor=Actor.user())
    ows.jobs.set_state(waiting.id, JobState.RUNNING, actor=Actor.system("t"))
    ows.jobs.set_state(waiting.id, JobState.WAITING_INPUT, actor=Actor.system("t"))
    ows.jobs.request_control(waiting.id, Control.CANCEL, actor=Actor.user())
    assert mark_running(host, ows, waiting.id, only_from=frozenset({JobState.WAITING_INPUT}))
    view = ows.jobs.get(waiting.id)
    assert view.state is JobState.RUNNING and view.control is Control.CANCEL
    assert len(_events(ows, waiting.id, "job.control_requested")) == 1
    # not from another state
    assert not mark_running(host, ows, waiting.id, only_from=frozenset({JobState.PAUSED}))


async def test_pause_requested_while_pending_is_honoured_by_the_run(jobs_server: Any) -> None:
    """End to end: the run's ``mark_running`` (pending -> running) keeps the pause; the pipeline's
    first checkpoint honours it."""
    ran: list[str] = []

    async def pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
        await ctx.checkpoint()
        ran.append("past the checkpoint")
        return ExploreResult(job_id=ctx.job_id, outcome="done")

    set_pipeline_override("explore", pipeline)
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    job = ows.jobs.create("explore", {}, actor=Actor.user())
    ows.jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())
    await runner._launch_run(get_host(), ows, job, 1)
    paused = await jobs_server.wait_state(ws, job.id, "paused")
    assert paused["reason"] == "user" and ran == []
    assert len(_events(ows, job.id, "job.control_requested")) == 1
