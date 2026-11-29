"""verify_pipeline: user-added points (complete_card + NeedsInput → point-level question, job continues),
analyze / scan pipelines on their own."""

from __future__ import annotations

from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.contracts import AnalyzeParams, ScanParams, VerifyParams
from orange_core.explore.pipelines import analyze_direction_pipeline, scan_pipeline, verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobState
from orange_core.points import PointStatus
from orange_core.workspace import Workspace


def _services(workspace: Workspace):  # type: ignore[no-untyped-def]
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    workspace.save_config(cfg)
    return make_demo_services(workspace)


async def test_verify_user_point_needs_input_then_verifies(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(
        "Medical report triage with language models", expected_revision=0, actor=Actor.user()
    )
    vague = s.points.add_user_point("Contrastive pre-training for rare-disease report triage")
    ready = s.points.add_user_point(
        "Self-consistency voting for multi-hop questions",
        hypothesis="Voting over 5 samples improves exact match by 2 points on HotpotQA.",
        method="Sample 5 chains, majority-vote the answer, compare with greedy decoding.",
        dataset="HotpotQA",
    )
    assert vague.status is PointStatus.QUEUED and ready.status is PointStatus.QUEUED  # verify_mode auto
    job = s.jobs.create("verify", {"ids": [vague.id, ready.id]}, actor=Actor.user())

    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[vague.id, ready.id])
    )
    assert result.outcome == "done"
    # the vague point asks a blocking point-level question; the job continued with the other point
    assert result.outcomes[vague.id] == "needs_input"
    assert result.outcomes[ready.id] in {"verified", "inconclusive", "rejected", "below_bar"}
    q = s.questions.open_blocking_for_point(vague.id)
    assert len(q) == 1 and q[0].category.value == "dataset" and job.id in q[0].job_ids
    point = s.points.get(vague.id)
    assert point.flags.needs_input and point.status is PointStatus.QUEUED
    assert s.jobs.get(job.id).state is JobState.COMPLETED
    done = s.points.get(ready.id)
    assert set(done.scores) == {"N", "S", "F", "V", "C"}  # scored by the panel during verification
    assert done.status.value == result.outcomes[ready.id] or done.status is PointStatus.ARCHIVED

    # the user answers; a later verification uses the answer, drafts the card and verifies it
    s.questions.answer(q[0].id, "A public benchmark", actor=Actor.user("web"))
    assert not s.points.get(vague.id).flags.needs_input
    job2 = s.jobs.create("verify", {"ids": [vague.id]}, actor=Actor.user())
    result2 = await verify_pipeline(
        AutoAnswerJobContext(s, job2.id), s, VerifyParams(job_id=job2.id, point_ids=[vague.id])
    )
    assert result2.outcome == "done"
    assert result2.outcomes[vague.id] in {"verified", "inconclusive", "rejected", "below_bar"}
    filled = s.points.get(vague.id)
    assert filled.hypothesis.startswith("[DEMO]") and filled.method
    assert filled.evidence_type is not None and filled.evidence_type.value == "reasoning"
    assert len(filled.reasoning_reviews) >= 2


async def test_verify_unknown_and_finished_points(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text("Anything", expected_revision=0, actor=Actor.user())
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=["P0099"])
    )
    assert result.outcomes == {"P0099": "not_found"}
    assert result.outcome == "done"


async def test_analyze_pipeline_coarse_and_scan_pipeline(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text("Retrieval-augmented generation", expected_revision=0, actor=Actor.user())
    analyzed = await analyze_direction_pipeline(
        AutoAnswerJobContext(s, "local"), s, AnalyzeParams(job_id="local")
    )
    assert analyzed.outcome == "done" and analyzed.kind == "coarse"
    assert len(analyzed.missing) >= 3 and analyzed.question_ids == []  # coarse → scan instead of questions

    job = s.jobs.create("scan", {}, actor=Actor.user("web"))
    scanned = await scan_pipeline(AutoAnswerJobContext(s, job.id), s, ScanParams(job_id=job.id))
    assert scanned.outcome == "done"
    assert 3 <= len(scanned.subdirections) <= 8 and scanned.question_id
    q = s.questions.get(scanned.question_id)
    assert q.is_open and q.blocking and len(q.options) == len(scanned.subdirections)
    assert s.jobs.get(job.id).state is JobState.COMPLETED
    view = s.direction.get()
    assert view.scanned and view.last_scan_job_id == job.id and view.scope_question_id == q.id
    scan_md = (workspace.paths.direction / "scan.md").read_text(encoding="utf-8")
    assert "# Domain scan" in scan_md and view.subdirections[0].title in scan_md


async def test_analyze_pipeline_detailed_asks_questions(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(
        "Problem: predict crack growth with a neural operator model; data: public fatigue benchmark; "
        "metric: RMSE error.",
        expected_revision=0,
        actor=Actor.user(),
    )
    res = await analyze_direction_pipeline(AutoAnswerJobContext(s, "local"), s, AnalyzeParams(job_id="local"))
    assert res.kind == "detailed" and res.missing == ["compute"]
    assert len(res.question_ids) == 1
    q = s.questions.get(res.question_ids[0])
    assert q.category.value == "budget" and q.blocking and q.stage == "direction.clarify.compute"
    assert q.options  # suggestions from the clarifier become options


async def test_scan_without_direction_is_blocked(workspace: Workspace) -> None:
    s = _services(workspace)
    job = s.jobs.create("scan", {}, actor=Actor.user())
    res = await scan_pipeline(AutoAnswerJobContext(s, job.id), s, ScanParams(job_id=job.id))
    assert res.outcome == "blocked" and res.reason == "direction_missing"
    assert s.jobs.get(job.id).state is JobState.FAILED


async def test_standard_depth_still_falls_back_to_reasoning(workspace: Workspace) -> None:
    """No experiment executor exists (docs/dev/COMPUTE.md): ``standard`` depth verifies by reasoning
    and records ``mve_fallback_reasoning``; ``quick`` does not add the reason."""
    s = _services(workspace)
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    reasons: dict[str, str] = {}
    for depth in ("standard", "quick"):
        point = s.points.add_user_point(
            f"Self-consistency voting ({depth})",
            hypothesis="Voting over 5 samples improves exact match by 2 points on HotpotQA.",
            method="Sample 5 chains, majority-vote the answer, compare with greedy decoding.",
            dataset="HotpotQA",
        )
        job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
        result = await verify_pipeline(
            AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[point.id], depth=depth)
        )
        assert result.outcome == "done"
        done = s.points.get(point.id)
        assert done.evidence_type is not None and done.evidence_type.value == "reasoning"
        reasons[depth] = " ".join(str(h.reason or "") for h in done.history)
    assert "mve_fallback_reasoning" in reasons["standard"]
    assert "mve_fallback_reasoning" not in reasons["quick"]
