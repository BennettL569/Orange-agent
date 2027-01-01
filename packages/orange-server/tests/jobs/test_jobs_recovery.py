"""Regression tests for recovery corner cases of the durable jobs (review findings).

* a pause / cancel honoured at the moment a wait begins replays identically after a restart;
* orphaned jobs are shown as ``orphaned`` once their folder is back and are resumed, paused or
  cancelled through the normal job routes; an orphaned exploration still blocks a second one;
* an answer committed but never delivered (crash between commit and send) reaches the recovered
  workflow right after the restart;
* the startup reconciliation never overrides a resume that happens meanwhile;
* graceful restarts do not exhaust a recovery-attempt limit;
* a job that is already final still finishes its recorded run (last progress);
* reason codes written by server-jobs have messages; DBOS Cloud environment variables are ignored.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dbos import DBOS
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreResult
from orange_core.jobs import JobPaused, JobState
from orange_server.jobs import runner, workflows
from orange_server.jobs.host import JobHost, get_host
from orange_server.jobs.orphans import OrphanRegistry
from orange_server.jobs.workflows import set_pipeline_override, try_open_workspace

# --- helpers -------------------------------------------------------------------------------------


async def start(server: Any, ws: str, kind: str = "explore", **params: Any) -> dict[str, Any]:
    r = await server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "params": params})
    assert r.status_code == 202, r.text
    return r.json()


async def answer(server: Any, ws: str, qid: str, text: str = "Surrogate models") -> None:
    r = await server.client.post(f"/api/workspaces/{ws}/questions/{qid}/answer", json={"answer": text})
    assert r.status_code == 200, r.text


async def control(server: Any, ws: str, jid: str, action: str) -> Any:
    return await server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/{action}")


async def runs_of(ws: str, jid: str) -> list[tuple[str, str]]:
    found = await DBOS.list_workflows_async(workflow_id_prefix=f"{ws}:{jid}:", load_input=False)
    return sorted((w.workflow_id.rsplit(":", 1)[1], str(w.status)) for w in found)


async def _runs_are(ws: str, jid: str, expected: list[tuple[str, str]]) -> bool:
    return await runs_of(ws, jid) == expected


def copy_folder(source: Path, target: Path) -> Path:
    """Without ``.git``: Orange may be saving a version there at this moment, and its lock files come and go."""
    return shutil.copytree(source, target, ignore=shutil.ignore_patterns(".git"))


async def wait_until(predicate: Any, limit_s: float = 15.0, what: str = "condition") -> None:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        result = predicate()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timeout waiting for {what}")


async def wait_orphaned_entry(client: Any, ws: str, jid: str) -> None:
    async def found() -> bool:
        r = await client.get("/api/jobs/orphaned")
        return any(i["workspace_id"] == ws and i["job_id"] == jid for i in r.json()["items"])

    await wait_until(found, what="the orphan entry")


def _ask(services: Any, ctx: Any, idem: str = "ask") -> dict[str, Any]:
    return services.questions.ask(
        "Which sub-direction should the exploration focus on?",
        "The direction is coarse.",
        options=["Topology optimisation", "Surrogate models"],
        category="scope",
        job_id=ctx.job_id,
        asked_by="direction_clarifier",
        idem=f"{ctx.job_id}:{idem}",
    ).model_dump(mode="json")


async def scope_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    q = await ctx.step("ask:scope", lambda: _ask(services, ctx))
    await ctx.wait_for_answer(q["id"])
    await ctx.checkpoint()
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def busy_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    for i in range(10_000):
        await ctx.checkpoint()
        await ctx.step(f"r{i}", lambda: None)
        await ctx.sleep(0.1)
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def budget_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    def charge() -> None:
        raise BudgetExceeded("explore window budget used up", details={"scope": "explore"})

    await ctx.step("charge", charge)
    return ExploreResult(job_id=ctx.job_id, outcome="done")


# --- 1. a pause honoured when a wait begins replays identically ------------------------------------

GATE: dict[str, Any] = {}


async def pause_at_wait_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    async def gate() -> str:
        event = GATE.get("event")
        if event is not None:
            await event.wait()
        return "gate"

    async def report() -> str:
        if GATE.get("hold"):
            await asyncio.Event().wait()  # the server shuts down here
        return "report"

    await ctx.step("gate", gate)
    q = await ctx.step("ask", lambda: _ask(services, ctx))
    try:
        await ctx.wait_for_answer(q["id"])
    except JobPaused:
        # like explore_pipeline._guard: paused state, progress and report steps
        await ctx.step("explore:paused", lambda: "state written")
        await ctx.step("explore:report:paused", report)
        return ExploreResult(job_id=ctx.job_id, outcome="paused", reason="user")
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def test_pause_honoured_at_a_wait_survives_a_restart(server_factory: Any) -> None:
    set_pipeline_override("explore", pause_at_wait_pipeline)
    GATE.update(event=asyncio.Event(), hold=True)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await wait_until(lambda: get_host().live_workflow_ids_for(ws, jid), what="the live run")
        # running (in the 'gate' step): the pause is cooperative and honoured when the wait begins
        r = await control(server, ws, jid, "pause")
        assert r.status_code == 200 and r.json()["control"] == "pause"
        GATE["event"].set()
        wf_id = f"{ws}:{jid}:1"

        async def paused_step_recorded() -> bool:
            steps = await DBOS.list_workflow_steps_async(wf_id)
            return any(s["function_name"] == "explore:paused" for s in steps)

        await wait_until(paused_step_recorded, what="the paused step")
    # graceful shutdown while the report step runs: the workflow stays PENDING
    GATE.update(event=None, hold=False)
    async with server_factory.serve() as server2:
        final = await server2.wait_state(ws, jid, "paused", "failed", "completed", "cancelled", limit_s=20)
        assert final["state"] == "paused", final
        assert final["reason"] == "user"
        steps = [s["function_name"] for s in await DBOS.list_workflow_steps_async(f"{ws}:{jid}:1")]
        assert steps == ["gate", "ask", "answer:Q0001:1:check:0", "explore:paused", "explore:report:paused"]
        # the job's own "completed" event lands before DBOS records the workflow's SUCCESS
        await wait_until(
            lambda: _runs_are(ws, jid, [("1", "SUCCESS")]), what="the recorded run to finish in DBOS"
        )


# --- 2. orphaned jobs through the normal job routes ------------------------------------------------


async def _orphan(server_factory: Any, pipeline: Any, state: str) -> tuple[str, str, Path, Path]:
    """Start a job, stop the server, unplug the workspace folder and restart: the job is orphaned.
    Returns ``(ws, jid, root, away)``; the second server is not running yet."""
    set_pipeline_override("explore", pipeline)
    async with server_factory.serve() as server:
        root = server.workspace_path / "w"
        ws = await server.new_workspace("w")
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, state)
        await asyncio.sleep(0.2)
    away = server_factory.tmp_path / "away"
    shutil.move(str(root), str(away))
    return ws, jid, root, away


async def test_orphaned_waiting_job_is_shown_and_resumed_through_the_job_routes(server_factory: Any) -> None:
    ws, jid, root, away = await _orphan(server_factory, scope_pipeline, "waiting_input")
    async with server_factory.serve() as server:
        await wait_orphaned_entry(server.client, ws, jid)
        shutil.move(str(away), str(root))  # the drive is back
        # the first access opens the workspace; the waiting execution notices and shows the job
        job = await server.wait_state(ws, jid, "orphaned")
        assert job["reason"] == "jobs.orphaned"
        r = await control(server, ws, jid, "pause")
        assert r.status_code == 409  # orphaned: resume or cancel
        r = await server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
        assert r.status_code == 409 and r.json()["error"]["code"] == "job.already_running"

        r = await control(server, ws, jid, "resume")
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "waiting_input"  # the state it had before, restored at once
        assert (await server.client.get("/api/jobs/orphaned")).json()["items"] == []
        q = await server.wait_question(ws, jid)
        await answer(server, ws, q["id"])
        done = await server.wait_state(ws, jid, "completed")
        assert done["workflow_id"] == f"{ws}:{jid}:1"  # the recorded run continued
        # the job's own "completed" event lands before DBOS records the workflow's SUCCESS
        await wait_until(
            lambda: _runs_are(ws, jid, [("1", "SUCCESS")]), what="the recorded run to finish in DBOS"
        )


async def test_orphaned_running_job_can_be_cancelled_through_the_job_routes(server_factory: Any) -> None:
    ws, jid, root, away = await _orphan(server_factory, busy_pipeline, "running")
    async with server_factory.serve() as server:
        await wait_orphaned_entry(server.client, ws, jid)
        shutil.move(str(away), str(root))
        await server.wait_state(ws, jid, "orphaned")
        r = await control(server, ws, jid, "cancel")
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "cancelled"
        assert not get_host().live_workflow_ids_for(ws, jid)
        assert await runs_of(ws, jid) == [("1", "CANCELLED")]
        assert (await server.client.get("/api/jobs/orphaned")).json()["items"] == []
        await asyncio.sleep(0.3)
        assert (await server.job(ws, jid))["state"] == "cancelled"
        set_pipeline_override("explore", budget_pipeline)
        await start(server, ws)  # a new exploration may start


async def test_orphaned_job_paused_before_it_is_shown_resumes_with_a_new_run(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, jid, root, away = await _orphan(server_factory, scope_pipeline, "waiting_input")
    # the waiting execution does not get to mark the job as orphaned before the user acts
    monkeypatch.setattr(workflows, "mark_orphaned", lambda host, ows, job_id: True)
    async with server_factory.serve() as server:
        await wait_orphaned_entry(server.client, ws, jid)
        shutil.move(str(away), str(root))
        assert (await server.job(ws, jid))["state"] == "waiting_input"
        r = await control(server, ws, jid, "pause")
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "paused"
        assert (await server.client.get("/api/jobs/orphaned")).json()["items"] == []
        assert await runs_of(ws, jid) == [("1", "CANCELLED")]

        r = await control(server, ws, jid, "resume")
        assert r.status_code == 200, r.text
        await server.wait_state(ws, jid, "waiting_input")
        q = await server.wait_question(ws, jid)
        await answer(server, ws, q["id"])
        done = await server.wait_state(ws, jid, "completed")
        assert done["workflow_id"] == f"{ws}:{jid}:2"


async def test_orphan_decision_resume_without_a_waiting_execution_starts_a_new_run(
    jobs_server: Any,
) -> None:
    """A stale orphan entry (nothing waits for the decision any more) does not block the job."""
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    await jobs_server.wait_state(ws, jid, "waiting_input")
    r = await control(jobs_server, ws, jid, "pause")
    assert r.json()["state"] == "paused"
    host = get_host()
    OrphanRegistry(host.home).mark(
        workspace_id=ws, job_id=jid, workspace_path="/nowhere", workflow_id=f"{ws}:{jid}:1", kind="explore"
    )
    r = await jobs_server.client.post(f"/api/jobs/orphaned/{ws}/{jid}/resume")
    assert r.status_code == 200, r.text
    await jobs_server.wait_state(ws, jid, "waiting_input")
    assert (await jobs_server.job(ws, jid))["workflow_id"] == f"{ws}:{jid}:2"
    assert OrphanRegistry(host.home).list() == []


# --- 3. an answer committed but never sent ---------------------------------------------------------


async def test_answer_lost_between_commit_and_send_is_delivered_after_restart(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        q = await server.wait_question(ws, jid)

        async def lost(self: Any, *args: Any, **kwargs: Any) -> int:  # the process dies before send
            return 0

        monkeypatch.setattr(JobHost, "deliver_answer_async", lost)
        await answer(server, ws, q["id"])
        await asyncio.sleep(0.2)
        assert (await server.job(ws, jid))["state"] == "waiting_input"
    monkeypatch.undo()
    async with server_factory.serve() as server2:
        done = await server2.wait_state(ws, jid, "completed", limit_s=10)
        assert done["workflow_id"] == f"{ws}:{jid}:1"


# --- 4. reconciliation vs resume -------------------------------------------------------------------


async def test_startup_reconciliation_does_not_override_a_resume(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        r = await control(server, ws, jid, "pause")
        assert r.json()["state"] == "paused"

    def slow_open(host: Any, ws_id: str, ws_path: str) -> Any:  # a big log, other workspaces first
        time.sleep(1.0)
        return try_open_workspace(host, ws_id, ws_path)

    monkeypatch.setattr(runner, "try_open_workspace", slow_open)
    async with server_factory.serve() as server2:
        r = await control(server2, ws, jid, "resume")
        assert r.status_code == 200, r.text
        await asyncio.sleep(1.8)  # the background reconciliation has run meanwhile
        job = await server2.job(ws, jid)
        assert job["state"] in ("running", "waiting_input"), job
        assert await runs_of(ws, jid) == [("1", "CANCELLED"), ("2", "PENDING")]
        q = await server2.wait_question(ws, jid)
        await answer(server2, ws, q["id"])
        await server2.wait_state(ws, jid, "completed")


async def test_first_listing_concurrent_with_resume(jobs_server: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    server = jobs_server
    ws = await server.new_workspace()
    jid = (await start(server, ws))["id"]
    await server.wait_state(ws, jid, "waiting_input")
    host = get_host()
    for i in range(12):
        r = await control(server, ws, jid, "pause")
        assert r.json()["state"] == "paused", r.text
        host.reconciled.discard(ws)  # as after a restart: the first listing reconciles
        delay = (i % 6) * 0.002

        async def listing(delay: float = delay) -> Any:
            await asyncio.sleep(delay)
            return await server.client.get(f"/api/workspaces/{ws}/jobs")

        resumed, _ = await asyncio.gather(control(server, ws, jid, "resume"), listing())
        assert resumed.status_code == 200, resumed.text
        job = await server.wait_state(ws, jid, "waiting_input", "cancelled", "paused", "failed")
        assert job["state"] == "waiting_input", (i, job)


# --- A copy or an older backup can reuse a job number -----------------------------------------------


async def _open_folder(server: Any, ws: str, root: Path) -> None:
    opened = await server.client.post("/api/workspaces", json={"path": str(root), "init": False})
    assert opened.status_code == 200 and opened.json()["id"] == ws, opened.text


async def _switch_folder(server: Any, ws: str, copy: Path) -> None:
    removed = await server.client.delete(f"/api/workspaces/{ws}")
    assert removed.status_code == 200, removed.text
    await _open_folder(server, ws, copy)


async def _original_run(server: Any, ws: str, jid: str, kind: str = "scan") -> None:
    job = await start(server, ws, kind)
    assert job["id"] == jid
    await server.wait_state(ws, jid, "completed")
    await wait_until(lambda: _runs_are(ws, jid, [("1", "SUCCESS")]), what="the original DBOS run")


async def _scan_in_copy(server: Any, ws: str, jid: str, copy: Path, original: Path) -> None:
    def original_log() -> list[bytes]:
        return [p.read_bytes() for p in sorted((original / ".orange" / "events").glob("*.jsonl"))]

    before = original_log()
    assert before and not (copy / "direction" / "scan.md").exists()
    job = await start(server, ws, "scan")
    assert job["id"] == jid
    assert job["workflow_id"] == f"{ws}:{jid}:2"
    done = await server.wait_state(ws, jid, "completed", "failed")
    assert done["state"] == "completed" and done["resumes"] == 0, done
    await wait_until(
        lambda: _runs_are(ws, jid, [("1", "SUCCESS"), ("2", "SUCCESS")]), what="both DBOS runs"
    )
    direction = (await server.client.get(f"/api/workspaces/{ws}/direction")).json()
    assert direction["scanned"] and direction["scope_question_id"]
    assert (copy / "direction" / "scan.md").read_text(encoding="utf-8").strip()
    assert original_log() == before


@pytest.mark.parametrize("original_kind", ["scan", "analyze"])
async def test_copy_reuses_job_number_after_removing_original(demo_server: Any, original_kind: str) -> None:
    server = demo_server
    ws = await server.new_workspace("a", direction="Machine learning for structural engineering.")
    original = server.workspace_path / "a"
    await _original_run(server, ws, "J0001", "analyze")
    copy = copy_folder(original, server.workspace_path / "b")
    await _original_run(server, ws, "J0002", original_kind)
    await _switch_folder(server, ws, copy)
    await _scan_in_copy(server, ws, "J0002", copy, original)
    if original_kind == "analyze":
        assert not (original / "direction" / "scan.md").exists()


async def test_older_backup_reuses_job_number_at_same_path_after_restart(server_factory: Any) -> None:
    async with server_factory.serve(demo=True) as server:
        ws = await server.new_workspace("a", direction="Machine learning for structural engineering.")
        root = server.workspace_path / "a"
        backup = copy_folder(root, server.workspace_path / "backup")
        await _original_run(server, ws, "J0001")
    original = root.rename(server.workspace_path / "newer")
    backup.rename(root)
    async with server_factory.serve(demo=True) as restarted:
        await _open_folder(restarted, ws, root)
        await _scan_in_copy(restarted, ws, "J0001", root, original)


async def test_startup_does_not_relist_original_when_copy_is_offline(server_factory: Any) -> None:
    """A cancelled run names the original folder. Only the copy is still on the list."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("a")
        copy = copy_folder(server.workspace_path / "a", server.workspace_path / "b")
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        assert (await control(server, ws, jid, "cancel")).status_code == 200
        await _switch_folder(server, ws, copy)
    copy.rename(server.workspace_path / "offline")
    async with server_factory.serve() as restarted:
        await wait_until(
            lambda: not any(t.get_name() == "orange-jobs-reconcile" for t in get_host().background),
            what="startup reconciliation to finish",
        )
        entry = next(w for w in list_registered_workspaces() if w.id == ws)
        assert Path(entry.path) == copy and not entry.exists
        assert ws not in {ow.id for ow in restarted.state.workspaces.opened()}


@pytest.mark.parametrize("abandoned", [False, True])
async def test_unattached_job_ignores_runs_before_its_creation(demo_server: Any, abandoned: bool) -> None:
    server = demo_server
    ws = await server.new_workspace("a")
    original = server.workspace_path / "a"
    copy = copy_folder(original, server.workspace_path / "b")
    await _original_run(server, ws, "J0001", "analyze")
    await _switch_folder(server, ws, copy)
    jobs = server.ows(ws).jobs
    job = jobs.create("analyze", actor=Actor.user())
    assert job.id == "J0001" and job.workflow_id is None
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("test"))
    if abandoned:
        registry = OrphanRegistry(server.state.settings.home)
        registry.mark(
            workspace_id=ws,
            job_id=job.id,
            workspace_path=str(original),
            workflow_id=f"{ws}:{job.id}:1",
            kind="analyze",
        )
        registry.decide(ws, job.id, "abandon")
    item = (await server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"][0]
    assert (item["state"], item["reason"]) == ("failed", "jobs.lost")


async def test_copy_reconciles_attached_run_even_when_original_resumed(jobs_server: Any) -> None:
    server = jobs_server
    set_pipeline_override("explore", scope_pipeline)
    ws = await server.new_workspace("a")
    jid = (await start(server, ws))["id"]
    await server.wait_state(ws, jid, "waiting_input")
    copy = copy_folder(server.workspace_path / "a", server.workspace_path / "b")
    assert (await control(server, ws, jid, "pause")).status_code == 200
    assert (await control(server, ws, jid, "resume")).status_code == 200
    await server.wait_state(ws, jid, "waiting_input")
    await answer(server, ws, (await server.wait_question(ws, jid))["id"])
    await wait_until(lambda: _runs_are(ws, jid, [("1", "CANCELLED"), ("2", "SUCCESS")]))
    await _switch_folder(server, ws, copy)
    item = (await server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"][0]
    assert item["workflow_id"] == f"{ws}:{jid}:1" and item["state"] == "cancelled"


async def test_a_newer_run_that_was_not_attached_yet_is_left_alone(
    jobs_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orange was killed between starting the run of a resume and noting it in the log: after the restart
    DBOS goes on with that run, so the cancelled run that the log names says nothing about the job."""
    server = jobs_server
    set_pipeline_override("explore", scope_pipeline)
    ws = await server.new_workspace("a")
    jid = (await start(server, ws))["id"]
    await server.wait_state(ws, jid, "waiting_input")
    assert (await control(server, ws, jid, "pause")).status_code == 200
    with monkeypatch.context() as m:
        m.setattr(type(server.ows(ws).jobs), "attach_workflow", lambda *_: None)
        assert (await control(server, ws, jid, "resume")).status_code == 200
    await server.wait_state(ws, jid, "waiting_input")
    host = get_host()
    host.reconciled.discard(ws)
    monkeypatch.setattr(host, "live_workflow_ids_for", lambda *_: [])  # not picked up by DBOS yet
    item = (await server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"][0]
    assert item["workflow_id"] == f"{ws}:{jid}:1" and item["state"] == "waiting_input"


@pytest.mark.parametrize("decision", ["resume", "cancel", "orphan resume", "orphan abandon"])
async def test_an_orphaned_run_that_was_not_attached_yet_can_be_decided(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """The same kill, and the folder is away when Orange starts again: the run waits for a decision."""
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("a")
        root = server.workspace_path / "a"
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        assert (await control(server, ws, jid, "pause")).status_code == 200
        with monkeypatch.context() as m:
            m.setattr(type(server.ows(ws).jobs), "attach_workflow", lambda *_: None)
            assert (await control(server, ws, jid, "resume")).status_code == 200
        await server.wait_state(ws, jid, "waiting_input")
    away = root.rename(server.workspace_path / "away")
    async with server_factory.serve() as server:
        registry = OrphanRegistry(server.state.settings.home)
        await wait_until(lambda: registry.get(ws, jid), what="the orphan entry")
        assert registry.get(ws, jid).workflow_id == f"{ws}:{jid}:2"
        away.rename(root)
        await _open_folder(server, ws, root)
        await server.wait_state(ws, jid, "orphaned")
        if decision.startswith("orphan "):
            decided = await server.client.post(f"/api/jobs/orphaned/{ws}/{jid}/{decision.split()[1]}")
        else:
            decided = await control(server, ws, jid, decision)
        assert decided.status_code == 200, decided.text
        if decision.endswith("resume"):
            await server.wait_state(ws, jid, "waiting_input")
            await answer(server, ws, (await server.wait_question(ws, jid))["id"])
            await server.wait_state(ws, jid, "completed")
            # the event of the end is written before DBOS records the success of the run
            await wait_until(
                lambda: _runs_are(ws, jid, [("1", "CANCELLED"), ("2", "SUCCESS")]), what="both DBOS runs"
            )
        else:
            await server.wait_state(ws, jid, "cancelled")
            assert not await server.open_questions(ws, jid)
        assert registry.get(ws, jid) is None


async def test_only_a_run_started_by_the_last_resume_counts_without_attachment(jobs_server: Any) -> None:
    """A newer run of the original must not count for a copy, which has the same id and job number."""
    server = jobs_server
    ws = await server.new_workspace("a")
    jobs = server.ows(ws).jobs
    jid = jobs.create("explore", actor=Actor.user()).id
    jobs.attach_workflow(jid, f"{ws}:{jid}:1")

    def counts(after_s: float) -> bool:
        created = int((jobs.get(jid).updated_at.timestamp() + after_s) * 1000)
        return runner._matches_job(jobs.get(jid), SimpleNamespace(workflow_id=f"{ws}:{jid}:2", created_at=created))

    jobs.set_state(jid, JobState.RUNNING, actor=Actor.system("test"))
    jobs.request_control(jid, "pause", actor=Actor.user())
    jobs.request_control(jid, "run", actor=Actor.user())  # withdrawn before it was honoured: the run goes on
    assert not counts(1)
    jobs.request_control(jid, "pause", actor=Actor.user())
    jobs.set_state(jid, JobState.PAUSED, actor=Actor.system("test"))
    assert not counts(1)
    jobs.request_control(jid, "run", actor=Actor.user())
    assert counts(0) and not counts(-1)
    assert "resumed_at" not in jobs.get(jid).api_dict()
    jobs.set_state(jid, JobState.RUNNING, actor=Actor.system("test"))
    jobs.set_state(jid, JobState.PAUSED, actor=Actor.system("test"))  # the run could not be started
    assert not counts(1)
    jobs.request_control(jid, "run", actor=Actor.user())
    assert counts(1)
    jobs.attach_workflow(jid, f"{ws}:{jid}:3")
    assert not counts(1)


async def test_copy_gets_its_own_first_listing_after_close(jobs_server: Any) -> None:
    server = jobs_server
    ws = await server.new_workspace("a")
    jobs = server.ows(ws).jobs
    job = jobs.create("explore", actor=Actor.user())
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("test"))
    copy = copy_folder(server.workspace_path / "a", server.workspace_path / "b")
    url = f"/api/workspaces/{ws}/jobs"
    assert (await server.client.get(url)).json()["items"][0]["reason"] == "jobs.lost"
    await _switch_folder(server, ws, copy)
    item = (await server.client.get(url)).json()["items"][0]
    assert (item["state"], item["reason"]) == ("failed", "jobs.lost")
    set_pipeline_override("explore", scope_pipeline)
    next_job = await start(server, ws)
    await server.wait_state(ws, next_job["id"], "waiting_input")


async def test_copy_open_does_not_abandon_another_run(jobs_server: Any) -> None:
    server = jobs_server
    set_pipeline_override("explore", scope_pipeline)
    ws = await server.new_workspace("a")
    root = server.workspace_path / "a"
    jid = (await start(server, ws))["id"]
    await server.wait_state(ws, jid, "waiting_input")
    assert (await control(server, ws, jid, "pause")).status_code == 200
    copy = copy_folder(root, server.workspace_path / "b")
    assert (await control(server, ws, jid, "resume")).status_code == 200
    await server.wait_state(ws, jid, "waiting_input")
    root.rename(server.workspace_path / "away")
    removed = await server.client.delete(f"/api/workspaces/{ws}", params={"cancel_jobs": "true"})
    assert removed.status_code == 200, removed.text
    registry = OrphanRegistry(server.state.settings.home)
    assert registry.get(ws, jid).workflow_id == f"{ws}:{jid}:2"
    await _open_folder(server, ws, copy)
    await runner._after_open(get_host(), server.ows(ws))
    item = (await server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"][0]
    assert item["workflow_id"] == f"{ws}:{jid}:1" and item["state"] == "paused"
    refused = await server.client.post(f"/api/jobs/orphaned/{ws}/{jid}/abandon")
    assert refused.status_code == 404, refused.text
    assert await server.open_questions(ws, jid)
    resumed = await control(server, ws, jid, "resume")
    assert resumed.status_code == 200 and resumed.json()["workflow_id"] == f"{ws}:{jid}:3"
    await server.wait_state(ws, jid, "waiting_input")


async def test_new_job_does_not_wait_for_an_unrelated_orphan(jobs_server: Any) -> None:
    server = jobs_server
    set_pipeline_override("explore", scope_pipeline)
    ws = await server.new_workspace("a")
    root = server.workspace_path / "a"
    copy = copy_folder(root, server.workspace_path / "b")
    jid = (await start(server, ws))["id"]
    await server.wait_state(ws, jid, "waiting_input")
    assert (await control(server, ws, jid, "pause")).status_code == 200
    registry = OrphanRegistry(server.state.settings.home)
    registry.mark(
        workspace_id=ws, job_id=jid, workspace_path=str(root), workflow_id=f"{ws}:{jid}:1", kind="explore"
    )
    await _switch_folder(server, ws, copy)
    job = await start(server, ws)
    assert job["id"] == jid and registry.get(ws, jid) is None
    await server.wait_state(ws, jid, "waiting_input")
    await answer(server, ws, (await server.wait_question(ws, jid))["id"])
    await server.wait_state(ws, jid, "completed")


# --- 5. recovery attempts --------------------------------------------------------------------------


async def test_many_restarts_do_not_dead_letter_a_waiting_job(server_factory: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
    db = sqlite3.connect(server_factory.home / "durable.sqlite")
    with db:  # as after ~500 graceful restarts (every recovery dispatch is counted)
        db.execute(
            "UPDATE workflow_status SET recovery_attempts = 500 WHERE workflow_uuid LIKE ?", (f"{ws}:%",)
        )
    db.close()
    async with server_factory.serve() as server2:
        await wait_until(lambda: get_host().live_workflow_ids_for(ws, jid), what="the recovered run")
        q = await server2.wait_question(ws, jid)
        await answer(server2, ws, q["id"])
        done = await server2.wait_state(ws, jid, "completed", "failed")
        assert done["state"] == "completed", done
    for kind, wf in workflows.WORKFLOWS.items():
        from dbos._registrations import get_func_info

        info = get_func_info(wf)
        assert info is not None and info.max_recovery_attempts is None, kind


# --- 6. a final job still finishes its recorded run ------------------------------------------------

HOLD: dict[str, bool] = {}


async def finishing_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    def completed() -> str:
        return services.jobs.set_state(
            ctx.job_id, JobState.COMPLETED, actor=Actor.system("explore"), idem=f"{ctx.job_id}:done"
        ).state.value

    async def last_progress() -> None:
        if HOLD.get("on"):
            await asyncio.Event().wait()  # the server shuts down here
        await asyncio.to_thread(
            services.jobs.progress, ctx.job_id, {"phase": "done"}, idem=f"{ctx.job_id}:progress:done"
        )

    await ctx.step("explore:completed", completed)
    await ctx.step("explore:progress:done", last_progress)
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def test_a_final_job_still_replays_its_last_steps(server_factory: Any) -> None:
    set_pipeline_override("explore", finishing_pipeline)
    HOLD["on"] = True
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "completed")
        await asyncio.sleep(0.1)
    HOLD["on"] = False
    async with server_factory.serve() as server2:
        await server2.wait_job(ws, jid, lambda j: (j["progress"] or {}).get("phase") == "done")
        assert (await server2.job(ws, jid))["state"] == "completed"

        async def run_done() -> bool:
            return await runs_of(ws, jid) == [("1", "SUCCESS")]

        await wait_until(run_done, what="the recovered run to end", limit_s=10)


# --- 7. messages for the reason codes; DBOS Cloud environment --------------------------------------


def test_reason_codes_have_messages() -> None:
    from orange_core.i18n import t

    codes = [
        runner.REASON_LOST,
        runner.REASON_START_FAILED,
        runner.REASON_UPGRADED,
        runner.REASON_SUPERSEDED,
        *runner._REASON_WORKFLOW.values(),
        workflows.REASON_NONDETERMINISTIC,
        workflows.REASON_ORPHANED,
        workflows.REASON_ORPHAN_ABANDONED,
        workflows.REASON_INTERNAL,
    ]
    for code in codes:
        for locale in ("en", "zh-CN"):
            text = t(f"errors.{code}", locale)
            assert text and text != f"errors.{code}", (code, locale)


def test_dbos_cloud_environment_is_ignored(tmp_path: Path) -> None:
    """dbos reads ``DBOS__CLOUD`` at import time: the server must still pin its version, executor id
    and database and never start Conductor."""
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from orange_server.jobs import dbos_setup\n"
        "from dbos._utils import GlobalParams\n"
        "home = Path(sys.argv[1])\n"
        "db = dbos_setup.launch(home=home)\n"
        "from dbos._dbos import _get_dbos_instance\n"
        "out = {'cloud': GlobalParams.dbos_cloud, 'version': GlobalParams.app_version,\n"
        "       'executor': GlobalParams.executor_id, 'db': str(db), 'exists': db.exists(),\n"
        "       'conductor': _get_dbos_instance().conductor_websocket is not None}\n"
        "dbos_setup.shutdown()\n"
        "print(json.dumps(out))\n"
    )
    env = dict(os.environ)
    env.update(
        {
            "DBOS__CLOUD": "true",
            "DBOS__APPVERSION": "cloud-version",
            "DBOS__VMID": "cloud-vm",
            "DBOS_SYSTEM_DATABASE_URL": f"sqlite:///{tmp_path / 'elsewhere.sqlite'}",
            "DBOS_APP_NAME": "someone-else",
            "DBOS__CONDUCTOR_KEY": "not-a-key",
        }
    )
    home = tmp_path / "home"
    proc = subprocess.run(
        [sys.executable, "-c", script, str(home)], env=env, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out == {
        "cloud": False,
        "version": "orange-wf-1",
        "executor": "orange-local",
        "db": str(home / "durable.sqlite"),
        "exists": True,
        "conductor": False,
    }
    assert not (tmp_path / "elsewhere.sqlite").exists()


# --- 8. removed workspaces across restart & missing-folder removal with active / orphaned jobs ---


async def test_removed_workspace_stays_unregistered_after_restart_and_reconciles_on_reopen(
    server_factory: Any,
) -> None:
    """F2: removing a workspace with a paused (non-SUCCESS) job must not let startup reconciliation
    re-open or re-register it; opening it later shows the job as before."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("rm-restart")
        root = Path(server.ows(ws).workspace.root)
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        r = await control(server, ws, jid, "pause")
        assert r.status_code == 200 and r.json()["state"] == "paused"
        await wait_until(lambda: not get_host().live_workflow_ids_for(ws, jid), what="live run to stop")
        removed = await server.client.delete(f"/api/workspaces/{ws}")
        assert removed.status_code == 200, removed.text
        assert ws not in {w.id for w in list_registered_workspaces()}

    async with server_factory.serve() as server2:
        # Wait until startup reconciliation has finished
        host2 = get_host()
        assert host2 is not None
        await wait_until(
            lambda: not any(t.get_name() == "orange-jobs-reconcile" for t in host2.background),
            what="startup reconciliation to finish",
        )
        assert ws not in {w.id for w in list_registered_workspaces()}
        assert ws not in {w["id"] for w in (await server2.client.get("/api/workspaces")).json()["items"]}
        assert ws not in {ow.id for ow in server2.state.workspaces.opened()}

        # Reopening the folder brings it back and lists its paused job as before
        opened = await server2.client.post("/api/workspaces", json={"path": str(root), "init": False})
        assert opened.status_code == 200 and opened.json()["id"] == ws
        jobs = (await server2.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"]
        assert any(j["id"] == jid and j["state"] == "paused" for j in jobs), jobs


async def test_delete_missing_workspace_abandons_waiting_job_and_settles_on_reopen(
    server_factory: Any,
) -> None:
    """F3 (live open workspace): deleting the project folder while a job waits for an answer allows
    DELETE to abandon the job without recreating the folder; restart does not bring it back; later
    restoring and reopening settles the abandon entry (job cancelled, open questions released)."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("gone-live")
        root = Path(server.ows(ws).workspace.root)
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        q = await server.wait_question(ws, jid)
        assert q["status"] == "open"

        # Move the folder away (simulating deletion, while keeping a copy to test later restoration)
        backup = server_factory.tmp_path / "gone-live-backup"
        shutil.move(str(root), str(backup))
        assert not await asyncio.to_thread(root.exists)

        removed = await server.client.delete(f"/api/workspaces/{ws}", params={"cancel_jobs": "true"})
        assert removed.status_code == 200, removed.text
        body = removed.json()
        assert body["id"] == ws
        assert body["missing"] is True
        assert body["cancelled_jobs"] == [jid]
        assert not await asyncio.to_thread(root.exists), "must not create any file at the deleted path"
        assert ws not in {w.id for w in list_registered_workspaces()}
        assert not get_host().live_workflow_ids_for(ws, jid)
        runs = await runs_of(ws, jid)
        assert runs and all(status != "PENDING" for _, status in runs), runs
        entry = OrphanRegistry(server_factory.home).get(ws, jid)
        assert entry is not None and entry.decision == "abandon"

    # Server restart does not bring the removed project back
    async with server_factory.serve() as server2:
        host2 = get_host()
        assert host2 is not None
        await wait_until(
            lambda: not any(t.get_name() == "orange-jobs-reconcile" for t in host2.background),
            what="startup reconciliation to finish",
        )
        assert ws not in {w.id for w in list_registered_workspaces()}
        assert not await asyncio.to_thread(root.exists)

        # Restoring and opening the folder settles the abandon entry: job cancelled, open question released
        shutil.move(str(backup), str(root))
        opened = await server2.client.post("/api/workspaces", json={"path": str(root), "init": False})
        assert opened.status_code == 200 and opened.json()["id"] == ws
        settled = await server2.wait_state(ws, jid, "cancelled", limit_s=10)
        assert settled["reason"] == "jobs.orphan_abandoned"

        async def questions_released() -> bool:
            resp = await server2.client.get(f"/api/workspaces/{ws}/questions", params={"status": "open"})
            return resp.json()["items"] == []

        await wait_until(questions_released, what="open questions of abandoned job to be released")
        assert OrphanRegistry(server_factory.home).get(ws, jid) is None


async def test_delete_missing_workspace_after_restart_abandons_orphaned_job(
    server_factory: Any,
) -> None:
    """F3 (after restart, project not open in server, job orphaned): DELETE succeeds, abandons the
    orphaned job, stops its workflow, leaves nothing at the missing path, and a restart keeps it gone."""
    from orange_core.workspace import list_registered_workspaces

    ws, jid, root, _away = await _orphan(server_factory, scope_pipeline, "waiting_input")
    async with server_factory.serve() as server:
        await wait_orphaned_entry(server.client, ws, jid)
        assert ws not in {ow.id for ow in server.state.workspaces.opened()}
        assert not await asyncio.to_thread(root.exists)

        removed = await server.client.delete(f"/api/workspaces/{ws}", params={"cancel_jobs": "true"})
        assert removed.status_code == 200, removed.text
        body = removed.json()
        assert body["id"] == ws
        assert body["missing"] is True
        assert body["cancelled_jobs"] == [jid]
        assert not await asyncio.to_thread(root.exists)
        assert ws not in {w.id for w in list_registered_workspaces()}
        runs = await runs_of(ws, jid)
        assert runs and all(status != "PENDING" for _, status in runs), runs
        entry = OrphanRegistry(server_factory.home).get(ws, jid)
        assert entry is not None and entry.decision == "abandon"

    async with server_factory.serve():
        host2 = get_host()
        assert host2 is not None
        await wait_until(
            lambda: not any(t.get_name() == "orange-jobs-reconcile" for t in host2.background),
            what="startup reconciliation to finish",
        )
        assert ws not in {w.id for w in list_registered_workspaces()}
        assert not await asyncio.to_thread(root.exists)


# --- 9. round-3 review regressions (G1, G2, G7) ---------------------------------------------------


async def test_delete_refused_before_recovery_registers_waiting_job_task(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1(1): right after a server start, before DBOS recovery has registered the waiting job's
    task or opened the workspace, DELETE must still be refused via host_live_jobs and keep the entry."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("g1-restart")
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")

    # Hold recovered workflow startup before register_task so the workspace is unopened and
    # host_active_jobs returns [] — the exact window right after server start.
    gate = asyncio.Event()
    orig_run_job = workflows.run_job

    async def gated_run_job(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return await orig_run_job(*args, **kwargs)

    monkeypatch.setattr(workflows, "run_job", gated_run_job)
    try:
        async with server_factory.serve() as server2:
            assert ws not in {ow.id for ow in server2.state.workspaces.opened()}
            assert server2.state.workspaces.host_active_jobs(ws) == []

            refused = await server2.client.delete(f"/api/workspaces/{ws}")
            assert refused.status_code == 409, refused.text
            err = refused.json()["error"]
            assert err["code"] == "workspace.remove_jobs_active"
            assert jid in err["details"]["jobs"]
            assert ws in {w.id for w in list_registered_workspaces()}

            # Release recovery: the waiting job stays intact
            gate.set()
            await wait_until(lambda: get_host().live_workflow_ids_for(ws, jid), what="recovered task")
    finally:
        gate.set()


async def test_try_open_workspace_does_not_relist_removed_workspace_until_user_reopens(
    server_factory: Any,
) -> None:
    """G1(2): after a removal, try_open_workspace returns None and leaves the registry without the
    id; a user open lists it again and try_open_workspace works again."""
    from orange_core.workspace import list_registered_workspaces

    async with server_factory.serve() as server:
        ws = await server.new_workspace("g1-removed")
        root = Path(server.ows(ws).workspace.root)
        removed = await server.client.delete(f"/api/workspaces/{ws}")
        assert removed.status_code == 200, removed.text
        assert ws not in {w.id for w in list_registered_workspaces()}

        host = get_host()
        assert host is not None
        assert await asyncio.to_thread(try_open_workspace, host, ws, str(root)) is None
        assert ws not in {w.id for w in list_registered_workspaces()}
        assert ws not in {ow.id for ow in server.state.workspaces.opened()}

        # User open lists the folder again and unblocks try_open_workspace
        reopened = await server.client.post("/api/workspaces", json={"path": str(root), "init": False})
        assert reopened.status_code == 200 and reopened.json()["id"] == ws
        assert ws in {w.id for w in list_registered_workspaces()}
        ows = await asyncio.to_thread(try_open_workspace, host, ws, str(root))
        assert ows is not None and ows.id == ws


async def test_stale_pending_run_of_older_app_version_does_not_block_delete(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1(3): a stale PENDING workflow from an older ORANGE_WF_VERSION is never recovered and must
    not block workspace removal."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("g1-oldver")
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")

    db = sqlite3.connect(server_factory.home / "durable.sqlite")
    with db:
        db.execute(
            "UPDATE workflow_status SET application_version = 'orange-wf-0' WHERE workflow_uuid LIKE ?",
            (f"{ws}:%",),
        )
    db.close()

    # Keep the old-version run PENDING (skip startup reconciliation) to prove host_live_jobs ignores it.
    async def _noop_reconcile(_host: Any) -> None:
        return None

    monkeypatch.setattr(runner, "reconcile_jobs", _noop_reconcile)
    async with server_factory.serve() as server2:
        runs = await runs_of(ws, jid)
        assert runs == [("1", "PENDING")], runs
        assert await asyncio.to_thread(server2.state.workspaces.host_live_jobs, ws) == []
        removed = await server2.client.delete(f"/api/workspaces/{ws}")
        assert removed.status_code == 200, removed.text
        assert ws not in {w.id for w in list_registered_workspaces()}


async def test_delete_missing_workspace_refuses_without_cancel_jobs_flag_and_keeps_job_resumable(
    server_factory: Any,
) -> None:
    """G2 (server): moving a project folder away while a job waits causes DELETE without
    cancel_jobs=true to refuse with workspace.remove_would_cancel_jobs; the job stays untouched and
    completes once the folder is back; with cancel_jobs=true it abandons as before."""
    from orange_core.workspace import list_registered_workspaces

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("g2-refuse")
        root = Path(server.ows(ws).workspace.root)
        jid = (await start(server, ws))["id"]
        q = await server.wait_question(ws, jid)
        await server.wait_state(ws, jid, "waiting_input")

        backup = server_factory.tmp_path / "g2-refuse-backup"
        shutil.move(str(root), str(backup))
        assert not await asyncio.to_thread(root.exists)

        # Without cancel_jobs=true: refused, nothing recorded or stopped
        refused = await server.client.delete(f"/api/workspaces/{ws}")
        assert refused.status_code == 409, refused.text
        err = refused.json()["error"]
        assert err["code"] == "workspace.remove_would_cancel_jobs"
        assert err["details"]["jobs"] == [jid]
        assert jid in err["details"]["ids"]
        assert ws in {w.id for w in list_registered_workspaces()}
        assert OrphanRegistry(server_factory.home).get(ws, jid) is None
        assert await runs_of(ws, jid) == [("1", "PENDING")]

        # Bring the folder back: the job is still untouched and finishes once answered
        shutil.move(str(backup), str(root))
        await answer(server, ws, q["id"], "Surrogate models")
        done = await server.wait_state(ws, jid, "completed", limit_s=15)
        assert done["state"] == "completed"

        # Now start a second job, move the folder away, and confirm with cancel_jobs=true
        ws2 = await server.new_workspace("g2-confirm")
        root2 = Path(server.ows(ws2).workspace.root)
        jid2 = (await start(server, ws2))["id"]
        await server.wait_state(ws2, jid2, "waiting_input")
        backup2 = server_factory.tmp_path / "g2-confirm-backup"
        shutil.move(str(root2), str(backup2))
        ok = await server.client.delete(f"/api/workspaces/{ws2}", params={"cancel_jobs": "true"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["cancelled_jobs"] == [jid2]
        assert not await asyncio.to_thread(root2.exists)


async def test_moved_project_write_and_moved_busy_with_waiting_job(server_factory: Any) -> None:
    """G7: after moving an open project, requests by id return 404 workspace.not_found (missing) so
    the CLI reopens the new folder and writes land there without recreating the old path; with a
    waiting job, opening the new folder is refused with workspace.moved_busy."""
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace("g7-old")
        old_root = Path(server.ows(ws).workspace.root)
        new_root = server_factory.tmp_path / "g7-new"
        shutil.move(str(old_root), str(new_root))
        assert not await asyncio.to_thread(old_root.exists)

        # Requesting the moved workspace by id must NOT serve the stale object
        miss = await server.client.get(f"/api/workspaces/{ws}/direction")
        assert miss.status_code == 404, miss.text
        miss_err = miss.json()["error"]
        assert miss_err["code"] == "workspace.not_found"
        assert miss_err["details"]["missing"] is True
        assert miss_err["details"]["path"] == str(old_root)
        assert not await asyncio.to_thread(old_root.exists)

        # Opening from the new folder swaps the object; a direction write lands in new_root only
        reopened = await server.client.post("/api/workspaces", json={"path": str(new_root), "init": False})
        assert reopened.status_code == 200 and reopened.json()["id"] == ws
        cur = (await server.client.get(f"/api/workspaces/{ws}/direction")).json()
        saved = await server.client.put(
            f"/api/workspaces/{ws}/direction",
            json={"text": "Updated direction in moved folder", "revision": cur["revision"]},
        )
        assert saved.status_code == 200, saved.text
        assert not await asyncio.to_thread(old_root.exists), "must not recreate the old folder"
        new_dir_text = await asyncio.to_thread(
            (new_root / "direction" / "direction.md").read_text, encoding="utf-8"
        )
        assert "Updated direction in moved folder" in new_dir_text

        # Start a waiting job, move again -> opening the new folder is refused with workspace.moved_busy
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")
        third_root = server_factory.tmp_path / "g7-third"
        shutil.move(str(new_root), str(third_root))
        assert not await asyncio.to_thread(new_root.exists)

        miss2 = await server.client.get(f"/api/workspaces/{ws}/direction")
        assert miss2.status_code == 404 and miss2.json()["error"]["code"] == "workspace.not_found"
        refused = await server.client.post("/api/workspaces", json={"path": str(third_root), "init": False})
        assert refused.status_code == 409, refused.text
        err = refused.json()["error"]
        assert err["code"] == "workspace.moved_busy"
        assert err["details"]["open_path"] == str(new_root)
        assert not await asyncio.to_thread(new_root.exists)
        third_dir_text = await asyncio.to_thread(
            (third_root / "direction" / "direction.md").read_text, encoding="utf-8"
        )
        assert "Updated direction in moved folder" in third_dir_text


async def test_try_open_workspace_skips_replaced_folder_without_listing_other_project(
    server_factory: Any,
) -> None:
    """Finding B: try_open_workspace for A must skip a candidate path that now holds B, without
    opening or registering B as a side effect."""
    from orange_core.workspace import init_workspace, list_registered_workspaces

    async with server_factory.serve() as server:
        ws_a = await server.new_workspace("b-job-a")
        a_root = Path(server.ows(ws_a).workspace.root)
        # Create an unlisted project B, then swap it into A's path
        ws_b = await asyncio.to_thread(
            init_workspace, server_factory.tmp_path / "b-job-b", name="Beta", git=False, register=False
        )
        b_id, b_root = ws_b.id, ws_b.root
        ws_b.close()

        shutil.move(str(a_root), str(server_factory.tmp_path / "b-job-a-old"))
        shutil.move(str(b_root), str(a_root))

        host = get_host()
        assert host is not None
        assert await asyncio.to_thread(try_open_workspace, host, ws_a, str(a_root)) is None
        assert b_id not in {w.id for w in list_registered_workspaces()}
        assert b_id not in {ow.id for ow in server.state.workspaces.opened()}
