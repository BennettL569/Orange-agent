"""DbosJobContext on a real DBOS (fresh SQLite per test): steps, replay, answers, control."""

from __future__ import annotations

import asyncio
import pickle
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from dbos import DBOS, SetWorkflowID
from orange_core.clock import frozen_clock
from orange_core.errors import BudgetExceeded
from orange_core.jobs import Answer, Control, JobCancelled, JobPaused
from orange_core.runtime_api import AgentTimeout, NeedsInput, NeedsInputRaised
from orange_server.jobs import context as ctx_mod
from orange_server.jobs.context import DbosJobContext, answer_message, answer_topic, ensure_picklable
from orange_server.jobs.errors import JobStepError

CALLS: list[str] = []
STATE: dict[str, Any] = {}


def _ctx(**kwargs: Any) -> DbosJobContext:
    return DbosJobContext("J0001", "ws-1", **kwargs)


@DBOS.workflow(name="test.ctx.steps")
async def steps_wf(tag: str) -> dict[str, Any]:
    lock = threading.Lock()  # unpicklable: closures and arguments are never persisted
    ctx = _ctx()

    def sync_step(x: int, guard: threading.Lock) -> dict[str, Any]:
        with guard:
            CALLS.append(f"sync:{x}:{threading.current_thread() is threading.main_thread()}")
        return {"x": x}

    async def async_step(x: int) -> list[int]:
        CALLS.append(f"async:{x}")
        return [x, x + 1]

    a = await ctx.step("one", sync_step, 1, guard=lock)  # an unpicklable argument is fine too
    b = await ctx.step("two", async_step, 2)
    c = await ctx.step("three", lambda: async_step(3))  # sync callable returning an awaitable
    now = await ctx.now()
    return {"a": a, "b": b, "c": c, "now": now.isoformat(), "steps": ctx.steps}


async def test_steps_are_checkpointed_and_replayed(dbos_fresh: Any) -> None:
    CALLS.clear()
    with frozen_clock(datetime(2026, 11, 27, 12, tzinfo=UTC)):
        with SetWorkflowID("ctx-steps-1"):
            first = await steps_wf("x")
    assert first["a"] == {"x": 1}
    assert first["b"] == [2, 3]
    assert first["c"] == [3, 4]
    assert first["now"].startswith("2026-11-27T12:00:00")
    # the sync step ran in a worker thread, not on the event loop
    assert CALLS == ["sync:1:False", "async:2", "async:3"]
    steps = await DBOS.list_workflow_steps_async("ctx-steps-1")
    assert [s["function_name"] for s in steps] == ["one", "two", "three", "clock:now"]

    CALLS.clear()
    with SetWorkflowID("ctx-steps-1"):
        again = await steps_wf("x")
    assert again == first
    assert CALLS == []  # nothing re-ran


@DBOS.workflow(name="test.ctx.errors")
async def errors_wf() -> list[str]:
    ctx = _ctx()
    out: list[str] = []
    try:
        await ctx.step("budget", _raise_budget)
    except BudgetExceeded as exc:
        out.append(f"budget:{exc.details.get('limit')}")
    try:
        await ctx.step("needs", _raise_needs)
    except NeedsInputRaised as exc:
        out.append(f"needs:{exc.needs_input.question if exc.needs_input else None}")
    return out


def _raise_budget() -> None:
    raise BudgetExceeded("over budget", details={"limit": 5})


def _raise_needs() -> None:
    raise NeedsInputRaised(NeedsInput(question="Which dataset?", why="it matters"))


async def test_step_errors_keep_their_type_and_survive_pickling(dbos_fresh: Any) -> None:
    with SetWorkflowID("ctx-err-1"):
        assert await errors_wf() == ["budget:5", "needs:Which dataset?"]
    steps = await DBOS.list_workflow_steps_async("ctx-err-1")
    assert [s["function_name"] for s in steps] == ["budget", "needs"]
    # the recorded errors deserialize (NeedsInputRaised needs the generic reducer)
    assert all(s["error"] is not None for s in steps)
    assert isinstance(steps[1]["error"], NeedsInputRaised)


def test_ensure_picklable() -> None:
    exc = NeedsInputRaised(NeedsInput(question="q", why="w"))
    safe = ensure_picklable(exc)
    assert safe is exc
    copy = pickle.loads(pickle.dumps(exc))
    assert isinstance(copy, NeedsInputRaised)
    assert copy.needs_input is not None and copy.needs_input.question == "q"

    class Local(Exception):  # not importable -> cannot be pickled at all
        pass

    replaced = ensure_picklable(Local("secret sk-abcdefghijklmnopqrstuvwx"))
    assert isinstance(replaced, JobStepError)
    assert replaced.details["type"].endswith("Local")
    pickle.loads(pickle.dumps(replaced))


ATTEMPTS: list[int] = []


@DBOS.workflow(name="test.ctx.retry")
async def retry_wf() -> str:
    ctx = _ctx()

    async def flaky() -> str:
        ATTEMPTS.append(1)
        if len(ATTEMPTS) < 2:
            raise AgentTimeout("slow model")
        return "ok"

    return await ctx.step("flaky", flaky)


async def test_transient_failures_are_retried_inside_one_step(
    dbos_fresh: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ctx_mod, "_RETRY_DELAY_S", 0.01)
    ATTEMPTS.clear()
    with SetWorkflowID("ctx-retry-1"):
        assert await retry_wf() == "ok"
    assert len(ATTEMPTS) == 2
    steps = await DBOS.list_workflow_steps_async("ctx-retry-1")
    assert [s["function_name"] for s in steps] == ["flaky"]


@DBOS.workflow(name="test.ctx.control")
async def control_wf() -> str:
    ctx = _ctx(read_control=lambda: STATE["control"])
    try:
        await ctx.checkpoint()
    except JobPaused:
        return "paused"
    except JobCancelled:
        return "cancelled"
    return "run"


async def test_checkpoint(dbos_fresh: Any) -> None:
    for i, (control, expected) in enumerate(
        [(Control.RUN, "run"), (Control.PAUSE, "paused"), (Control.CANCEL, "cancelled")]
    ):
        STATE["control"] = control
        with SetWorkflowID(f"ctx-control-{i}"):
            assert await control_wf() == expected
    # replay returns the recorded control, whatever it is now
    STATE["control"] = Control.RUN
    with SetWorkflowID("ctx-control-1"):
        assert await control_wf() == "paused"


@DBOS.workflow(name="test.ctx.wait")
async def wait_wf(qid: str, wait_s: float | None) -> dict[str, Any] | None:
    events: list[str] = STATE.setdefault("events", [])
    ctx = _ctx(
        read_answer=lambda q: STATE["answers"].get(q, {"status": "open"}),
        on_waiting=lambda q, n: events.append(f"waiting:{q}:{n}"),
        on_resumed=lambda q, n: events.append(f"resumed:{q}:{n}"),
        recv_chunk_s=STATE.get("chunk", 900.0),
    )
    answer = await ctx.wait_for_answer(qid, wait_s)
    return answer.model_dump(mode="json") if answer else None


async def test_wait_for_answer_by_message(dbos_fresh: Any) -> None:
    STATE.update(answers={}, events=[])
    with SetWorkflowID("ctx-wait-1"):
        handle = await DBOS.start_workflow_async(wait_wf, "Q0001", None)
    await asyncio.sleep(0.2)
    assert STATE["events"] == ["waiting:Q0001:1"]
    answer = Answer(question_id="Q0001", answer="option B", option_index=1)
    await DBOS.send_async("ctx-wait-1", answer_message(answer), topic=answer_topic("Q0001"))
    result = await asyncio.wait_for(handle.get_result(), 5)
    assert result == answer.model_dump(mode="json")
    assert STATE["events"] == ["waiting:Q0001:1", "resumed:Q0001:1"]


async def test_wait_for_answer_already_answered_and_cancelled(dbos_fresh: Any) -> None:
    answer = Answer(question_id="Q0002", answer="yes")
    STATE.update(
        answers={
            "Q0002": {"status": "answered", "answer": answer.model_dump(mode="json")},
            "Q0003": {"status": "cancelled"},
        },
        events=[],
    )
    with SetWorkflowID("ctx-wait-2"):
        assert await wait_wf("Q0002", None) == answer.model_dump(mode="json")
    with SetWorkflowID("ctx-wait-3"):
        assert await wait_wf("Q0003", None) is None
    assert STATE["events"] == []  # no waiting at all


async def test_wait_for_answer_timeout_and_recheck(dbos_fresh: Any) -> None:
    STATE.update(answers={}, events=[], chunk=0.1)
    try:
        with SetWorkflowID("ctx-wait-4"):
            assert await wait_wf("Q0004", 0.25) is None
        steps = await DBOS.list_workflow_steps_async("ctx-wait-4")
        names = [s["function_name"] for s in steps]
        assert names[0] == "answer:Q0004:1:check:0"
        assert names.count("DBOS.recv") == 3  # 0.1 + 0.1 + 0.05

        # the inbox re-check after a chunk finds an answer whose message was lost
        with SetWorkflowID("ctx-wait-5"):
            handle = await DBOS.start_workflow_async(wait_wf, "Q0005", None)
        await asyncio.sleep(0.05)
        late = Answer(question_id="Q0005", answer="late")
        STATE["answers"]["Q0005"] = {"status": "answered", "answer": late.model_dump(mode="json")}
        assert await asyncio.wait_for(handle.get_result(), 5) == late.model_dump(mode="json")
    finally:
        STATE.pop("chunk", None)


@DBOS.workflow(name="test.ctx.wait_guard")
async def guarded_wf() -> str:
    def guard(q: str, n: int) -> None:
        raise JobPaused("pause requested")

    ctx = _ctx(on_waiting=guard)
    try:
        await ctx.wait_for_answer("Q0009")
    except JobPaused:
        return "paused"
    return "waited"


async def test_on_waiting_may_pause(dbos_fresh: Any) -> None:
    with SetWorkflowID("ctx-guard-1"):
        assert await guarded_wf() == "paused"


async def test_outside_a_workflow_steps_are_plain_calls(dbos_fresh: Any) -> None:
    ctx = _ctx()
    assert await ctx.step("plain", lambda: 41 + 1) == 42
    await ctx.sleep(0.01)


PARALLEL_RUNS: list[str] = []


@DBOS.workflow(name="test.ctx.parallel")
async def parallel_wf() -> list[Any]:
    ctx = _ctx(read_answer=lambda q: {"status": "open"})

    async def work(i: int) -> int:
        PARALLEL_RUNS.append(f"w{i}")
        await asyncio.sleep(0.01 * (3 - i))  # finish in reverse order
        return i * 10

    results = await asyncio.gather(*[ctx.step(f"par:{i}", work, i) for i in range(3)])
    tail = await ctx.step("after", lambda: "tail")
    answer = await ctx.wait_for_answer("Q0100")
    return [*results, tail, answer.answer if answer else None]


async def test_parallel_steps_replay_deterministically_after_a_restart(tmp_path: Any) -> None:
    """Steps started together with asyncio.gather get their ids in start order; a recovered
    execution (new DBOS launch on the same database) replays them without re-running."""
    from orange_server.jobs import dbos_setup

    db = tmp_path / "par.sqlite"
    PARALLEL_RUNS.clear()
    with dbos_setup.fresh_dbos(db, polling_interval_s=0.02):
        with SetWorkflowID("ctx-par-1"):
            await DBOS.start_workflow_async(parallel_wf)
        for _ in range(100):
            await asyncio.sleep(0.02)
            steps = await DBOS.list_workflow_steps_async("ctx-par-1")
            if any(s["function_name"] == "answer:Q0100:1:check:0" for s in steps):
                break
        await asyncio.sleep(0.05)  # now blocked in recv
        names = [s["function_name"] for s in steps]
        assert names[:4] == ["par:0", "par:1", "par:2", "after"]
        # simulate a crash: stop the live execution, keep the workflow PENDING
        for task in list(asyncio.all_tasks()):
            if task is not asyncio.current_task() and "parallel_wf" in repr(task.get_coro()):
                task.cancel()
        await asyncio.sleep(0.05)
    assert sorted(PARALLEL_RUNS) == ["w0", "w1", "w2"]

    with dbos_setup.fresh_dbos(db, polling_interval_s=0.02):
        # recovery re-executes the body: the recorded steps replay, the wait resumes (the message
        # is buffered until the recovered execution reaches its recv)
        await DBOS.send_async(
            "ctx-par-1", answer_message(Answer(question_id="Q0100", answer="go")), topic=answer_topic("Q0100")
        )
        handle = await DBOS.retrieve_workflow_async("ctx-par-1")
        assert await asyncio.wait_for(handle.get_result(), 10) == [0, 10, 20, "tail", "go"]
    assert sorted(PARALLEL_RUNS) == ["w0", "w1", "w2"]  # nothing ran twice


# --- the decision to honour a pause / cancel instead of waiting is recorded (replay-safe) -------------

DECISION: dict[str, Any] = {}


@DBOS.workflow(name="test.ctx.wait_decision")
async def decision_wf() -> list[str]:
    """``on_waiting`` reads non-durable state; after a pause the workflow records more steps and then
    blocks (the server dies there). A recovered execution must take the same path."""
    out: list[str] = []
    ctx = _ctx(on_waiting=lambda q, n: DECISION["control"], read_answer=lambda q: {"status": "open"})
    try:
        await ctx.wait_for_answer("Q0200")
        out.append("answered")
    except JobPaused:
        out.append("paused")
        await ctx.step("explore:paused", lambda: "state written")

        async def report() -> str:
            if DECISION.get("hold"):
                await asyncio.Event().wait()  # never set: the process "dies" here
            return "report"

        out.append(await ctx.step("explore:report:paused", report))
    except JobCancelled:
        out.append("cancelled")
    return out


async def test_wait_decision_is_recorded_and_replayed_after_a_restart(tmp_path: Any) -> None:
    from orange_server.jobs import dbos_setup

    db = tmp_path / "decision.sqlite"
    DECISION.update(control="pause", hold=True)
    with dbos_setup.fresh_dbos(db, polling_interval_s=0.02):
        with SetWorkflowID("ctx-decision-1"):
            await DBOS.start_workflow_async(decision_wf)
        for _ in range(200):
            await asyncio.sleep(0.02)
            steps = await DBOS.list_workflow_steps_async("ctx-decision-1")
            if any(s["function_name"] == "explore:paused" for s in steps):
                break
        await asyncio.sleep(0.05)  # now blocked in the report step
        names = [s["function_name"] for s in steps]
        assert names == ["answer:Q0200:1:check:0", "explore:paused"]
        assert steps[0]["output"] == {"status": "open", "control": "pause"}
        for task in list(asyncio.all_tasks()):
            if task is not asyncio.current_task() and "decision_wf" in repr(task.get_coro()):
                task.cancel()
        await asyncio.sleep(0.05)

    # The pause request is gone now (e.g. the job state changed): the recovered execution must still
    # follow the recorded decision instead of waiting (which would hit the recorded 'explore:paused'
    # step where DBOS expects 'DBOS.recv' -> DBOSUnexpectedStepError).
    DECISION.update(control=None, hold=False)
    with dbos_setup.fresh_dbos(db, polling_interval_s=0.02):
        handle = await DBOS.retrieve_workflow_async("ctx-decision-1")
        assert await asyncio.wait_for(handle.get_result(), 10) == ["paused", "report"]
        steps = await DBOS.list_workflow_steps_async("ctx-decision-1")
        assert [s["function_name"] for s in steps] == [
            "answer:Q0200:1:check:0",
            "explore:paused",
            "explore:report:paused",
        ]


async def test_on_waiting_may_return_the_control_to_honour(dbos_fresh: Any) -> None:
    DECISION.update(control="cancel", hold=False)
    with SetWorkflowID("ctx-decision-2"):
        assert await decision_wf() == ["cancelled"]
    steps = await DBOS.list_workflow_steps_async("ctx-decision-2")
    assert steps[0]["output"] == {"status": "open", "control": "cancel"}
    # a control value that is not pause / cancel means: wait
    DECISION.update(control="run")
    with SetWorkflowID("ctx-decision-3"):
        handle = await DBOS.start_workflow_async(decision_wf)
    await asyncio.sleep(0.2)
    await DBOS.send_async(
        "ctx-decision-3",
        answer_message(Answer(question_id="Q0200", answer="ok")),
        topic=answer_topic("Q0200"),
    )
    assert await asyncio.wait_for(handle.get_result(), 5) == ["answered"]
