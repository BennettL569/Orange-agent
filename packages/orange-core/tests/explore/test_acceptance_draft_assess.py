"""Acceptance criteria of the ``draft`` (plan §5.2.1) and ``assess`` (plan D11a) jobs: the receipt says
whether every card was drafted (or waits for an answer) and whether every target got a verdict."""

from __future__ import annotations

from typing import Any

from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.acceptance import CRITERIA, evaluate_receipt
from orange_core.explore.contracts import AssessParams, DraftParams
from orange_core.explore.drafting import draft_pipeline
from orange_core.explore.pipelines import assess_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobKind
from orange_core.points import Action, PointStatus
from orange_core.points.drafting import confirm_draft
from orange_core.shared_types import EvidenceType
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


def _services(workspace: Workspace) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.verify_mode = "manual"
    workspace.save_config(cfg)
    s = make_demo_services(workspace)
    s.direction.set_text("Multi-hop question answering with LLMs", expected_revision=0, actor=Actor.user())
    return s


def _statuses(s: Any, job_id: str) -> dict[str, str]:
    return {c.id: c.status for c in evaluate_receipt(s, s.jobs.get(job_id)).criteria}


def test_draft_and_assess_have_criteria() -> None:
    assert [c.id for c in CRITERIA[JobKind.DRAFT]] == ["drafts_completed", "within_budget"]
    assert [c.id for c in CRITERIA[JobKind.ASSESS]] == ["venues_assessed", "within_budget"]


async def test_draft_receipt(workspace: Workspace) -> None:
    s = _services(workspace)
    drafted = s.points.add_user_point("Self-consistency voting on a QA benchmark", draft=True)
    asked = s.points.add_user_point("Contrastive pre-training for triage", draft=True)  # demo asks
    job = s.jobs.create("draft", {"point_ids": [drafted.id, asked.id]}, actor=Actor.user())
    result = await draft_pipeline(
        AutoAnswerJobContext(s, job.id), s, DraftParams(job_id=job.id, point_ids=[drafted.id, asked.id])
    )
    assert result.outcomes == {drafted.id: "drafted", asked.id: "needs_input"}
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    criterion = next(c for c in receipt.criteria if c.id == "drafts_completed")
    assert criterion.status == "passed" and criterion.evidence["unfinished"] == []  # one waits for an answer
    assert receipt.passed

    # a draft the job never reached (no answer pending, not completed) fails the criterion
    left = s.points.add_user_point("A draft nobody completed", draft=True)
    other = s.jobs.create("draft", {"point_ids": [left.id, "P9999"]}, actor=Actor.user())
    receipt = evaluate_receipt(s, s.jobs.get(other.id))
    criterion = next(c for c in receipt.criteria if c.id == "drafts_completed")
    assert criterion.status == "failed" and criterion.evidence["unfinished"] == [left.id]
    assert criterion.evidence["missing"] == ["P9999"] and not receipt.passed

    # confirmed by the user meanwhile: nothing left to draft
    confirm_draft(s.points, s.questions, left.id)
    assert _statuses(s, other.id)["drafts_completed"] == "passed"
    empty = s.jobs.create("draft", {}, actor=Actor.user())
    assert _statuses(s, empty.id)["drafts_completed"] == "not_applicable"


def _verified(s: Any, title: str) -> str:
    p = s.points.create_candidate(
        title=title, problem="Multi-hop QA is brittle.", hypothesis="Voting helps.", method="Vote.", scores=GOOD
    )
    s.points.transition(p.id, Action.ENQUEUE)
    s.points.transition(p.id, Action.START_VERIFY)
    s.points.finish_verification(
        p.id, PointStatus.VERIFIED, evidence_type=EvidenceType.REASONING, upgrade_experiment="Run it."
    )
    return str(p.id)


async def test_assess_receipt(workspace: Workspace) -> None:
    s = _services(workspace)
    pid = _verified(s, "Self-consistency voting for multi-hop question answering")
    unverified = s.points.add_user_point("Not verified yet").id
    job = s.jobs.create("assess", {"point_ids": [pid, unverified], "targets": ["jcp"]}, actor=Actor.user())
    # before the job ran: the target has no verdict yet
    assert _statuses(s, job.id)["venues_assessed"] == "failed"
    result = await assess_pipeline(
        AutoAnswerJobContext(s, job.id), s, AssessParams(job_id=job.id, point_ids=[pid, unverified], targets=["jcp"])
    )
    assert result.outcome == "done"
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    criterion = next(c for c in receipt.criteria if c.id == "venues_assessed")
    assert criterion.status == "passed", criterion
    assert criterion.evidence["skipped"] == {unverified: "not_verified"} and criterion.evidence["unassessed"] == {}
    assert receipt.passed

    only_unverified = s.jobs.create("assess", {"point_ids": [unverified]}, actor=Actor.user())
    assert _statuses(s, only_unverified.id)["venues_assessed"] == "not_applicable"
