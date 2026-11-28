"""A job's final ``job.progress`` (and report) is committed before its state changes, so a client that
sees the new state (``wait_state`` on the API, SSE) sees the matching progress too. Regression: the
pipelines used to change the state first, and a server test failed on a slow CI runner because it
read the job between the two events."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.explore.contracts import AnalyzeParams, ExploreParams, ScanParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import analyze_direction_pipeline, explore_pipeline, scan_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import Control, JobState
from orange_core.runtime_api import AgentCall
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

DETAILED = (
    "Problem: improve robustness of a transformer model for retrieval augmented generation; "
    "data: the public NQ benchmark; metric: exact match accuracy; compute: one GPU."
)


def _job_events(workspace: Workspace, job_id: str) -> list[Any]:
    return [
        e
        for e in workspace.events.iter_events()
        if e.subject == job_id and e.type in ("job.progress", "job.state_changed")
    ]


def _assert_progress_precedes(
    workspace: Workspace, job_id: str, state: JobState, phase: str, *, final: bool = True
) -> None:
    """The last change to ``state`` comes right after a ``job.progress`` of ``phase``; for a ``final``
    state no ``job.progress`` follows it."""
    events = _job_events(workspace, job_id)
    changes = [i for i, e in enumerate(events) if e.type == "job.state_changed" and e.data.get("to") == state]
    assert changes, f"no change to {state.value}: {[(e.type, e.data) for e in events]}"
    i = changes[-1]
    before = [e for e in events[:i] if e.type == "job.progress"]
    assert before and before[-1].data["progress"]["phase"] == phase
    if final:
        assert not [e for e in events[i + 1 :] if e.type == "job.progress"]


async def test_completed_analyze_and_scan(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text("Retrieval-augmented generation", expected_revision=0, actor=Actor.user())
    job = s.jobs.create("analyze", {}, actor=Actor.user())
    res = await analyze_direction_pipeline(AutoAnswerJobContext(s, job.id), s, AnalyzeParams(job_id=job.id))
    assert res.outcome == "done"
    _assert_progress_precedes(workspace, job.id, JobState.COMPLETED, "done")

    scan = s.jobs.create("scan", {}, actor=Actor.user())
    res2 = await scan_pipeline(AutoAnswerJobContext(s, scan.id), s, ScanParams(job_id=scan.id))
    assert res2.outcome == "done"
    _assert_progress_precedes(workspace, scan.id, JobState.COMPLETED, "done")


async def test_completed_exploration(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text(DETAILED, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    res = await explore_pipeline(
        AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id, max_rounds=1, depth="quick")
    )
    assert res.outcome == "done", res
    _assert_progress_precedes(workspace, job.id, JobState.COMPLETED, "done")
    # the report is written before the state too
    events = [e for e in workspace.events.iter_events() if e.subject == job.id]
    done = max(i for i, e in enumerate(events) if e.type == "job.state_changed")
    assert any(e.type == "report.generated" for e in events[:done])


async def test_blocked_scan(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    job = s.jobs.create("scan", {}, actor=Actor.user())
    res = await scan_pipeline(AutoAnswerJobContext(s, job.id), s, ScanParams(job_id=job.id))
    assert res.outcome == "blocked"
    _assert_progress_precedes(workspace, job.id, JobState.FAILED, "blocked")


class _ControlAtFirstExplorer:
    def __init__(self, services: Any, job_id: str, control: Control) -> None:
        self.services, self.job_id, self.control, self.fired = services, job_id, control, False

    def __call__(self, call: AgentCall[Any]) -> Any:
        if call.role.startswith("explorer.") and not self.fired:
            self.fired = True
            self.services.jobs.request_control(self.job_id, self.control, actor=Actor.user("web"))
        return demo_handler(call)


@pytest.mark.parametrize(
    ("control", "state", "phase"),
    [(Control.PAUSE, JobState.PAUSED, "paused"), (Control.CANCEL, JobState.CANCELLED, "done")],
)
async def test_paused_and_cancelled_exploration(
    workspace: Workspace, control: Control, state: JobState, phase: str
) -> None:
    holder: dict[str, Any] = {}
    s = make_demo_services(workspace, runtime=FakeRuntime(default=lambda call: holder["handler"](call)))
    s.direction.set_text(DETAILED, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    holder["handler"] = _ControlAtFirstExplorer(s, job.id, control)
    res = await explore_pipeline(
        AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id, max_rounds=1, depth="quick")
    )
    assert res.outcome == state.value, res
    _assert_progress_precedes(workspace, job.id, state, phase)


async def test_waiting_for_an_answer(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text("Retrieval-augmented generation", expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    res = await explore_pipeline(
        AutoAnswerJobContext(s, job.id, answer=lambda q: "1"),
        s,
        ExploreParams(job_id=job.id, max_rounds=1, depth="quick"),
    )
    assert res.outcome == "done", res
    _assert_progress_precedes(workspace, job.id, JobState.WAITING_INPUT, "waiting", final=False)
