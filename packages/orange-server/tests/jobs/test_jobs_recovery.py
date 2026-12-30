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

        removed = await server.client.delete(f"/api/workspaces/{ws}")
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
        open_qs = (
            await server2.client.get(f"/api/workspaces/{ws}/questions", params={"status": "open"})
        ).json()["items"]
        assert open_qs == []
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

        removed = await server.client.delete(f"/api/workspaces/{ws}")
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
