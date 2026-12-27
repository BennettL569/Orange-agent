"""Budget exhaustion → paused (and resume after raising the budget); pause / cancel through
``JobService.request_control``."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import explore_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import Control, JobState
from orange_core.points import PointStatus
from orange_core.runtime_api import AgentCall
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

DIRECTION = (
    "Problem: improve robustness of a transformer model for retrieval augmented generation; "
    "data: the public NQ benchmark; metric: exact match accuracy; compute: one GPU."
)


async def test_budget_exhaustion_pauses_and_resume_continues(workspace: Workspace) -> None:
    s = make_demo_services(workspace, runtime=FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.05))
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"budget": 0.3}, actor=Actor.user())

    params = ExploreParams(job_id=job.id, budget=0.3, max_rounds=2, depth="quick")
    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    paused = s.jobs.get(job.id)
    assert paused.state is JobState.PAUSED and paused.reason == "budget"
    assert paused.progress["phase"] == "paused" and paused.progress["verdict"] == "paused"
    status = s.budget.status("job", job.id)
    assert status.exhausted and status.limit == 0.3
    # nothing is left half-verified and a partial report exists
    assert not [p for p in s.points.all() if p.status is PointStatus.VERIFYING]
    assert paused.report_path and "Paused" in s.jobs.report_markdown(job.id)

    # "add budget and continue"
    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert resumed.outcome == "done", resumed
    assert resumed.summary["attempt"] == 1
    final = s.jobs.get(job.id)
    assert final.state is JobState.COMPLETED and final.resumes == 1
    assert s.budget.status("job", job.id).limit == pytest.approx(50.3)  # the raise survived the restart


async def test_project_budget_exhausted_before_round(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    s.budget.set_limit("project", None, 0.0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    res = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id))
    assert res.outcome == "paused" and res.reason == "budget"
    assert s.jobs.get(job.id).state is JobState.PAUSED


class PauseDuringRound:
    """DEMO outputs; requests a control (pause / cancel) for the job at the first explorer call."""

    def __init__(self, services: Any, job_id: str, control: Control) -> None:
        self.services = services
        self.job_id = job_id
        self.control = control
        self.fired = False

    def __call__(self, call: AgentCall[Any]) -> Any:
        if call.role.startswith("explorer.") and not self.fired:
            self.fired = True
            self.services.jobs.request_control(self.job_id, self.control, actor=Actor.user("web"))
        return demo_handler(call)


async def test_pause_request_is_honoured_and_job_resumes(workspace: Workspace) -> None:
    runtime = FakeRuntime(default=demo_handler)  # every other role answers like DEMO mode
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    runtime.set_handler("explorer.gap", PauseDuringRound(s, job.id, Control.PAUSE))

    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")
    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "user"
    assert s.jobs.get(job.id).state is JobState.PAUSED
    assert s.jobs.control_of(job.id) is Control.PAUSE

    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    assert s.jobs.control_of(job.id) is Control.RUN
    second = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert second.outcome == "done"
    assert s.jobs.get(job.id).state is JobState.COMPLETED


async def test_cancel_request_cancels_job_and_its_questions(workspace: Workspace) -> None:
    runtime = FakeRuntime(default=demo_handler)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    runtime.set_handler("explorer.gap", PauseDuringRound(s, job.id, Control.CANCEL))
    # a question this job is waiting for stays in the inbox until the job is cancelled
    q = s.questions.ask("Which metric?", "test", category="metric", job_id=job.id, asked_by="explorer")
    res = await explore_pipeline(
        AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id, max_rounds=2)
    )
    assert res.outcome == "cancelled"
    assert s.jobs.get(job.id).state is JobState.CANCELLED
    assert s.questions.get(q.id).status.value == "cancelled"


async def test_in_memory_checkpoint_pause(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = AutoAnswerJobContext(s, job.id)
    ctx.control = Control.PAUSE
    res = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id))
    assert res.outcome == "paused" and res.reason == "user" and res.rounds == 0


@pytest.mark.parametrize(("kind", "role"), [
    ("explore", "judge"), ("verify", "judge"), ("assess", "judge"),
    ("explore", "explorer.gap"), ("verify", "novelty_critic"), ("assess", "venue_assessor"),
])
async def test_unknown_price_fails_job_before_any_call(kind: str, role: str, workspace: Workspace) -> None:
    from orange_core.config import ProviderConfig
    from orange_core.explore.contracts import AssessParams, VerifyParams
    from orange_core.explore.demo import demo_app_config, demo_literature
    from orange_core.explore.pipelines import assess_pipeline, verify_pipeline
    from orange_core.explore.services import build_services

    app = demo_app_config()
    app.providers["relay"] = ProviderConfig(kind="openai-compatible", base_url="https://relay.invalid/v1")
    if role == "judge":
        app.models.panels["judge"][-1] = "relay:kimi-unknown"
    else:
        app.models.fallbacks[role] = ["relay:kimi-unknown"]
    runtime = FakeRuntime(default=demo_handler)
    services = build_services(workspace, runtime=runtime, app_config=app, literature=demo_literature())
    services.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = services.jobs.create(kind, {}, actor=Actor.user())
    ctx = AutoAnswerJobContext(services, job.id)
    if kind == "explore":
        result = await explore_pipeline(ctx, services, ExploreParams(job_id=job.id))
    elif kind == "verify":
        result = await verify_pipeline(ctx, services, VerifyParams(job_id=job.id, point_ids=["P0001"]))
    else:
        result = await assess_pipeline(ctx, services, AssessParams(job_id=job.id, point_ids=["P0001"]))
    assert result.outcome == "failed" and result.reason == "budget.price_unknown"
    assert "relay:kimi-unknown" in services.jobs.get(job.id).error
    assert not runtime.calls and not services.budget.charges()
