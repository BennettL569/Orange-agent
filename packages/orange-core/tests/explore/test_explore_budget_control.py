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


async def test_a_cancel_stops_before_the_next_paid_stage(workspace: Workspace) -> None:
    runtime = FakeRuntime(default=demo_handler)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    runtime.set_handler("explorer.gap", PauseDuringRound(s, job.id, Control.CANCEL))
    res = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id, max_rounds=1))
    assert res.outcome == "cancelled"
    roles = {c.role for c in runtime.calls}
    assert any(r.startswith("explorer.") for r in roles)
    assert not roles & {"novelty_critic", "judge"}, roles  # neither screened nor scored


async def test_cards_the_whole_panel_judged_survive_a_budget_stop(workspace: Workspace) -> None:
    from orange_core.errors import BudgetExceeded

    judged: list[str | None] = []

    def judge(call: AgentCall[Any]) -> Any:
        judged.append(call.attribution.card)
        if call.attribution.card != "r1:0":
            raise BudgetExceeded("budget exhausted", details={"scope": "job"})
        return demo_handler(call)

    runtime = FakeRuntime(default=demo_handler)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    runtime.set_handler("judge", judge)
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")
    res = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert res.outcome == "paused" and res.reason == "budget"
    assert len(set(judged)) > 1
    assert len(s.points.all()) == 1  # the only card with a complete panel

    runtime.set_handler("judge", demo_handler)
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    again = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert again.outcome == "done"
    titles = [p.title for p in s.points.all()]
    assert len(titles) > 1 and len(titles) == len(set(titles))  # not created twice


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


# --------------------------------------------------------------------------------------------
# Resuming an interrupted exploration round (no repeated explorers / screening / scoring)
# --------------------------------------------------------------------------------------------


def _round_generation_calls(calls: list[AgentCall[Any]]) -> list[tuple[str, str]]:
    """Paid layer-1 calls of an explore round: ``explorer.*``, round ``novelty_critic.screen``
    (``stage == "screen"`` / no point id) and round ``judge.score_*`` (no point id)."""
    out: list[tuple[str, str]] = []
    for c in calls:
        prompt = c.prompt_ref.split("@", 1)[0]
        pid = c.attribution.point_id if c.attribution else None
        stage = c.attribution.stage if c.attribution else None
        if c.role.startswith("explorer.") and prompt != "explorer.complete_card":
            out.append((c.role, prompt))
        elif prompt == "novelty_critic.screen" and (stage == "screen" or pid is None):
            out.append((c.role, prompt))
        elif prompt.startswith("judge.score_v") and pid is None:
            out.append((c.role, prompt))
    return out


def _explore_cfg(workspace: Workspace, *, idle_rounds_stop: int | None = None) -> None:
    from orange_core.config import VenueTarget

    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    if idle_rounds_stop is not None:
        cfg.explore.idle_rounds_stop = idle_rounds_stop
    workspace.save_config(cfg)


async def test_budget_pause_during_verification_resumes_without_rerunning_round(
    workspace: Workspace,
) -> None:
    """Budget runs out on the 3rd queued point of round 1 → raise → resume: attempt 1 runs no
    ``explorer.*``, round ``novelty_critic.screen`` or round ``judge.score_*`` calls, verifies the
    remaining queued point, finishes round 1 (``rounds == 1``) and reports all points."""
    _explore_cfg(workspace)
    holder: dict[str, Any] = {"seen_verify_pids": [], "exhausted": False}

    def handler(call: AgentCall[Any]) -> Any:
        prompt = call.prompt_ref.split("@", 1)[0]
        pid = call.attribution.point_id if call.attribution else None
        if prompt == "judge.reasoning_review" and pid:
            seen: list[str] = holder["seen_verify_pids"]
            if pid not in seen:
                seen.append(pid)
            # let points 1 and 2 finish; exhaust the job budget as soon as point 3 starts reasoning
            if len(seen) == 3 and not holder["exhausted"]:
                holder["exhausted"] = True
                holder["s"].budget.set_limit("job", holder["job"], 0.0, actor=Actor.user())
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1, "budget": 50.0}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, budget=50.0, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    assert s.jobs.get(job.id).rounds_completed == 0
    queued_before = [p.id for p in s.points.verification_queue()]
    assert len(queued_before) == 1, f"expected 1 remaining queued point, got {queued_before}"
    remaining_pid = queued_before[0]
    points_after_first = [p.id for p in s.points.all()]
    assert len(points_after_first) >= 3
    spent_after_first = s.budget.status("job", job.id).spent
    calls_before_resume = len(runtime.calls)
    assert _round_generation_calls(runtime.calls), "attempt 0 must have run round-1 generation"

    # raise budget and resume
    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)

    assert resumed.outcome == "done", resumed
    assert resumed.reason == "max_rounds"
    assert resumed.rounds == 1
    assert resumed.summary["attempt"] == 1
    second_calls = runtime.calls[calls_before_resume:]
    assert _round_generation_calls(second_calls) == [], (
        f"attempt 1 must not repeat round-1 generation calls: {_round_generation_calls(second_calls)}"
    )
    # the remaining queued point was verified in attempt 1, and no duplicate candidates were created
    assert remaining_pid in resumed.summary["outcomes"]
    assert s.points.get(remaining_pid).status not in (PointStatus.QUEUED, PointStatus.VERIFYING)
    assert [p.id for p in s.points.all()] == points_after_first
    final = s.jobs.get(job.id)
    assert final.state is JobState.COMPLETED and final.rounds_completed == 1
    assert final.progress["idle_rounds"] == 0
    assert s.budget.status("job", job.id).spent > spent_after_first
    report = s.jobs.report_markdown(job.id)
    assert "- 1 round" in report
    assert "explorer.gap" in report  # cost breakdown covers attempt 0 as well as attempt 1
    for pid in points_after_first:
        assert pid in report
    report_events = [e for e in workspace.events.iter_events() if e.type == "report.generated"]
    assert report_events[-1].data["points"] == final.progress["points_added"] > 0


async def test_user_pause_during_verification_resumes_without_rerunning_round(
    workspace: Workspace,
) -> None:
    """User requests pause during verification of point 1 → points 2 & 3 stay queued → resume
    verifies them without repeating explorers / screening / scoring."""
    _explore_cfg(workspace)
    holder: dict[str, Any] = {"paused": False}

    def handler(call: AgentCall[Any]) -> Any:
        prompt = call.prompt_ref.split("@", 1)[0]
        if prompt == "judge.reasoning_review" and not holder["paused"]:
            holder["paused"] = True
            holder["s"].jobs.request_control(holder["job"], Control.PAUSE, actor=Actor.user("web"))
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "user"
    queued_before = [p.id for p in s.points.verification_queue()]
    assert len(queued_before) == 2
    points_after_first = [p.id for p in s.points.all()]
    calls_before_resume = len(runtime.calls)

    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)

    assert resumed.outcome == "done" and resumed.rounds == 1
    second_calls = runtime.calls[calls_before_resume:]
    assert _round_generation_calls(second_calls) == []
    assert set(queued_before) <= set(resumed.summary["outcomes"])
    assert not s.points.verification_queue()
    assert [p.id for p in s.points.all()] == points_after_first
    final = s.jobs.get(job.id)
    assert final.rounds_completed == 1 and final.progress["idle_rounds"] == 0
    report = s.jobs.report_markdown(job.id)
    for pid in points_after_first:
        assert pid in report


async def test_pause_before_candidates_exist_runs_the_round_on_resume(workspace: Workspace) -> None:
    """Budget runs out during explorers (before any candidate exists) → raise → resume runs round 1
    normally from the start."""
    _explore_cfg(workspace)
    holder: dict[str, Any] = {"exhausted": False}

    def handler(call: AgentCall[Any]) -> Any:
        if call.role.startswith("explorer.") and not holder["exhausted"]:
            holder["exhausted"] = True
            holder["s"].budget.set_limit("job", holder["job"], 0.0, actor=Actor.user())
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1, "budget": 50.0}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, budget=50.0, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    assert s.points.all() == []
    calls_before_resume = len(runtime.calls)

    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)

    assert resumed.outcome == "done" and resumed.rounds == 1
    second_calls = runtime.calls[calls_before_resume:]
    assert any(role.startswith("explorer.") for role, _ in _round_generation_calls(second_calls))
    assert len(s.points.all()) >= 3
    assert s.jobs.get(job.id).rounds_completed == 1


async def test_interrupted_mid_candidate_creation_does_not_duplicate_and_keeps_report(
    workspace: Workspace,
) -> None:
    """If round 1 stopped after creating some candidates (before ``selecting``), attempt 1 re-runs
    the round, deduplicates against the already-created points (never creating them twice), includes
    all points in the report, and counts round 1 as productive for ``idle_rounds``."""
    _explore_cfg(workspace, idle_rounds_stop=1)
    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    class StopAfterTwoCreates(AutoAnswerJobContext):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.created = 0

        async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
            if name.startswith("r1:create:"):
                if self.created >= 2:
                    raise JobPaused("simulated crash mid-create")
                res = await super().step(name, fn, *args, **kwargs)
                self.created += 1
                return res
            return await super().step(name, fn, *args, **kwargs)

    from orange_core.jobs import JobPaused

    first = await explore_pipeline(StopAfterTwoCreates(s, job.id), s, params)
    assert first.outcome == "paused"
    created_in_a0 = [p.id for p in s.points.all()]
    titles_in_a0 = {p.title for p in s.points.all()}
    assert len(created_in_a0) == 2

    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)

    assert resumed.outcome == "done" and resumed.rounds == 1
    all_points = s.points.all()
    all_titles = [p.title for p in all_points]
    assert len(all_titles) == len(set(all_titles)), "already-created cards must not be created twice"
    assert titles_in_a0 <= set(all_titles)
    assert s.jobs.get(job.id).progress["idle_rounds"] == 0
    report = s.jobs.report_markdown(job.id)
    for pid in created_in_a0:
        assert pid in report


async def test_resumed_round_1_then_runs_round_2_and_counts_as_productive(
    workspace: Workspace,
) -> None:
    """``max_rounds=2`` and ``idle_rounds_stop=1``: budget pause during round 1 verification →
    resume completes round 1 (without re-running round 1 generation), keeps ``idle_rounds == 0``
    because attempt 0 created live candidates in round 1, and then runs round 2 normally."""
    _explore_cfg(workspace, idle_rounds_stop=1)
    holder: dict[str, Any] = {"seen": [], "exhausted": False}

    def handler(call: AgentCall[Any]) -> Any:
        prompt = call.prompt_ref.split("@", 1)[0]
        pid = call.attribution.point_id if call.attribution else None
        if prompt == "judge.reasoning_review" and pid:
            if pid not in holder["seen"]:
                holder["seen"].append(pid)
            if len(holder["seen"]) == 2 and not holder["exhausted"]:
                holder["exhausted"] = True
                holder["s"].budget.set_limit("job", holder["job"], 0.0, actor=Actor.user())
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 2, "budget": 50.0}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=2, budget=50.0, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    calls_before_resume = len(runtime.calls)

    s.budget.raise_limit("job", job.id, 100.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    ctx2 = AutoAnswerJobContext(s, job.id)
    resumed = await explore_pipeline(ctx2, s, params)

    assert resumed.outcome == "done" and resumed.reason == "max_rounds"
    assert resumed.rounds == 2
    assert s.jobs.get(job.id).rounds_completed == 2
    # round 1 skipped generation; round 2 ran generation normally
    assert not any(step.startswith("r1:explore:") for step in ctx2.steps)
    assert any(step.startswith("r2:explore:") for step in ctx2.steps)
    second_calls = runtime.calls[calls_before_resume:]
    r2_explorers = [c for c in second_calls if c.role.startswith("explorer.") and c.prompt_ref.startswith("explorer.")]
    assert len(r2_explorers) == 3  # exactly one round of explorers (round 2)


async def test_old_log_verifying_and_stranded_point_resume_without_new_marker(
    workspace: Workspace,
) -> None:
    """An old event log (no new payload fields) whose round 1 reached ``verifying`` with
    ``rounds_completed == 0`` and left one point ``queued`` and one point ``verifying`` (orphaned):
    resuming skips round-1 generation, verifies the queued point then the stranded ``verifying``
    point, and finishes round 1."""
    from orange_core.points import Action

    _explore_cfg(workspace)
    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    s.jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("explore"), idem=f"{job.id}:a0:start")

    panel = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
    good = {
        d: {
            "value": 4,
            "evidence": ["doi:10.1/x"],
            "judges": [{"model": m, "family": f, "value": 4} for m, f in panel],
        }
        for d in "NSFVC"
    }
    p_queued = s.points.create_candidate(
        title="Queued candidate from old log",
        problem="RAG robustness",
        hypothesis="Reranking improves exact match.",
        method="Train a small cross-encoder reranker.",
        scores=good,
        idem=f"{job.id}:a0:r1:create:0",
    )
    p_stranded = s.points.create_candidate(
        title="Stranded verifying candidate from old log",
        problem="RAG latency",
        hypothesis="Caching retrieval embeddings cuts latency.",
        method="Cache top-k dense index shards.",
        scores=good,
        idem=f"{job.id}:a0:r1:create:1",
    )
    s.points.transition(p_queued.id, Action.ENQUEUE, reason="selected", idem=f"{job.id}:a0:r1:select:enqueue:{p_queued.id}")
    s.points.transition(p_stranded.id, Action.ENQUEUE, reason="selected", idem=f"{job.id}:a0:r1:select:enqueue:{p_stranded.id}")
    s.points.transition(p_stranded.id, Action.START_VERIFY, idem=f"{job.id}:a0:r1:v:{p_stranded.id}:begin")
    # Old-style job.progress sequence: verifying in round 1, then paused (rounds_completed still 0)
    s.jobs.progress(
        job.id,
        {"round": 1, "max_rounds": 1, "phase": "verifying", "rounds_completed": 0, "points_added": 2, "points_dropped": 0, "idle_rounds": 0},
        state=JobState.RUNNING,
        idem=f"{job.id}:a0:r1:progress:verifying",
    )
    s.jobs.progress(
        job.id,
        {"round": 1, "max_rounds": 1, "phase": "paused", "rounds_completed": 0, "points_added": 2, "points_dropped": 0, "idle_rounds": 0},
        state=JobState.PAUSED,
        idem=f"{job.id}:a0:explore:paused:progress:paused",
    )
    s.jobs.set_state(job.id, JobState.ORPHANED, reason="jobs.orphaned", actor=Actor.system("server"))
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())

    ctx = AutoAnswerJobContext(s, job.id)
    resumed = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1, depth="quick"))

    assert resumed.outcome == "done" and resumed.rounds == 1
    assert _round_generation_calls(runtime.calls) == []
    # queued first, then stranded verifying
    assert list(resumed.summary["outcomes"]) == [p_queued.id, p_stranded.id]
    assert s.points.get(p_queued.id).status not in (PointStatus.QUEUED, PointStatus.VERIFYING)
    assert s.points.get(p_stranded.id).status not in (PointStatus.QUEUED, PointStatus.VERIFYING)
    assert s.jobs.get(job.id).rounds_completed == 1
    assert s.jobs.get(job.id).progress["idle_rounds"] == 0
    report = s.jobs.report_markdown(job.id)
    assert p_queued.id in report and p_stranded.id in report


async def test_interrupted_during_selecting_skips_generation_and_runs_selection(
    workspace: Workspace,
) -> None:
    """Interrupted after all candidates were created and ``selecting`` started, before selection ran:
    resuming skips explorers / screening / scoring / creation and runs selection + verification."""
    from orange_core.jobs import JobPaused

    _explore_cfg(workspace)
    runtime = FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    class StopBeforeSelectStep(AutoAnswerJobContext):
        async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
            if name == "r1:select":
                raise JobPaused("simulated crash after selecting progress")
            return await super().step(name, fn, *args, **kwargs)

    first = await explore_pipeline(StopBeforeSelectStep(s, job.id), s, params)
    assert first.outcome == "paused"
    created_pids = [p.id for p in s.points.all()]
    assert len(created_pids) >= 3
    assert all(p.status in (PointStatus.CANDIDATE, PointStatus.ARCHIVED) for p in s.points.all())
    calls_before_resume = len(runtime.calls)

    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    ctx2 = AutoAnswerJobContext(s, job.id)
    resumed = await explore_pipeline(ctx2, s, params)

    assert resumed.outcome == "done" and resumed.rounds == 1
    assert _round_generation_calls(runtime.calls[calls_before_resume:]) == []
    assert "r1:select" in ctx2.steps and "r1:enqueue" in ctx2.steps and "r1:queue" in ctx2.steps
    assert resumed.summary["outcomes"]
    assert [p.id for p in s.points.all()] == created_pids
    assert s.jobs.get(job.id).progress["idle_rounds"] == 0


async def test_resumed_round_does_not_repeat_literature_watch(workspace: Workspace) -> None:
    """Literature watch ran before round 1; pausing during round 1 verification and resuming does
    not re-run the watch."""
    from datetime import UTC, datetime, timedelta

    from orange_core.points import Action
    from orange_core.shared_types import EvidenceType

    _explore_cfg(workspace)
    holder: dict[str, Any] = {"paused": False}

    def handler(call: AgentCall[Any]) -> Any:
        if call.prompt_ref.split("@", 1)[0] == "judge.reasoning_review" and not holder["paused"]:
            holder["paused"] = True
            holder["s"].jobs.request_control(holder["job"], Control.PAUSE, actor=Actor.user())
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    panel = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
    good = {
        d: {"value": 4, "evidence": ["doi:10.1/x"], "judges": [{"model": m, "family": f, "value": 4} for m, f in panel]}
        for d in "NSFVC"
    }
    p = s.points.create_candidate(
        title="Existing verified point", problem="p", hypothesis="h", method="m", scores=good
    )
    s.points.transition(p.id, Action.ENQUEUE)
    s.points.transition(p.id, Action.START_VERIFY)
    s.points.finish_verification(
        p.id, PointStatus.VERIFIED, evidence_type=EvidenceType.REASONING, upgrade_experiment="Run 500 Qs."
    )
    future = datetime.now(UTC) + timedelta(days=60)
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    ctx1 = AutoAnswerJobContext(s, job.id, clock=lambda: future)
    first = await explore_pipeline(ctx1, s, params)
    assert first.outcome == "paused" and "watch:pick" in ctx1.steps

    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    ctx2 = AutoAnswerJobContext(s, job.id, clock=lambda: future)
    resumed = await explore_pipeline(ctx2, s, params)
    assert resumed.outcome == "done" and "watch:pick" not in ctx2.steps


async def test_multiple_pauses_in_same_round_keep_verifying_without_rerunning_generation(
    workspace: Workspace,
) -> None:
    """Pausing twice inside round 1's verification (including an immediate pause before attempt 1
    writes any round-1 progress) still resumes verification on attempt 2 without re-running layer 1."""
    _explore_cfg(workspace)
    holder: dict[str, Any] = {"seen": [], "pauses": 0}

    def handler(call: AgentCall[Any]) -> Any:
        prompt = call.prompt_ref.split("@", 1)[0]
        pid = call.attribution.point_id if call.attribution else None
        if prompt == "judge.reasoning_review" and pid and pid not in holder["seen"]:
            holder["seen"].append(pid)
            if len(holder["seen"]) in (1, 2):
                holder["pauses"] += 1
                holder["s"].jobs.request_control(holder["job"], Control.PAUSE, actor=Actor.user())
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and len(s.points.verification_queue()) == 2
    calls_after_a0 = len(runtime.calls)

    # attempt 1 verifies the 2nd point and pauses before the 3rd
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    second = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert second.outcome == "paused" and len(s.points.verification_queue()) == 1
    assert _round_generation_calls(runtime.calls[calls_after_a0:]) == []

    # attempt 2 hits an immediate pause before doing any work in round 1
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    immediate = AutoAnswerJobContext(s, job.id)
    immediate.control = Control.PAUSE
    third = await explore_pipeline(immediate, s, params)
    assert third.outcome == "paused" and len(s.points.verification_queue()) == 1

    # attempt 3 still sees attempt 0's verifying phase and finishes the 3rd point
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    fourth = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert fourth.outcome == "done" and fourth.rounds == 1
    assert _round_generation_calls(runtime.calls[calls_after_a0:]) == []
    assert not s.points.verification_queue()
    assert s.jobs.get(job.id).progress["idle_rounds"] == 0


async def test_resumed_round_with_zero_live_candidates_still_counts_as_idle(
    workspace: Workspace,
) -> None:
    """When attempt 0 produced zero live candidates in round 1 (all cards failed pre-gates) and
    paused while verifying a user-added queued point, completing round 1 increments ``idle_rounds``."""
    _explore_cfg(workspace)
    holder: dict[str, Any] = {"paused": False}

    def handler(call: AgentCall[Any]) -> Any:
        out = demo_handler(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        pid = call.attribution.point_id if call.attribution else None
        if prompt == "novelty_critic.screen" and pid is None:
            # force n_score=0 via judge cap (pre-gate N < 1 archives as negative memory)
            return {**out, "n_score": 0, "refuted_by": None}
        if prompt == "judge.reasoning_review" and pid and not holder["paused"]:
            holder["paused"] = True
            holder["s"].budget.set_limit("job", holder["job"], 0.0, actor=Actor.user())
        return out

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    holder["s"] = s
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    user_pt = s.points.add_user_point(
        "User-added RAG idea",
        hypothesis="Reranking improves NQ exact match by 2 points.",
        method="Cross-encoder reranking over top-20 retrieved passages.",
    )
    job = s.jobs.create("explore", {"max_rounds": 1, "budget": 50.0}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1, budget=50.0, depth="quick")

    first = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    calls_before_resume = len(runtime.calls)

    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)

    assert resumed.outcome == "done" and resumed.rounds == 1
    assert _round_generation_calls(runtime.calls[calls_before_resume:]) == []
    assert user_pt.id in resumed.summary["outcomes"]
    assert s.jobs.get(job.id).progress["idle_rounds"] == 1


async def test_mid_create_resume_counts_prior_live_candidates_even_when_attempt_1_adds_none(
    workspace: Workspace,
) -> None:
    """Attempt 0 created 2 live candidates and stopped before ``selecting``; in attempt 1 explorers
    return no new cards (or all duplicates). Round 1 still counts as productive (``idle_rounds == 0``)
    because attempt 0 added live candidates in it."""
    from orange_core.jobs import JobPaused

    _explore_cfg(workspace, idle_rounds_stop=1)
    holder: dict[str, Any] = {"empty_explorers": False}

    def handler(call: AgentCall[Any]) -> Any:
        if holder["empty_explorers"] and call.role.startswith("explorer."):
            return {"cards": []}
        return demo_handler(call)

    runtime = FakeRuntime(default=handler, usd_per_1k_tokens=0.002)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=1, depth="quick")

    class StopAfterTwoCreates(AutoAnswerJobContext):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.created = 0

        async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
            if name.startswith("r1:create:"):
                if self.created >= 2:
                    raise JobPaused("simulated crash mid-create")
                res = await super().step(name, fn, *args, **kwargs)
                self.created += 1
                return res
            return await super().step(name, fn, *args, **kwargs)

    first = await explore_pipeline(StopAfterTwoCreates(s, job.id), s, params)
    assert first.outcome == "paused"
    assert len([p for p in s.points.all() if p.status is PointStatus.CANDIDATE]) == 2

    holder["empty_explorers"] = True
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    resumed = await explore_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert resumed.outcome == "done" and resumed.rounds == 1
    assert s.jobs.get(job.id).progress["idle_rounds"] == 0
