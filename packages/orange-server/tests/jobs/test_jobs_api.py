"""Durable jobs through the HTTP API with scripted pipelines (DBOS on a fresh SQLite per test).

The pipelines here are small stand-ins written against ``orange_core.jobs.JobContext`` (like the
exploration engine's); they exercise the DBOS machinery: waiting for answers, pause / resume,
cancel, budget pauses, orphaned workspaces and in-process restarts with recovery.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from dbos import DBOS
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreResult, ScanResult, VerifyResult
from orange_core.jobs import JobState
from orange_server.jobs.host import get_host
from orange_server.jobs.workflows import set_pipeline_override

# --- scripted pipelines --------------------------------------------------------------------------


async def scope_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    """Ask a blocking scope question, wait for the answer, finish."""
    q = await ctx.step(
        "ask:scope",
        lambda: services.questions.ask(
            "Which sub-direction should the exploration focus on?",
            "The direction is coarse.",
            options=["Topology optimisation", "Surrogate models"],
            category="scope",
            job_id=ctx.job_id,
            asked_by="direction_clarifier",
            idem=f"{ctx.job_id}:ask:scope",
        ).model_dump(mode="json"),
    )
    answer = await ctx.wait_for_answer(q["id"])
    await ctx.checkpoint()
    await ctx.step(
        "progress:1",
        lambda: services.jobs.progress(
            ctx.job_id, {"round": 1, "max_rounds": 1, "phase": "done", "rounds_completed": 1}
        ),
    )
    return ExploreResult(
        job_id=ctx.job_id, outcome="done", rounds=1, summary={"answer": answer.answer if answer else None}
    )


ROUND_LOG: list[tuple[str, int]] = []


async def rounds_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    """``max_rounds`` rounds with a checkpoint and a durable sleep each; continues after a resume."""
    resumes = await ctx.step("resumes", lambda: services.jobs.get(ctx.job_id).resumes)
    done = await ctx.step("rounds_done", lambda: services.jobs.get(ctx.job_id).rounds_completed)
    total = params.max_rounds or 3
    for r in range(done, total):
        await ctx.checkpoint()
        ROUND_LOG.append((ctx.job_id, r))
        await ctx.step(
            f"round:{r}",
            lambda r=r: services.jobs.progress(
                ctx.job_id,
                {"round": r + 1, "max_rounds": total, "phase": "exploring", "rounds_completed": r + 1},
                idem=f"{ctx.job_id}:{resumes}:round:{r}",
            ),
        )
        await ctx.sleep(0.15)
    return ExploreResult(job_id=ctx.job_id, outcome="done", rounds=total)


async def budget_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    def charge() -> None:
        raise BudgetExceeded("explore window budget used up", details={"scope": "explore"})

    await ctx.checkpoint()
    await ctx.step("charge", charge)
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def failing_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    await ctx.step("boom", lambda: 1 / 0)
    return ExploreResult(job_id=ctx.job_id, outcome="done")


async def scan_pipeline(ctx: Any, services: Any, params: Any) -> ScanResult:
    await ctx.step("scan", lambda: None)
    return ScanResult(job_id=ctx.job_id, outcome="done", subdirections=[{"id": "S1", "title": "x"}])


async def verify_pipeline(ctx: Any, services: Any, params: Any) -> VerifyResult:
    return VerifyResult(
        job_id=ctx.job_id, outcome="done", outcomes={pid: "verified" for pid in params.point_ids}
    )


async def start(server: Any, ws: str, kind: str = "explore", **params: Any) -> dict[str, Any]:
    r = await server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "params": params})
    assert r.status_code == 202, r.text
    return r.json()


async def answer(server: Any, ws: str, qid: str, text: str, option_index: int | None = None) -> None:
    body: dict[str, Any] = {"answer": text}
    if option_index is not None:
        body["option_index"] = option_index
    r = await server.client.post(f"/api/workspaces/{ws}/questions/{qid}/answer", json=body)
    assert r.status_code == 200, r.text


async def workflows_of(ws: str, job_id: str, *, limit_s: float = 10.0) -> list[Any]:
    """The job's DBOS workflows once none of them is still running.

    A pipeline writes the job's final state before it returns, and DBOS records the workflow's
    status only after that, so a test that saw ``completed`` can still read ``PENDING`` for a
    moment (seen under the load of the full suite)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit_s
    while True:
        runs = await DBOS.list_workflows_async(
            workflow_id_prefix=f"{ws}:{job_id}:", load_input=False, load_output=True
        )
        if not any(w.status in ("PENDING", "ENQUEUED") for w in runs) or loop.time() >= deadline:
            return runs
        await asyncio.sleep(0.05)


# --- tests ---------------------------------------------------------------------------------------


async def test_explore_waits_for_the_scope_answer_then_completes(jobs_server: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    job = await start(jobs_server, ws, max_rounds=1, depth="quick", hours=1, budget=5, prevent_sleep=False)
    assert job["kind"] == "explore"
    assert job["params"] == {
        "max_rounds": 1,
        "depth": "quick",
        "hours": 1.0,
        "budget": 5.0,
        "prevent_sleep": False,
    }
    jid = job["id"]

    waiting = await jobs_server.wait_state(ws, jid, "waiting_input")
    assert waiting["workflow_id"] == f"{ws}:{jid}:1"
    q = await jobs_server.wait_question(ws, jid)
    assert q["category"] == "scope" and q["blocking"] is True

    # a second exploration is refused while this one is active
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {}})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "job.already_running"
    assert r.json()["error"]["details"]["job_id"] == jid

    await answer(jobs_server, ws, q["id"], "Surrogate models", option_index=1)
    done = await jobs_server.wait_state(ws, jid, "completed")
    assert done["progress"]["phase"] == "done"
    runs = await workflows_of(ws, jid)
    assert [(w.workflow_id, w.status) for w in runs] == [(f"{ws}:{jid}:1", "SUCCESS")]
    assert runs[0].output["result"]["summary"] == {"answer": "Surrogate models"}

    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs")
    assert [j["id"] for j in r.json()["items"]] == [jid]
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "report.not_found"


async def test_answers_written_outside_the_route_reach_the_job(jobs_server: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    q = await jobs_server.wait_question(ws, jid)
    await jobs_server.wait_state(ws, jid, "waiting_input")
    # e.g. a chat tool or another service: no on_answer call, the event subscription delivers it
    ows = jobs_server.ows(ws)
    await asyncio.to_thread(ows.questions.answer, q["id"], "Topology optimisation", actor=Actor.user("web"))
    await jobs_server.wait_state(ws, jid, "completed")


async def test_pause_and_resume_continue_from_persisted_state(jobs_server: Any) -> None:
    set_pipeline_override("explore", rounds_pipeline)
    ROUND_LOG.clear()
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws, max_rounds=6))["id"]
    await jobs_server.wait_job(ws, jid, lambda j: (j["progress"] or {}).get("rounds_completed", 0) >= 2)

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    assert r.status_code == 200, r.text
    paused = await jobs_server.wait_state(ws, jid, "paused")
    assert paused["reason"] == "user"
    rounds_before = paused["rounds_completed"]
    assert 2 <= rounds_before < 6

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    assert r.status_code == 409  # already paused

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
    assert r.status_code == 200, r.text
    done = await jobs_server.wait_state(ws, jid, "completed")
    assert done["rounds_completed"] == 6
    assert done["resumes"] == 1
    assert done["workflow_id"] == f"{ws}:{jid}:2"
    rounds = [r for j, r in ROUND_LOG if j == jid]
    assert rounds == list(range(6))  # no round ran twice
    runs = sorted((w.workflow_id, w.status) for w in await workflows_of(ws, jid))
    assert runs == [(f"{ws}:{jid}:1", "SUCCESS"), (f"{ws}:{jid}:2", "SUCCESS")]


async def test_pause_while_waiting_is_immediate_and_resume_waits_again(jobs_server: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    q = await jobs_server.wait_question(ws, jid)
    await jobs_server.wait_state(ws, jid, "waiting_input")

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    assert r.status_code == 200
    assert r.json()["state"] == "paused"
    runs = await workflows_of(ws, jid)
    assert [w.status for w in runs] == ["CANCELLED"]
    assert get_host() is not None and not get_host().live_workflow_ids_for(ws, jid)

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
    assert r.status_code == 200, r.text
    await jobs_server.wait_state(ws, jid, "waiting_input")
    assert [x["id"] for x in await jobs_server.open_questions(ws)] == [q["id"]]  # same question, reused
    await answer(jobs_server, ws, q["id"], "Topology optimisation")
    await jobs_server.wait_state(ws, jid, "completed")


async def test_cancel_while_waiting_releases_the_question(jobs_server: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    q = await jobs_server.wait_question(ws, jid)
    await jobs_server.wait_state(ws, jid, "waiting_input")

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code == 200
    assert r.json()["state"] == "cancelled"
    assert await jobs_server.open_questions(ws) == []
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/questions/{q['id']}")
    assert r.json()["status"] == "cancelled"
    assert [w.status for w in await workflows_of(ws, jid)] == ["CANCELLED"]
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
    assert r.status_code == 409
    # a new exploration may start now
    set_pipeline_override("explore", budget_pipeline)
    await start(jobs_server, ws)


async def test_cancel_while_running_is_cooperative(jobs_server: Any) -> None:
    set_pipeline_override("explore", rounds_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws, max_rounds=20))["id"]
    await jobs_server.wait_job(ws, jid, lambda j: (j["progress"] or {}).get("rounds_completed", 0) >= 1)
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code == 200
    done = await jobs_server.wait_state(ws, jid, "cancelled")
    assert done["rounds_completed"] < 20
    assert [w.status for w in await workflows_of(ws, jid)] == ["SUCCESS"]


async def test_budget_exhaustion_pauses_the_job(jobs_server: Any) -> None:
    set_pipeline_override("explore", budget_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    paused = await jobs_server.wait_state(ws, jid, "paused")
    assert paused["reason"] == "budget"


async def test_pipeline_errors_fail_the_job(jobs_server: Any) -> None:
    set_pipeline_override("explore", failing_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws))["id"]
    failed = await jobs_server.wait_state(ws, jid, "failed")
    assert failed["error"] == "internal: ZeroDivisionError"


async def test_scan_and_batch_verify_routes(jobs_server: Any) -> None:
    set_pipeline_override("scan", scan_pipeline)
    set_pipeline_override("verify", verify_pipeline)
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r.status_code == 202, r.text
    scan = r.json()
    assert scan["kind"] == "scan"
    await jobs_server.wait_state(ws, scan["id"], "completed")

    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": ["P0001", "P0002"], "depth": "quick"}
    )
    assert r.status_code == 202, r.text
    verify = r.json()
    assert verify["params"] == {"point_ids": ["P0001", "P0002"], "depth": "quick"}
    await jobs_server.wait_state(ws, verify["id"], "completed")
    runs = await workflows_of(ws, verify["id"])
    assert runs[0].output["result"]["outcomes"] == {"P0001": "verified", "P0002": "verified"}


async def test_invalid_requests(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    cases = [
        ({"kind": "explode", "params": {}}, "jobs.invalid_kind"),
        ({"kind": "explore", "params": {"max_rounds": 51}}, "jobs.invalid_params"),
        ({"kind": "explore", "params": {"hours": -1}}, "jobs.invalid_params"),
        ({"kind": "explore", "params": {"depth": "extreme"}}, "jobs.invalid_params"),
        ({"kind": "explore", "params": {"colour": "red"}}, "jobs.invalid_params"),
        # the user's reasons leave the computer only after a clear "true"
        *(({"kind": "explore", "params": {"use_my_reasons": v}}, "jobs.invalid_params") for v in ("true", "yes", 1)),
        ({"kind": "verify", "params": {}}, "jobs.invalid_params"),
    ]
    for body, code in cases:
        r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs", json=body)
        assert r.status_code == 422, (body, r.text)
        assert r.json()["error"]["code"] == code, body
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs/J0042")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "job.not_found"
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/J0042/explode")
    assert r.status_code == 422
    # mutations need the client header (security middleware)
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "scan", "params": {}}, headers={"X-Orange-Client": ""}
    )
    assert r.status_code in (400, 403)


async def test_lost_jobs_are_reconciled(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    # a job whose workflow was never started (e.g. crash between create and start)
    job = await asyncio.to_thread(ows.jobs.create, "scan", {}, actor=Actor.user("cli"))
    await asyncio.to_thread(ows.jobs.set_state, job.id, JobState.RUNNING, actor=Actor.system("test"))
    get_host().reconciled.discard(ws)
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs")
    item = next(j for j in r.json()["items"] if j["id"] == job.id)
    assert item["state"] == "failed"
    assert item["reason"] == "jobs.lost"  # a stable code: errors.jobs.lost


# --- restarts, recovery and orphans (two app lifespans on the same ORANGE_HOME) ---------------------


async def test_restart_recovers_a_waiting_job_and_delivers_the_answer(server_factory: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        q = await server.wait_question(ws, jid)
        await server.wait_state(ws, jid, "waiting_input")
    # "crash": the execution was cancelled with the server, the workflow stays PENDING
    assert [w.status for w in await _statuses(server_factory.home, ws, jid)] == ["PENDING"]

    async with server_factory.serve() as server2:
        # DBOS recovers the workflow (it replays the recorded steps and waits again)
        await _wait_live(ws, jid)
        assert (await server2.job(ws, jid))["state"] == "waiting_input"
        await answer(server2, ws, q["id"], "Surrogate models")
        done = await server2.wait_state(ws, jid, "completed")
        assert done["workflow_id"] == f"{ws}:{jid}:1"
        steps = await DBOS.list_workflow_steps_async(f"{ws}:{jid}:1")
        assert [s["function_name"] for s in steps].count("ask:scope") == 1
        # one question only (the recovered run replayed the recorded ask)
        r = await server2.client.get(f"/api/workspaces/{ws}/questions", params={"status": "all"})
        assert len(r.json()["items"]) == 1


async def test_orphaned_job_resume_and_abandon(server_factory: Any) -> None:
    set_pipeline_override("explore", scope_pipeline)
    tmp_path = server_factory.tmp_path
    async with server_factory.serve() as server:
        root = server.workspace_path
        ws_a = await server.new_workspace("a")
        ws_b = await server.new_workspace("b")
        job_a = (await start(server, ws_a))["id"]
        job_b = (await start(server, ws_b))["id"]
        qa = await server.wait_question(ws_a, job_a)
        await server.wait_state(ws_a, job_a, "waiting_input")
        await server.wait_state(ws_b, job_b, "waiting_input")

    # both workspace folders become unreachable (external drive unplugged)
    shutil.move(str(root / "a"), str(tmp_path / "a-away"))
    shutil.move(str(root / "b"), str(tmp_path / "b-away"))

    async with server_factory.serve() as server2:
        client2 = server2.client
        items = await _wait_orphans(client2, 2)
        assert {(i["workspace_id"], i["job_id"]) for i in items} == {(ws_a, job_a), (ws_b, job_b)}

        r = await client2.post(f"/api/jobs/orphaned/{ws_a}/{job_a}/resume")
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "jobs.workspace_unreachable"
        r = await client2.post(f"/api/jobs/orphaned/{ws_b}/{job_b}/abandon")
        assert r.status_code == 200 and r.json()["decision"] == "abandon"
        r = await client2.post("/api/jobs/orphaned/nope/J0001/abandon")
        assert r.status_code == 404

        # the drive is back
        shutil.move(str(tmp_path / "a-away"), str(root / "a"))
        shutil.move(str(tmp_path / "b-away"), str(root / "b"))
        r = await client2.post(f"/api/jobs/orphaned/{ws_a}/{job_a}/resume")
        assert r.status_code == 200, r.text
        await server2.wait_state(ws_a, job_a, "waiting_input")
        await answer(server2, ws_a, qa["id"], "Surrogate models")
        done = await server2.wait_state(ws_a, job_a, "completed")
        assert done["workflow_id"] == f"{ws_a}:{job_a}:1"

        # the abandoned job is written as cancelled once its workspace is seen again
        get_host().reconciled.discard(ws_b)
        r = await client2.get(f"/api/workspaces/{ws_b}/jobs")
        item = next(j for j in r.json()["items"] if j["id"] == job_b)
        assert item["state"] == "cancelled"
        assert item["reason"] == "jobs.orphan_abandoned"
        r = await client2.get("/api/jobs/orphaned")
        assert r.json()["items"] == []


async def _statuses(home: Path, ws: str, jid: str) -> list[Any]:
    """Read DBOS state without launching it (a launch would recover the workflow)."""
    from dbos import DBOSClient

    def read() -> list[Any]:
        client = DBOSClient(system_database_url=f"sqlite:///{home / 'durable.sqlite'}")
        try:
            return client.list_workflows(workflow_id_prefix=f"{ws}:{jid}:", load_input=False)
        finally:
            client.destroy()

    return await asyncio.to_thread(read)


async def _wait_live(ws: str, jid: str, limit_s: float = 15.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit_s
    while asyncio.get_running_loop().time() < deadline:
        host = get_host()
        if host is not None and host.live_workflow_ids_for(ws, jid):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the workflow was not recovered")


async def _wait_orphans(client: Any, n: int, limit_s: float = 15.0) -> list[dict[str, Any]]:
    deadline = asyncio.get_running_loop().time() + limit_s
    items: list[dict[str, Any]] = []
    while asyncio.get_running_loop().time() < deadline:
        r = await client.get("/api/jobs/orphaned")
        items = r.json()["items"]
        if len(items) >= n:
            return items
        await asyncio.sleep(0.05)
    raise AssertionError(f"orphans not recorded: {items}")


async def test_prevent_sleep_keeps_the_machine_awake_while_the_job_runs(jobs_server: Any) -> None:
    from orange_server.jobs.keep_awake import KeepAwake

    host = get_host()
    host.keep_awake = KeepAwake(command=["sleep", "30"])
    set_pipeline_override("explore", scope_pipeline)
    ws = await jobs_server.new_workspace()
    jid = (await start(jobs_server, ws, prevent_sleep=True))["id"]
    q = await jobs_server.wait_question(ws, jid)
    await jobs_server.wait_state(ws, jid, "waiting_input")
    assert host.keep_awake.active() == [f"{ws}:{jid}:1"]
    await answer(jobs_server, ws, q["id"], "Surrogate models")
    await jobs_server.wait_state(ws, jid, "completed")
    for _ in range(50):
        if not host.keep_awake.active():
            break
        await asyncio.sleep(0.02)
    assert host.keep_awake.active() == []

    # without consent nothing is started
    set_pipeline_override("explore", budget_pipeline)
    jid2 = (await start(jobs_server, ws))["id"]
    await jobs_server.wait_state(ws, jid2, "paused")
    assert host.keep_awake.active() == []


async def test_jobs_unavailable_without_dbos(orange_home: Path, tmp_path: Path) -> None:
    import httpx
    from orange_server.app import create_app
    from orange_server.settings import ServerSettings

    settings = ServerSettings(port=8765, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
    app = create_app(settings, enable_jobs=True)
    async with app.router.lifespan_context(app):
        headers = {"Authorization": f"Bearer {app.state.orange.auth.token}", "X-Orange-Client": "cli"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765", headers=headers
        ) as client:
            r = await client.post("/api/workspaces", json={"path": str(tmp_path / "w"), "init": True})
            ws = r.json()["id"]
            r = await client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "scan", "params": {}})
            assert r.status_code == 503
            assert r.json()["error"]["code"] == "jobs.unavailable"
            r = await client.get(f"/api/workspaces/{ws}/jobs")
            assert r.status_code == 200 and r.json() == {"items": []}


async def test_runs_of_an_older_workflow_version_are_paused_for_resume(server_factory: Any) -> None:
    """After a deliberate ORANGE_WF_VERSION bump, pending runs of the old version never recover:
    the startup reconciliation cancels them and pauses the job; resume starts a new run."""
    import sqlite3

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        q = await server.wait_question(ws, jid)
        await server.wait_state(ws, jid, "waiting_input")

    db = sqlite3.connect(server_factory.home / "durable.sqlite")
    with db:
        db.execute(
            "UPDATE workflow_status SET application_version = 'orange-wf-0' WHERE workflow_uuid LIKE ?",
            (f"{ws}:%",),
        )
    db.close()

    async with server_factory.serve() as server2:
        paused = await server2.wait_state(ws, jid, "paused")
        assert paused["reason"] == "jobs.upgraded"
        assert [w.status for w in await workflows_of(ws, jid)] == ["CANCELLED"]
        r = await server2.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
        assert r.status_code == 200, r.text
        await server2.wait_state(ws, jid, "waiting_input")
        await answer(server2, ws, q["id"], "Surrogate models")
        done = await server2.wait_state(ws, jid, "completed")
        assert done["workflow_id"] == f"{ws}:{jid}:2"


async def test_failed_workflows_are_reconciled_at_startup(server_factory: Any) -> None:
    import sqlite3

    set_pipeline_override("explore", scope_pipeline)
    async with server_factory.serve() as server:
        ws = await server.new_workspace()
        jid = (await start(server, ws))["id"]
        await server.wait_state(ws, jid, "waiting_input")

    db = sqlite3.connect(server_factory.home / "durable.sqlite")
    with db:
        db.execute(
            "UPDATE workflow_status SET status = 'MAX_RECOVERY_ATTEMPTS_EXCEEDED' WHERE workflow_uuid LIKE ?",
            (f"{ws}:%",),
        )
    db.close()

    async with server_factory.serve() as server2:
        failed = await server2.wait_state(ws, jid, "failed")
        assert failed["reason"] == "jobs.workflow_max_recovery_attempts_exceeded"
        assert "MAX_RECOVERY_ATTEMPTS_EXCEEDED" in failed["error"]


async def test_batch_verify_revise_starts_job_and_refuses_ineligible_before_creating_job(
    jobs_server: Any,
) -> None:
    set_pipeline_override("verify", verify_pipeline)
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)

    score = {
        "value": 3.5,
        "evidence": ["card"],
        "judges": [
            {"model": "openai:gpt-5", "family": "gpt", "value": 3.5},
            {"model": "anthropic:claude", "family": "claude", "value": 3.5},
            {"model": "deepseek:v3", "family": "deepseek", "value": 3.5},
        ],
    }
    good_scores = {d: score for d in "NSFVC"}

    # Ineligible user point: POST /points:verify {revise: true} refuses 409 BEFORE creating any job
    user_pid = await asyncio.to_thread(lambda: ows.points.add_user_point("User idea", actor=Actor.user()).id)
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [user_pid], "revise": True}
    )
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "point.revise_refused"
    assert r.json()["error"]["details"]["reason"] == "user_origin"
    assert (await jobs_server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"] == []

    # Eligible rejected agent point with failed reviews: starts verify job with params.revise == True
    def make_rejected() -> str:
        pid = ows.points.create_candidate(
            title="Agent idea", problem="p", hypothesis="h", method="m", scores=good_scores
        ).id
        ows.points.transition(pid, "enqueue")
        ows.points.transition(pid, "start_verify")
        ows.points.finish_verification(
            pid,
            "rejected",
            evidence_type="reasoning",
            reasoning_reviews=[
                {"model": "openai:gpt-5", "family": "gpt", "passed": False, "rationale": "flaw"},
                {"model": "anthropic:claude", "family": "claude", "passed": False, "rationale": "flaw 2"},
            ],
        )
        return pid

    pid = await asyncio.to_thread(make_rejected)
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [pid], "revise": True}
    )
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["params"] == {"point_ids": [pid], "revise": True}
    await jobs_server.wait_state(ws, job["id"], "completed")

