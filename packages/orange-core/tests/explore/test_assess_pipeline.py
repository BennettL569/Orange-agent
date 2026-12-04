"""On-demand and after-selection venue assessment (plan D11a option C, §5.2, §5.4 items 2–3): the ``assess``
job, its planning helpers, and the user's own venue during verification."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore import pipelines
from orange_core.explore.assess_job import (
    FINE_JUDGES,
    active_assess_covers,
    assess_plan,
    default_targets,
    fine_assessment_plan,
    resolve_profile_ref,
    resolve_targets,
)
from orange_core.explore.contracts import AssessParams, VerifyParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import assess_pipeline, verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobState
from orange_core.points import Action, PointStatus
from orange_core.runtime_api import AgentCall
from orange_core.shared_types import EvidenceType
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
GOOD = {
    d: {
        "value": 4,
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": 4} for m, f in PANEL],
    }
    for d in "NSFVC"
}
TITLE = "Self-consistency voting for multi-hop question answering"


def _services(workspace: Workspace, runtime: Any = None, targets: list[VenueTarget] | None = None) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = (
        targets if targets is not None else [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    )
    cfg.points.verify_mode = "manual"
    cfg.points.verify_depth = "quick"
    workspace.save_config(cfg)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text("Multi-hop question answering with LLMs", expected_revision=0, actor=Actor.user())
    return s


def _verified(s: Any, title: str = TITLE) -> str:
    p = s.points.create_candidate(
        title=title,
        problem="Multi-hop QA is brittle.",
        hypothesis="Voting helps.",
        method="Vote over 5 samples.",
        scores=GOOD,
    )
    s.points.transition(p.id, Action.ENQUEUE)
    s.points.transition(p.id, Action.START_VERIFY)
    s.points.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type=EvidenceType.REASONING,
        upgrade_experiment="Run it on 500 questions.",
    )
    return str(p.id)


# --- planning helpers --------------------------------------------------------------------------------


def test_assess_plan_skips_points_that_cannot_be_assessed(workspace: Workspace) -> None:
    s = _services(workspace)
    ok = _verified(s)
    fresh = s.points.add_user_point("An unverified idea about retrieval").id
    archived = _verified(s, "Archived idea")
    s.points.transition(archived, Action.ARCHIVE)
    plan = assess_plan(s.points.all(), [ok, fresh, archived, "P9999", ok])
    assert plan.point_ids == [ok]
    assert plan.skipped == {fresh: "not_verified", archived: "archived", "P9999": "not_found"}


def test_targets_resolve_through_the_registry(workspace: Workspace) -> None:
    s = _services(
        workspace,
        targets=[
            VenueTarget(id="tier/ccf-b-ai-ml-conf", priority="secondary"),
            VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary"),
            VenueTarget(id="not-a-profile"),
        ],
    )
    assert resolve_profile_ref(s.venues, "jcp") == "venue/jcp"
    assert resolve_profile_ref(s.venues, "nonsense") is None and resolve_profile_ref(s.venues, " ") is None
    assert resolve_targets(s.venues, ["jcp", "venue/jcp", "nope"]) == (["venue/jcp"], ["nope"])
    p = s.points.add_user_point("An idea", venue="jcp")
    assert default_targets(p, s.workspace.config, s.venues) == [
        "venue/jcp",
        "tier/ccf-a-ai-ml-conf",
        "tier/ccf-b-ai-ml-conf",
    ]


def test_fine_assessment_plan(workspace: Workspace) -> None:
    s = _services(workspace)
    pid = _verified(s)
    point = s.points.get(pid)
    cfg = s.workspace.config
    assert fine_assessment_plan(point, cfg, s.venues).reason == "no_primary_venue"
    s.points.transition(pid, Action.SELECT, direction_confirmed=True, primary_venue="jcp", actor=Actor.user())
    point = s.points.get(pid)
    plan = fine_assessment_plan(point, cfg, s.venues)
    assert (
        plan.planned
        and plan.target == "venue/jcp"
        and plan.as_json() == {"target": "venue/jcp", "planned": True, "reason": None}
    )
    off = cfg.model_copy(deep=True)
    off.venues.assess_on_select = False
    assert fine_assessment_plan(point, off, s.venues).reason == "disabled"
    job = {"id": "J1", "kind": "assess", "params": {"point_ids": [pid], "targets": ["venue/jcp"]}}
    assert active_assess_covers([job], pid, "venue/jcp") == "J1"
    assert active_assess_covers([job], pid, "venue/iclr") is None
    assert fine_assessment_plan(point, cfg, s.venues, [job]).reason == "already_running"
    unknown = point.model_copy(update={"primary_venue": "Some Journal Without Profile"})
    assert fine_assessment_plan(unknown, cfg, s.venues).reason == "venue_not_found"
    # a panel-sized verdict of the current profile version is a fine assessment already
    version = s.venues.get("venue/jcp").profile_version
    judges = [m for m, _ in PANEL]
    s.points.record_venue_verdicts(
        pid, [{"target_id": "venue/jcp", "level": "meets", "profile_version": version, "judges": judges}]
    )
    assert len(s.points.get(pid).venue_fit[-1].judges) >= FINE_JUDGES
    assert fine_assessment_plan(s.points.get(pid), cfg, s.venues).reason == "up_to_date"


# --- the job -----------------------------------------------------------------------------------------


async def test_assess_job_records_a_panel_verdict(workspace: Workspace) -> None:
    s = _services(workspace)
    pid = _verified(s)
    other = s.points.add_user_point("Not verified yet").id
    before = s.points.get(pid)
    job = s.jobs.create("assess", {"point_ids": [pid, other], "targets": ["jcp", "nope"]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id),
        s,
        AssessParams(job_id=job.id, point_ids=[pid, other], targets=["jcp", "nope"]),
    )
    assert result.outcome == "done", result
    assert result.outcomes[other] == {"*": "skipped:not_verified"}
    assert result.outcomes[pid]["nope"] == "skipped:venue_not_found"
    assert result.outcomes[pid]["venue/jcp"] in {"meets", "borderline", "below"}
    assert result.summary == {"assessed": 1, "points": 2, "trigger": "user"}
    after = s.points.get(pid)
    verdict = next(v for v in after.venue_fit if v.target_id == "venue/jcp")
    assert len(verdict.judges) >= FINE_JUDGES  # the judge panel joined the venue assessor
    assert verdict.profile_version == s.venues.get("venue/jcp").profile_version
    assert after.status is before.status and after.scores == before.scores  # verdicts only
    assert s.jobs.get(job.id).state is JobState.COMPLETED
    kinds = [f.kind for f in s.workspace.state.memory.latest(20)]
    assert "venue_assessed" in kinds
    stages = {c.stage for c in s.budget.charges(job_id=job.id)}
    assert stages == {"venue_assess"}


async def test_assess_job_uses_default_targets(workspace: Workspace) -> None:
    s = _services(workspace)
    pid = _verified(s)
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert list(result.outcomes[pid]) == ["tier/ccf-c-ai-ml-conf"]


async def test_assess_job_without_any_target(workspace: Workspace) -> None:
    s = _services(workspace, targets=[])
    pid = _verified(s)
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == {"*": "skipped:no_targets"} and result.summary["assessed"] == 0


# --- verification assesses the venue the user named --------------------------------------------------


def _verifying_runtime(calls: list[str]) -> FakeRuntime:
    def handler(call: AgentCall[Any]) -> Any:
        produced = demo_handler(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        if prompt == "judge.reasoning_verify":
            produced = {**produced, "passes": True}
        elif prompt == "novelty_critic.screen":
            produced = {**produced, "n_score": 3, "refuted_by": None}
        elif prompt.startswith("judge.score_v"):
            produced = {**produced, **{d: {**produced[d], "value": 3} for d in ("N", "S", "F", "V", "C")}}
        if prompt.startswith("venue_assessor."):
            calls.append(str(call.metadata.get("target_id")))
        return produced

    return FakeRuntime(default=handler, usd_per_1k_tokens=0.002)


async def test_verification_assesses_the_users_venue_first(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_verifying_runtime(calls))
    pid = s.points.add_user_point(
        "Self-consistency voting for multi-hop questions on HotpotQA data",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
        venue="jcp",
    ).id
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == "verified", result
    assert calls[0] == "venue/jcp"
    assert "venue/jcp" in {v.target_id for v in s.points.get(pid).venue_fit}


async def test_runs_recorded_without_the_setting_keep_their_steps(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = pipelines.common_settings

    def old_settings(s: Any, depth: Any) -> dict[str, Any]:
        st = original(s, depth)
        st.pop("assess_user_venue")
        return st

    monkeypatch.setattr(pipelines, "common_settings", old_settings)
    calls: list[str] = []
    s = _services(workspace, runtime=_verifying_runtime(calls))
    pid = s.points.add_user_point(
        "Self-consistency voting for multi-hop questions on HotpotQA data",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
        venue="jcp",
    ).id
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == "verified"
    assert "venue/jcp" not in calls
