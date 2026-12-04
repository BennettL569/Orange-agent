"""Job contracts in the job host (plan D1′, DeerFlow ``batch_task``; plan §5.5 machine-wide scheduling):
verification receipts recorded once, the machine-wide capacity controller (``[jobs] max_running``) and
the delegation ledger, with scripted pipelines (DBOS on a fresh SQLite per test)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreResult
from orange_core.privacy.crash import list_crash_reports
from orange_server.jobs.capacity import CapacityController
from orange_server.jobs.host import get_host
from orange_server.jobs.receipts import record_receipt
from orange_server.jobs.runner import start_job
from orange_server.jobs.workflows import set_pipeline_override

from .test_jobs_api import answer, start

#: workspace id -> behaviour of :func:`dispatch_pipeline` ("hold" | "ask" | "quick")
BEHAVIOUR: dict[str, str] = {}
HOLD = asyncio.Event()
STARTED: list[str] = []


async def dispatch_pipeline(ctx: Any, services: Any, params: Any) -> ExploreResult:
    """``hold``: runs until :data:`HOLD` is set; ``ask``: waits for a blocking answer; ``quick``: done."""
    behaviour = BEHAVIOUR.get(services.workspace.id, "quick")
    STARTED.append(services.workspace.id)
    if behaviour == "hold":
        await HOLD.wait()  # a plain await: not a step, the recorded sequence stays the same
    elif behaviour == "ask":
        q = await ctx.step(
            "ask",
            lambda: services.questions.ask(
                "Which focus?",
                "Needed.",
                options=["A", "B"],
                category="scope",
                job_id=ctx.job_id,
                asked_by="direction_clarifier",
                idem=f"{ctx.job_id}:ask",
            ).model_dump(mode="json"),
        )
        await ctx.wait_for_answer(q["id"])
    await ctx.checkpoint()
    return ExploreResult(job_id=ctx.job_id, outcome="done", rounds=1)


def _setup(server: Any, max_running: int) -> None:
    global HOLD
    BEHAVIOUR.clear()
    STARTED.clear()
    HOLD = asyncio.Event()  # a fresh event on this test's loop
    set_pipeline_override("explore", dispatch_pipeline)
    state = server.state
    state.edit_app_config(
        lambda cfg: cfg.model_copy(update={"jobs": cfg.jobs.model_copy(update={"max_running": max_running})})
    )
    host = get_host()
    assert host is not None
    host.capacity._poll_s = 0.05  # fast re-checks in tests


async def _receipts(server: Any, ws: str, jid: str) -> list[Any]:
    events = server.ows(ws).workspace.events.read_all()
    return [e for e in events if e.type == "job.receipt_recorded" and e.subject == jid]


async def test_receipt_recorded_once_with_the_contract(jobs_server: Any) -> None:
    _setup(jobs_server, 4)
    ws = await jobs_server.new_workspace()
    job = await start(jobs_server, ws)
    assert [c["id"] for c in job["contract"]["acceptance_criteria"]] == [
        "report_written",
        "needs_input_asked",
        "within_budget",
    ]
    assert job["receipt"] is None and job["delegation"] == {"via": "user"}
    done = await jobs_server.wait_job(ws, job["id"], lambda j: j.get("receipt") is not None)
    receipt = done["receipt"]
    # the scripted pipeline writes no report: the receipt says so (the job itself is not affected)
    assert done["state"] == "completed" and receipt["passed"] is False
    by_id = {c["id"]: c for c in receipt["criteria"]}
    assert by_id["report_written"]["status"] == "failed"
    assert by_id["needs_input_asked"]["status"] == "passed"
    # bookkeeping again (a replay of the finished run): nothing new is recorded
    host = get_host()
    await asyncio.to_thread(record_receipt, host, jobs_server.ows(ws), job["id"])
    assert len(await _receipts(jobs_server, ws, job["id"])) == 1


async def test_cancelled_job_gets_a_partial_receipt(jobs_server: Any) -> None:
    _setup(jobs_server, 4)
    ws = await jobs_server.new_workspace()
    BEHAVIOUR[ws] = "hold"
    jid = (await start(jobs_server, ws))["id"]
    await jobs_server.wait_state(ws, jid, "running")
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code == 200, r.text
    HOLD.set()  # the pipeline reaches its checkpoint and honours the cancel itself
    done = await jobs_server.wait_job(ws, jid, lambda j: j.get("receipt") is not None)
    receipt = done["receipt"]
    assert done["state"] == "cancelled" and receipt["state"] == "cancelled"
    # a cancelled job had no obligation to finish: unmet criteria are not applicable
    assert {c["id"]: c["status"] for c in receipt["criteria"]}["report_written"] == "not_applicable"
    assert receipt["passed"] is True


async def test_second_job_waits_for_a_free_slot(jobs_server: Any) -> None:
    _setup(jobs_server, 1)
    ws1 = await jobs_server.new_workspace("one")
    ws2 = await jobs_server.new_workspace("two")
    BEHAVIOUR[ws1] = "hold"
    a = (await start(jobs_server, ws1))["id"]
    await jobs_server.wait_state(ws1, a, "running")
    b = (await start(jobs_server, ws2))["id"]
    queued = await jobs_server.wait_job(ws2, b, lambda j: j["queued"] is True)
    assert queued["state"] == "pending"
    await asyncio.sleep(0.3)
    assert (await jobs_server.job(ws2, b))["state"] == "pending" and ws2 not in STARTED
    HOLD.set()
    await jobs_server.wait_state(ws1, a, "completed")
    done = await jobs_server.wait_state(ws2, b, "completed")
    assert done["queued"] is False


async def test_waiting_for_an_answer_frees_the_slot(jobs_server: Any) -> None:
    _setup(jobs_server, 1)
    ws1 = await jobs_server.new_workspace("one")
    ws2 = await jobs_server.new_workspace("two")
    BEHAVIOUR[ws1] = "ask"
    a = (await start(jobs_server, ws1))["id"]
    await jobs_server.wait_state(ws1, a, "waiting_input")
    b = (await start(jobs_server, ws2))["id"]
    await jobs_server.wait_state(ws2, b, "completed")  # ran while the first one waited
    q = await jobs_server.wait_question(ws1, a)
    await answer(jobs_server, ws1, q["id"], "A", option_index=0)
    await jobs_server.wait_state(ws1, a, "completed")


async def test_cancel_while_reacquiring_slot_after_answer(jobs_server: Any) -> None:
    _setup(jobs_server, 1)
    ws = await jobs_server.new_workspace("asking")
    holder = await jobs_server.new_workspace("busy")
    BEHAVIOUR[ws] = "ask"
    BEHAVIOUR[holder] = "hold"
    jid = (await start(jobs_server, ws))["id"]
    await jobs_server.wait_state(ws, jid, "waiting_input")
    other = (await start(jobs_server, holder))["id"]
    await jobs_server.wait_state(holder, other, "running")
    question = await jobs_server.wait_question(ws, jid)
    await answer(jobs_server, ws, question["id"], "A", option_index=0)
    await jobs_server.wait_job(ws, jid, lambda j: j["queued"])
    response = await asyncio.wait_for(jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel"), 3)
    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    assert response.json()["has_report"] and response.json()["receipt"]["state"] == "cancelled"
    assert (await jobs_server.job(holder, other))["state"] == "running"
    HOLD.set()
    await jobs_server.wait_state(holder, other, "completed")


async def test_queued_job_can_be_cancelled_or_paused_and_the_limit_resized(jobs_server: Any) -> None:
    _setup(jobs_server, 1)
    ws1 = await jobs_server.new_workspace("one")
    ws2 = await jobs_server.new_workspace("two")
    ws3 = await jobs_server.new_workspace("three")
    BEHAVIOUR[ws1] = "hold"
    a = (await start(jobs_server, ws1))["id"]
    await jobs_server.wait_state(ws1, a, "running")

    b = (await start(jobs_server, ws2))["id"]
    await jobs_server.wait_job(ws2, b, lambda j: j["queued"] is True)
    r = await jobs_server.client.post(f"/api/workspaces/{ws2}/jobs/{b}/cancel")
    assert r.status_code == 200, r.text
    cancelled = await jobs_server.wait_state(ws2, b, "cancelled")
    assert cancelled["queued"] is False and ws2 not in STARTED

    c = (await start(jobs_server, ws3))["id"]
    await jobs_server.wait_job(ws3, c, lambda j: j["queued"] is True)
    # Pause and resume while A still holds the only slot.
    r = await jobs_server.client.post(f"/api/workspaces/{ws3}/jobs/{c}/pause")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "paused"
    r = await jobs_server.client.post(f"/api/workspaces/{ws3}/jobs/{c}/resume")
    assert r.status_code == 200, r.text
    await jobs_server.wait_job(ws3, c, lambda j: j["queued"] and j["state"] == "running")
    r = await asyncio.wait_for(jobs_server.client.post(f"/api/workspaces/{ws3}/jobs/{c}/cancel"), 3)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "cancelled" and r.json()["has_report"]
    assert r.json()["receipt"]["state"] == "cancelled" and ws3 not in STARTED

    d = (await start(jobs_server, ws3))["id"]
    await jobs_server.wait_job(ws3, d, lambda j: j["queued"])
    r = await jobs_server.client.patch("/api/config", json={"jobs": {"max_running": 2}})
    assert r.status_code == 200, r.text
    await jobs_server.wait_state(ws3, d, "completed")
    assert (await jobs_server.job(ws1, a))["state"] == "running"
    HOLD.set()
    await jobs_server.wait_state(ws1, a, "completed")


async def test_delegation_from_the_chat_and_from_an_answer(jobs_server: Any) -> None:
    _setup(jobs_server, 4)
    ws = await jobs_server.new_workspace()
    ows = jobs_server.ows(ws)
    job = await start_job(
        jobs_server.state,
        ows,
        "explore",
        {},
        actor=Actor.agent("chat"),
        delegation={"via": "chat", "conversation_id": "thread-1"},
    )
    view = await jobs_server.job(ws, job.id)
    assert view["delegation"] == {"via": "chat", "conversation_id": "thread-1"}
    assert view["created_by"] == {"kind": "agent", "id": "chat"}
    await jobs_server.wait_state(ws, job.id, "completed")
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs", params={"via": "chat"})
    assert [j["id"] for j in r.json()["items"]] == [job.id]
    r = await jobs_server.client.get(f"/api/workspaces/{ws}/jobs", params={"via": "nobody"})
    assert r.status_code == 422


async def test_capacity_controller_unit() -> None:
    limit = {"n": 1}
    cap = CapacityController(lambda: limit["n"], poll_s=0.02)
    await cap.acquire("w1", "ws", "J1")
    waiter = asyncio.create_task(cap.acquire("w2", "ws", "J2"))
    await asyncio.sleep(0.05)
    assert cap.is_queued("ws", "J2") and not waiter.done() and cap.running == 1
    cap.release("w1")
    await asyncio.wait_for(waiter, 1)
    assert cap.holds("w2") and not cap.is_queued("ws", "J2")
    # resize: a raised limit lets the next waiter in without a release
    third = asyncio.create_task(cap.acquire("w3", "ws", "J3"))
    await asyncio.sleep(0.05)
    assert not third.done()
    limit["n"] = 2
    await asyncio.wait_for(third, 1)
    # a cancelled waiter leaves no trace; release is idempotent
    fourth = asyncio.create_task(cap.acquire("w4", "ws", "J4"))
    await asyncio.sleep(0.05)
    fourth.cancel()
    await asyncio.gather(fourth, return_exceptions=True)
    assert not cap.is_queued("ws", "J4") and cap.running == 2
    cap.release("w2")
    cap.release("w2")
    assert cap.running == 1
    # a broken limit falls back to the default
    assert CapacityController(lambda: int("x")).limit() == 4


async def test_cancel_during_inbox_wait_records_receipt(jobs_server: Any) -> None:
    _setup(jobs_server, 1)
    ws = await jobs_server.new_workspace()
    BEHAVIOUR[ws] = "ask"
    jid = (await start(jobs_server, ws))["id"]
    await jobs_server.wait_state(ws, jid, "waiting_input")
    r = await jobs_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.json()["receipt"]["state"] == "cancelled"
    assert len(await _receipts(jobs_server, ws, jid)) == 1


@pytest.mark.parametrize(
    ("enabled", "error", "count"), [(True, RuntimeError, 1), (False, RuntimeError, 0), (True, OrangeError, 0)]
)
async def test_failed_job_receipt_and_crash_report(
    jobs_server: Any, enabled: bool, error: type[Exception], count: int
) -> None:
    async def fail(ctx: Any, services: Any, params: Any) -> None:
        raise error("sample failure")

    set_pipeline_override("explore", fail)
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.patch("/api/config", json={"telemetry": {"crash_reports": enabled}})
    assert r.status_code == 200
    jid = (await start(jobs_server, ws))["id"]
    done = await jobs_server.wait_job(ws, jid, lambda j: j.get("receipt") is not None)
    assert done["state"] == done["receipt"]["state"] == "failed"
    assert not done["receipt"]["passed"]
    assert len(await _receipts(jobs_server, ws, jid)) == 1
    reports = list_crash_reports(home=jobs_server.state.settings.home)
    assert len(reports) == count
    if reports:
        assert reports[0].where.kind == "job" and reports[0].where.job_kind == "explore"
