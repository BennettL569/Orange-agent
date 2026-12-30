"""On-demand and after-selection venue assessment (plan D11a option C, §5.2, §5.4 items 2–3): the ``assess``
job, its planning helpers, and the user's own venue during verification."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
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
from orange_core.kb.testing import HashEmbedder
from orange_core.literature.http import record_literature_call
from orange_core.points import Action, PointStatus
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.runtime_api import AgentCall
from orange_core.shared_types import EvidenceType, RigorItem
from orange_core.testing import FakeRuntime
from orange_core.venues.similarity import clear_vector_cache
from orange_core.workspace import Workspace

from .review_answers import review_answer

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


def test_fine_assessment_is_for_specific_venues_and_assessable_points(workspace: Workspace) -> None:
    s = _services(workspace)
    cfg = s.workspace.config
    # a tier primary target: tiers are the coarse screen (D11a option C), no automatic panel run
    tiered = _verified(s)
    s.points.transition(
        tiered,
        Action.SELECT,
        direction_confirmed=True,
        primary_venue="tier/ccf-b-ai-ml-conf",
        actor=Actor.user(),
    )
    plan = fine_assessment_plan(s.points.get(tiered), cfg, s.venues)
    assert plan.as_json() == {"target": "tier/ccf-b-ai-ml-conf", "planned": False, "reason": "tier_target"}
    # scores of an older rubric: the job would skip the point, so nothing is planned
    legacy = _verified(s, "Retrieval reranking with small cross-encoders")
    s.points.transition(
        legacy, Action.SELECT, direction_confirmed=True, primary_venue="jcp", actor=Actor.user()
    )
    s.points.record_scores(legacy, GOOD, "v0-old")
    plan = fine_assessment_plan(s.points.get(legacy), cfg, s.venues)
    assert plan.as_json() == {"target": "venue/jcp", "planned": False, "reason": "legacy_scores"}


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
        if prompt == "judge.reasoning_review":
            produced = review_answer(produced, True)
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


def _fake_assessor(levels: dict[str, str], seen: list[str]) -> Any:
    """Stand-in for ``pipelines._assess_venue``: a verdict of the given level per target (``error`` → a
    failed assessment)."""

    async def fake(s: Any, payload: dict[str, Any]) -> dict[str, Any]:
        target = payload["target"]
        seen.append(target)
        level = levels[target]
        if level == "error":
            return {"error": "venue.assessment_failed"}
        version = s.venues.get(target).profile_version
        return {"verdict": {"target_id": target, "level": level, "profile_version": version}}

    return fake


async def _verify_user_point(s: Any, venue: str | None = "jcp") -> tuple[str, Any]:
    pid = s.points.add_user_point(
        "Self-consistency voting for multi-hop questions on HotpotQA data",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
        venue=venue,
    ).id
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )
    return pid, result


async def test_the_users_venue_does_not_decide_the_save_rule(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without configured targets a good point is kept even when its own venue is judged below the bar
    (the verdict is recorded all the same)."""
    seen: list[str] = []
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor({"venue/jcp": "below"}, seen))
    s = _services(workspace, runtime=_verifying_runtime([]), targets=[])
    pid, result = await _verify_user_point(s)
    assert result.outcomes[pid] == "verified", result
    assert seen == ["venue/jcp"]
    point = s.points.get(pid)
    assert point.status is PointStatus.VERIFIED
    assert [(v.target_id, v.level.value) for v in point.venue_fit] == [("venue/jcp", "below")]


async def test_a_failed_assessment_of_the_users_venue_keeps_the_point(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor({"venue/jcp": "error"}, seen))
    s = _services(workspace, runtime=_verifying_runtime([]), targets=[])
    pid, result = await _verify_user_point(s)
    assert result.outcomes[pid] == "verified" and seen == ["venue/jcp"]
    kinds = [f.kind for f in s.workspace.state.memory.latest(30)]
    assert "venue_failed" in kinds


async def test_the_configured_targets_still_decide_and_are_assessed(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quick depth: a user venue that meets the bar does not end the loop early; the configured primary
    target is assessed and decides (below → below_bar)."""
    seen: list[str] = []
    levels = {"venue/jcp": "meets", "tier/ccf-a-ai-ml-conf": "below"}
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor(levels, seen))
    s = _services(
        workspace,
        runtime=_verifying_runtime([]),
        targets=[VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary")],
    )
    pid, result = await _verify_user_point(s)
    assert seen == ["venue/jcp", "tier/ccf-a-ai-ml-conf"]
    assert result.outcomes[pid] == "below_bar", result
    assert {v.target_id: v.level.value for v in s.points.get(pid).venue_fit} == levels


@pytest.mark.parametrize("configured_as", ["venue/jcp", "jcp"])
@pytest.mark.parametrize("depth", ["quick", "standard"])
async def test_a_configured_target_the_user_named_is_assessed_first(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, depth: str, configured_as: str
) -> None:
    """The user names ``jcp``, the project's secondary target: it is assessed first (and keeps its say in
    the save rule as a configured target), so the early stop cannot skip it."""
    seen: list[str] = []
    levels = {"venue/jcp": "meets", "jcp": "meets", "tier/ccf-a-ai-ml-conf": "meets"}
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor(levels, seen))
    s = _services(
        workspace,
        runtime=_verifying_runtime([]),
        targets=[
            VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary"),
            VenueTarget(id=configured_as, priority="secondary"),
        ],
    )
    cfg = s.workspace.config.model_copy(deep=True)
    cfg.points.verify_depth = depth  # type: ignore[assignment]
    s.workspace.save_config(cfg)
    pid, result = await _verify_user_point(s)
    assert seen == [configured_as]  # first, and it meets the save rule: quick / standard stop there
    assert result.outcomes[pid] == "verified", result
    assert [(v.target_id, v.level.value) for v in s.points.get(pid).venue_fit] == [(configured_as, "meets")]


async def test_a_configured_target_the_user_named_still_decides_the_save_rule(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    levels = {"venue/jcp": "below", "tier/ccf-a-ai-ml-conf": "below"}
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor(levels, seen))
    s = _services(
        workspace,
        runtime=_verifying_runtime([]),
        targets=[
            VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary"),
            VenueTarget(id="venue/jcp", priority="secondary"),
        ],
    )
    pid, result = await _verify_user_point(s)
    assert seen == ["venue/jcp", "tier/ccf-a-ai-ml-conf"]
    assert result.outcomes[pid] == "below_bar", result


async def test_runs_recorded_before_user_venue_first_keep_the_priority_order(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = pipelines.common_settings

    def old_settings(s: Any, depth: Any) -> dict[str, Any]:
        st = original(s, depth)
        st.pop("user_venue_first")
        return st

    monkeypatch.setattr(pipelines, "common_settings", old_settings)
    seen: list[str] = []
    levels = {"venue/jcp": "meets", "tier/ccf-a-ai-ml-conf": "meets"}
    monkeypatch.setattr(pipelines, "_assess_venue", _fake_assessor(levels, seen))
    s = _services(
        workspace,
        runtime=_verifying_runtime([]),
        targets=[
            VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary"),
            VenueTarget(id="venue/jcp", priority="secondary"),
        ],
    )
    pid, result = await _verify_user_point(s)
    assert seen == ["tier/ccf-a-ai-ml-conf"] and result.outcomes[pid] == "verified"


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


# --- resume and budgets ------------------------------------------------------------------------------


def _counting_runtime(calls: list[str], on_call: Any = None) -> FakeRuntime:
    """DEMO answers; every venue_assessor call is counted per point (``on_call(point_id, calls)`` runs
    before the answer)."""

    def handler(call: AgentCall[Any]) -> Any:
        if call.prompt_ref.startswith("venue_assessor."):
            pid = str(call.attribution.point_id if call.attribution else "?")
            calls.append(pid)
            if on_call is not None:
                on_call(pid, calls)
        return demo_handler(call)

    return FakeRuntime(default=handler, usd_per_1k_tokens=0.002)


def _assessed_events(s: Any, pid: str) -> list[Any]:
    return [
        e for e in s.workspace.events.iter_events() if e.type == "point.venue_assessed" and e.subject == pid
    ]


async def test_a_resumed_job_does_not_assess_recorded_targets_again(workspace: Workspace) -> None:
    calls: list[str] = []
    holder: dict[str, Any] = {}

    def pause_once(pid: str, _calls: list[str]) -> None:
        if not holder.get("paused"):  # the user pauses while the first point is assessed
            holder["paused"] = True
            holder["s"].jobs.request_control(holder["job"], "pause", actor=Actor.user())

    s = _services(workspace, runtime=_counting_runtime(calls, pause_once))
    holder["s"] = s
    a = _verified(s, "First idea about voting")
    b = _verified(s, "Second idea about retrieval")
    job = s.jobs.create("assess", {"point_ids": [a, b]}, actor=Actor.user())
    holder["job"] = job.id
    params = AssessParams(job_id=job.id, point_ids=[a, b])

    first = await assess_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and s.jobs.get(job.id).state is JobState.PAUSED
    level_a = first.outcomes[a]["tier/ccf-c-ai-ml-conf"]
    assert level_a in {"meets", "borderline", "below"} and calls.count(b) == 0
    calls_a, charges_a = calls.count(a), len(s.budget.charges(job_id=job.id))
    assert calls_a > 0 and len(_assessed_events(s, a)) == 1

    s.jobs.request_control(job.id, "run", actor=Actor.user())
    second = await assess_pipeline(AutoAnswerJobContext(s, job.id), s, params)  # a new workflow (attempt 1)
    assert second.outcome == "done" and s.jobs.get(job.id).state is JobState.COMPLETED
    assert calls.count(a) == calls_a  # no new call for the point recorded before the pause
    assert second.outcomes[a] == {"tier/ccf-c-ai-ml-conf": level_a}  # reported from the record
    assert second.outcomes[b]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}
    assert len(_assessed_events(s, a)) == 1 and len(_assessed_events(s, b)) == 1
    assert len(s.budget.charges(job_id=job.id)) == charges_a + calls.count(b)  # only the second point's calls
    assert second.summary["assessed"] == 2
    found = [f for f in s.workspace.state.memory.latest(30) if f.kind == "venue_assessed"]
    assert len(found) == 2  # one finding per assessed target, none repeated by the resume


async def test_a_job_paused_by_its_budget_continues_where_it_stopped(workspace: Workspace) -> None:
    calls: list[str] = []
    holder: dict[str, Any] = {}

    def exhaust_on_second_point(pid: str, _calls: list[str]) -> None:
        if pid == holder["b"] and not holder.get("exhausted"):
            holder["exhausted"] = True  # the job budget runs out while the second point is assessed
            holder["s"].budget.set_limit("job", holder["job"], 0.0, actor=Actor.user())

    s = _services(workspace, runtime=_counting_runtime(calls, exhaust_on_second_point))
    holder["s"] = s
    a = _verified(s, "First idea about voting")
    b = holder["b"] = _verified(s, "Second idea about retrieval")
    job = s.jobs.create("assess", {"point_ids": [a, b]}, actor=Actor.user())
    holder["job"] = job.id
    params = AssessParams(job_id=job.id, point_ids=[a, b])

    first = await assess_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert first.outcome == "paused" and first.reason == "budget"
    assert first.outcomes[a]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}
    assert not _assessed_events(s, b)
    calls_a = calls.count(a)

    s.budget.set_limit("job", job.id, None, actor=Actor.user())  # the user raises the budget
    s.jobs.request_control(job.id, "run", actor=Actor.user())
    second = await assess_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert second.outcome == "done" and s.jobs.get(job.id).state is JobState.COMPLETED
    assert calls.count(a) == calls_a  # the raised budget is not spent on the finished point
    assert second.outcomes[b]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}
    assert len(_assessed_events(s, a)) == 1 and len(_assessed_events(s, b)) == 1


async def test_a_point_budget_stops_only_that_point(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_counting_runtime(calls))
    poor = _verified(s, "First idea about voting")
    rich = _verified(s, "Second idea about retrieval")
    s.budget.set_limit("point", poor, 0.0, actor=Actor.user())
    job = s.jobs.create("assess", {"point_ids": [poor, rich]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[poor, rich])
    )
    assert result.outcome == "done" and s.jobs.get(job.id).state is JobState.COMPLETED
    assert result.outcomes[poor] == {"tier/ccf-c-ai-ml-conf": "budget"}
    assert result.outcomes[rich]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}
    assert calls.count(poor) == 0 and not _assessed_events(s, poor)
    findings = [f for f in s.workspace.state.memory.latest(30) if f.kind == "point_budget"]
    assert findings and poor in findings[0].text


# --- scope similarity through the real pipeline path (plan §5.4 item 2.1) --------------------------

ABSTRACTS = [
    "We present a discontinuous Galerkin scheme for compressible turbulent flow with shock capturing.",
    "A neural operator learns the solution map of the Navier-Stokes equations for turbulent channel flow.",
    "Physics-informed neural networks approximate solutions of partial differential equations in fluid dynamics.",
    "A lattice Boltzmann method simulates multiphase flow in porous media with high accuracy.",
    "We study reduced order models for turbulent flows using proper orthogonal decomposition and neural networks.",
    "An implicit time integration scheme for stiff kinetic equations in plasma physics.",
]


class _VenueWorks:
    """Literature service stand-in: the venue's recent works (OpenAlex records with abstracts). Each request
    is counted like a real one (``record_literature_call``)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def source(self, name: str) -> object | None:
        return object() if name == "openalex" else None

    async def venue_source(self, query: str) -> tuple[dict[str, Any] | None, None]:
        record_literature_call("openalex")
        self.calls.append(f"venue_source:{query}")
        return {"id": "https://openalex.org/S148709879"}, None

    async def source_works(
        self, sid: str, *, filters: Any = None, limit: int = 50, sort: Any = None
    ) -> list[dict[str, Any]]:
        record_literature_call("openalex")
        self.calls.append(f"source_works:{sid}")
        rows = []
        for i, text in enumerate(ABSTRACTS):
            words = text.split()
            rows.append(
                {
                    "id": f"https://openalex.org/W{i}",
                    "doi": f"https://doi.org/10.1016/j.jcp.2024.{i}",
                    "title": " ".join(words[:6]),
                    "abstract_inverted_index": {w: [k] for k, w in enumerate(words)},
                    "cited_by_count": 100 - i,
                }
            )
        return rows

    async def works_by_doi(self, dois: list[str]) -> list[Any]:
        record_literature_call("openalex")
        return []


async def test_the_scope_similarity_reaches_the_recorded_verdict(workspace: Workspace) -> None:
    """``ExploreServices.embedder()`` (the knowledge base's embedder) → ``_assess_venue`` →
    ``assess_point_detailed(scope_similarity=…)`` → the recorded judgment record; its OpenAlex requests
    are one ``budget.literature_used`` of stage ``venue_assess``."""
    clear_vector_cache()
    lit = _VenueWorks()
    embedder = HashEmbedder()
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = []
    workspace.save_config(cfg)
    s = make_demo_services(
        workspace,
        runtime=FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002),
        literature=lit,
        kb=SimpleNamespace(embedder=embedder),
    )
    s.demo = False  # the similarity is never computed in demo mode
    assert s.embedder() is embedder
    pid = _verified(s)
    job = s.jobs.create("assess", {"point_ids": [pid], "targets": ["jcp"]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid], targets=["jcp"])
    )
    assert result.outcomes[pid]["venue/jcp"] in {"meets", "borderline", "below"}, result
    assert lit.calls == ["source_works:S148709879"]  # the profile's OpenAlex id: no ISSN lookup
    verdict = next(v for v in s.points.get(pid).venue_fit if v.target_id == "venue/jcp")
    scope = verdict.record.scope
    assert scope.similarity is not None and 0.0 <= scope.similarity <= 1.0
    assert scope.similarity_works == len(ABSTRACTS)
    assert scope.similarity_model == embedder.model_id
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}", scope.similarity_window or "")
    uses = [u for u in s.budget.literature_uses(job_id=job.id) if u.stage == "venue_assess"]
    assert len(uses) == 1 and uses[0].point_id == pid and uses[0].requests == {"openalex": 1}


async def test_venue_budget_pause_still_records_completed_literature_requests(workspace: Workspace) -> None:
    class PausedEmbedder:
        model_id = "test:paused"

        async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
            raise BudgetExceeded("embedding budget is used up")

    lit = _VenueWorks()
    s = make_demo_services(
        workspace,
        literature=lit,
        kb=SimpleNamespace(embedder=PausedEmbedder()),
    )
    s.demo = False
    payload = {
        "target": "venue/jcp",
        "point": {"title": "Neural operator surrogates", "problem": "Turbulent flow prediction."},
        "idem": "J0001:a0:v0:venue:0",
        "job_id": "J0001",
        "point_id": "P0001",
        "locale": "en",
        "systems": [],
    }
    with pytest.raises(BudgetExceeded):
        await pipelines._assess_venue(s, payload)
    [use] = s.budget.literature_uses(job_id="J0001")
    assert use.point_id == "P0001" and use.stage == "venue_assess"
    assert use.requests == {"openalex": 1}


# --- recorded experiment evidence (design §7, test 22) ----------------------------------------------


def _import_run(s: Any, tmp_path: Path, name: str, value: float, seed: int, point_id: str) -> str:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (src / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
    )
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return str(ExperimentService(s.workspace).import_run(src, point_id=point_id).run.id)


def _evidence_request(s: Any, tmp_path: Path, pid: str, tag: str, *, refuting: bool = False) -> EvidenceRequest:
    method = [0.5, 0.55, 0.6] if refuting else [0.9, 0.95, 1.0]
    baseline = [0.9, 0.95, 1.0] if refuting else [0.5, 0.55, 0.6]
    mids = [_import_run(s, tmp_path, f"{tag}-m{i}", v, i, pid) for i, v in enumerate(method, start=1)]
    bids = [_import_run(s, tmp_path, f"{tag}-b{i}", v, i, pid) for i, v in enumerate(baseline, start=1)]
    return EvidenceRequest(
        metric="acc",
        better="higher",
        method=mids,
        baseline=bids,
        rigor={item: True for item in RigorItem},
    )


async def test_assess_job_passes_evidence_seeds_and_type_to_the_assessor(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    original = pipelines._assess_venue

    async def capture(s: Any, payload: dict[str, Any]) -> dict[str, Any]:
        seen.append(payload["point"])
        return await original(s, payload)

    monkeypatch.setattr(pipelines, "_assess_venue", capture)
    s = _services(workspace)
    pid = _verified(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "ok"))
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}, result
    assert seen[0]["evidence_type"] == "experiment"
    assert seen[0]["seeds"] == 3
    assert seen[0]["rigor_passed"] is True
    assert seen[0]["scores"]["E"] == 3.0


async def test_a_recording_during_the_job_is_not_overwritten(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job loaded the point before the recording (stamp ``""``): its verdict must not replace
    what the newer evidence says (design §7)."""
    s = _services(workspace)
    pid = _verified(s)
    request = _evidence_request(s, tmp_path, pid, "during")

    async def record_during(s_: Any, payload: dict[str, Any]) -> dict[str, Any]:
        s_.points.record_evidence(pid, request)
        version = s_.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "below", "profile_version": version}}

    monkeypatch.setattr(pipelines, "_assess_venue", record_during)
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == {"tier/ccf-c-ai-ml-conf": "skipped:evidence_changed"}
    assert result.summary["assessed"] == 0
    assert s.points.get(pid).venue_fit == []
    assert not [e for e in s.workspace.events.iter_events() if e.type == "point.venue_assessed"]
    assert s.points.get(pid).experiment_evidence is not None  # the recording itself stands


async def test_a_second_recording_during_the_job_is_not_overwritten(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _services(workspace)
    pid = _verified(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "first"))
    newer = _evidence_request(s, tmp_path, pid, "second")

    async def record_during(s_: Any, payload: dict[str, Any]) -> dict[str, Any]:
        s_.points.record_evidence(pid, newer)
        version = s_.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "below", "profile_version": version}}

    monkeypatch.setattr(pipelines, "_assess_venue", record_during)
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == {"tier/ccf-c-ai-ml-conf": "skipped:evidence_changed"}
    assert s.points.get(pid).venue_fit == []


async def test_a_void_during_the_job_is_not_overwritten(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _services(workspace)
    pid = _verified(s)
    request = _evidence_request(s, tmp_path, pid, "voided")
    s.points.record_evidence(pid, request)

    async def void_during(s_: Any, payload: dict[str, Any]) -> dict[str, Any]:
        ExperimentService(s_.workspace).mark_run(request.method[0], "void", reason="bad data")
        version = s_.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    monkeypatch.setattr(pipelines, "_assess_venue", void_during)
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == {"tier/ccf-c-ai-ml-conf": "skipped:evidence_changed"}
    assert s.points.get(pid).venue_fit == []
    assert not s.points.get(pid).experiment_evidence.valid


async def test_unchanged_evidence_is_recorded_and_old_snapshots_skip_the_check(
    workspace: Workspace, tmp_path: Path
) -> None:
    s = _services(workspace)
    pid = _verified(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "stable"))
    job = s.jobs.create("assess", {"point_ids": [pid]}, actor=Actor.user())
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid]["tier/ccf-c-ai-ml-conf"] in {"meets", "borderline", "below"}, result
    assert len(s.points.get(pid).venue_fit) == 1
    # ``None`` (a snapshot recorded before the stamp existed): record without checking
    verdict = {"target_id": "venue/jcp", "level": "meets", "profile_version": "1"}
    assert pipelines._record_assessed(s, pid, verdict, "manual:old") == {"recorded": True}
    assert pipelines._assess_load(s, pid, None)["evidence_stamp"] != ""
    bare = _verified(s, "A point without evidence")
    assert pipelines._assess_load(s, bare, None)["evidence_stamp"] == ""
