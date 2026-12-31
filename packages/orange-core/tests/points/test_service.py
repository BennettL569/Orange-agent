"""PointService: commands, guards, idempotency, lists and scheduling (plan §5.2, §5.2.1, §5.3)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.config import patch_config
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor, NewEvent
from orange_core.points import (
    Action,
    FieldNotEditable,
    FixRefused,
    InvalidFlag,
    InvalidTransition,
    PointNotFound,
    PointReviseRefused,
    PointService,
    PointStatus,
    Stage,
)
from orange_core.points.model import (
    DimensionScore,
    JudgeScore,
    archive_reason_entry,
    done_by_user,
    last_archiving,
)
from orange_core.points.scoring import RUBRIC_VERSION, aggregate_judges
from orange_core.points.views import write_views
from orange_core.shared_types import Conclusion, Dimension, EvidenceType, Origin, RigorItem, VerdictLevel
from orange_core.workspace import Workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))


def panel(value: float, evidence: str = "doi:10.1/x") -> dict[str, Any]:
    """A valid pre-verification score: 3 judges, 3 families, evidence cited."""
    return {
        "value": value,
        "evidence": [evidence],
        "judges": [{"model": m, "family": f, "value": value} for m, f in PANEL],
    }


def measured(value: float, run: str = "run:mve-1") -> dict[str, Any]:
    """An E score measured from MVE runs (no judge panel needed)."""
    return {"value": value, "evidence": [run]}


GOOD = {d: panel(4) for d in "NSFVC"}
WEAK = {d: panel(2) for d in "NSFVC"}
ALL_R = {item.value: True for item in RigorItem}


def configure(ws: Workspace, patch: dict[str, Any]) -> None:
    ws.save_config(patch_config(ws.config, patch))


@pytest.fixture
def svc(workspace: Workspace) -> PointService:
    return PointService(workspace)


@pytest.fixture
def manual(workspace: Workspace) -> PointService:
    configure(workspace, {"points": {"verify_mode": "manual"}})
    return PointService(workspace)


def candidate(svc: PointService, title: str = "Graph transfer", scores: dict | None = None, **kw: Any):
    return svc.create_candidate(
        title=title, problem="p", hypothesis="h", scores=GOOD if scores is None else scores, **kw
    )


def to_verifying(svc: PointService, pid: str) -> None:
    point = svc.get(pid)
    if point.status is PointStatus.CANDIDATE:
        svc.transition(pid, Action.ENQUEUE)
    elif point.status is PointStatus.UNVERIFIED:
        svc.transition(pid, Action.REQUEST_VERIFY)
    svc.transition(pid, Action.START_VERIFY)


def events_of(ws: Workspace, type_: str | None = None) -> list:
    return [e for e in ws.events.iter_events(0) if type_ is None or e.type == type_]


# --- adding ---------------------------------------------------------------------------------


def test_add_user_point_auto_queues(svc: PointService, workspace: Workspace) -> None:
    assert workspace.config.points.verify_mode == "auto"
    p = svc.add_user_point(
        "Sparse attention for long-context retrieval\nwith more details",
        hypothesis="Sparse beats dense at 32k",
        method="top-k attention",
        dataset="LongBench",
        papers=["doi:10.1/abc", " ", "arxiv:2401.00001"],
        venue="ccf-b",
    )
    assert p.id == "P0001" and p.origin is Origin.USER
    assert p.status is PointStatus.QUEUED
    assert [h.action for h in p.history] == ["create", "request_verify"]
    assert p.history[0].actor.kind == "user" and p.history[1].actor.kind == "system"
    assert p.title == "Sparse attention for long-context retrieval"
    assert p.slug == "sparse-attention-for-long-context"
    assert p.problem.startswith("Sparse attention") and p.hypothesis == "Sparse beats dense at 32k"
    assert p.resources.datasets == ["LongBench"]
    assert p.user_inputs is not None and p.user_inputs.papers == ["doi:10.1/abc", "arxiv:2401.00001"]
    assert p.user_inputs.venue == "ccf-b"
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.not_scored"
    created = events_of(workspace, "point.created")
    assert len(created) == 1 and created[0].data["display_id"] == "P0001"


def test_add_user_point_manual_mode(manual: PointService) -> None:
    p = manual.add_user_point("An idea")
    assert p.status is PointStatus.UNVERIFIED and p.revision == 1
    assert p.conclusion is not None and p.conclusion.next_step_key == "points.next_step.verify"


def test_add_user_point_titles(manual: PointService) -> None:
    long = "word " * 60
    p = manual.add_user_point(long)
    assert len(p.title) <= 120 and p.title.endswith("…")
    cjk = manual.add_user_point("基于扩散模型的医学图像分割")
    assert cjk.slug == "" and cjk.title == "基于扩散模型的医学图像分割"
    named = manual.add_user_point("idea text", title="  Custom title ")
    assert named.title == "Custom title"
    with pytest.raises(ValidationFailed):
        manual.add_user_point("   ")


def test_add_user_point_as_a_draft_is_never_queued(svc: PointService, workspace: Workspace) -> None:
    """Plan §5.2.1: a card draft waits for the user's confirmation, even with verify_mode = "auto"."""
    p = svc.add_user_point(
        "Sparse attention for long-context retrieval",
        dataset="LongBench",
        datasets=["LongBench", " SCROLLS ", ""],
        papers=["arXiv:2401.00001", "arXiv:2401.00001"],
        draft=True,
    )
    assert p.status is PointStatus.DRAFT and [h.action for h in p.history] == ["create"]
    assert p.draft is not None and not p.draft.completed and p.draft.error is None
    assert p.resources.datasets == ["LongBench", "SCROLLS"]
    assert p.user_inputs is not None and p.user_inputs.title is None
    assert p.user_inputs.datasets == ["LongBench", "SCROLLS"] and p.user_inputs.papers == ["arXiv:2401.00001"]
    assert p.conclusion is not None and p.conclusion.next_step_key == "points.next_step.confirm_draft"
    assert events_of(workspace, "point.transitioned") == []
    with pytest.raises(InvalidTransition) as info:
        svc.request_verification(p.id)
    assert info.value.reason == "not_confirmed"

    # an archived draft is restored as a draft
    svc.transition(p.id, Action.ARCHIVE)
    assert svc.transition(p.id, Action.RESTORE).status is PointStatus.DRAFT


def test_confirm_a_draft(manual: PointService, workspace: Workspace) -> None:
    p = manual.add_user_point("An idea", title="My title", draft=True)
    assert p.user_inputs is not None and p.user_inputs.title == "My title"
    with pytest.raises(ConflictError):
        manual.confirm(p.id, expected_revision=p.revision + 1)
    with pytest.raises(FieldNotEditable):
        manual.confirm(p.id, patch={"status": "verified"})
    assert manual.get(p.id).status is PointStatus.DRAFT  # refusals write nothing
    done = manual.confirm(
        p.id, patch={"hypothesis": "It helps by 2 points."}, expected_revision=p.revision, idem="c1"
    )
    assert done.status is PointStatus.UNVERIFIED and done.hypothesis == "It helps by 2 points."
    assert [h.action for h in done.history] == ["create", "confirm"]
    assert manual.confirm(p.id, idem="c1").revision == done.revision  # replayed
    with pytest.raises(InvalidTransition):
        manual.confirm(p.id)
    with pytest.raises(InvalidTransition):
        manual.confirm(manual.add_user_point("Not a draft").id)


def test_confirm_in_auto_mode_queues(svc: PointService) -> None:
    p = svc.add_user_point("An idea", draft=True)
    done = svc.confirm(p.id)
    assert done.status is PointStatus.QUEUED
    assert [(h.action, h.reason) for h in done.history][1:] == [
        ("confirm", None),
        ("request_verify", "verify_mode_auto"),
    ]


def test_user_inputs_of_older_events_still_validate() -> None:
    from orange_core.points.model import UserInputs

    old = UserInputs.model_validate({"idea": "x", "papers": ["doi:10.1/a"], "venue": "ccf-a"})
    assert old.title is None and old.datasets == [] and old.pdfs == [] and old.references == []
    assert old.source is None


def test_add_user_point_is_idempotent(svc: PointService, workspace: Workspace) -> None:
    a = svc.add_user_point("idea", idem="req-1")
    b = svc.add_user_point("idea", idem="req-1")
    assert a.id == b.id == "P0001"
    assert len(svc.all()) == 1
    assert len(events_of(workspace, "point.transitioned")) == 1


def test_create_candidate(svc: PointService) -> None:
    p = svc.create_candidate(
        {"title": "Transfer GNN pretraining to molecules", "problem": "p"},
        hypothesis="h",
        scores={
            # the caller's value / disagreement are ignored: recomputed from the panel
            Dimension.N: DimensionScore(
                value=0, evidence=["doi:10.1/x"], judges=[JudgeScore(**j) for j in panel(4)["judges"]]
            ),
            "F": panel(3),
        },
        provenance={"models": ["deepseek:deepseek-v3.2"], "search_queries": ["gnn molecules"]},
        idem="explore:r1:c1",
    )
    assert p.origin is Origin.AGENT and p.status is PointStatus.CANDIDATE
    assert p.hypothesis == "h" and p.rubric_version == RUBRIC_VERSION
    assert p.scores[Dimension.N].value == 4 and p.scores[Dimension.F].value == 3
    assert p.provenance.models == ["deepseek:deepseek-v3.2"]
    assert p.history[0].actor == Actor.agent("explorer")
    assert p.conclusion is not None
    assert svc.create_candidate(title="ignored", idem="explore:r1:c1").id == p.id
    unscored = svc.create_candidate(title="no scores")
    assert unscored.rubric_version is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": ""},
        {"title": "x", "bogus_field": 1},
        {"title": "x", "scores": {"N": {"value": 7}}},
        {"title": "x", "scores": {"Z": {"value": 1}}},
        {"title": "x", "resources": {"est_cost_cny": -1}},
    ],
)
def test_create_candidate_validates(svc: PointService, workspace: Workspace, kwargs: dict) -> None:
    before = workspace.events.last_seq
    with pytest.raises(ValidationFailed):
        svc.create_candidate(**kwargs)
    assert workspace.events.last_seq == before


def test_ids_are_unique_across_threads(svc: PointService) -> None:
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(5):
                svc.create_candidate(title=f"t{n}-{i}")
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
    ids = [p.id for p in svc.all()]
    assert len(ids) == len(set(ids)) == 20


# --- transitions ------------------------------------------------------------------------------


def test_full_lifecycle(manual: PointService) -> None:
    p = manual.add_user_point("idea")
    to_verifying(manual, p.id)
    p = manual.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type=EvidenceType.EXPERIMENT,
        scores={**GOOD, "E": measured(4)},
        rigor=ALL_R,
        verdicts=[{"target_id": "ccf-b", "level": "meets"}],
    )
    assert p.status is PointStatus.VERIFIED and p.evidence_type is EvidenceType.EXPERIMENT
    assert p.scores[Dimension.E].value == 4 and all(p.rigor[i] for i in RigorItem)
    assert p.conclusion is not None and p.conclusion.value is Conclusion.RECOMMEND
    with pytest.raises(InvalidTransition) as info:
        manual.transition(p.id, Action.SELECT, primary_venue="ccf-b")
    assert info.value.reason == "direction_not_confirmed"
    p = manual.transition(
        p.id, Action.SELECT, direction_confirmed=True, primary_venue="ccf-b", actor=Actor.user("web")
    )
    assert p.status is PointStatus.SELECTED and p.primary_venue == "ccf-b"
    p = manual.transition(p.id, "start_work")
    assert (p.status, p.stage) == (PointStatus.IN_PROGRESS, Stage.PLANNING)
    p = manual.transition(p.id, Action.ADVANCE_STAGE, stage=Stage.WRITING)
    with pytest.raises(InvalidTransition):
        manual.transition(p.id, Action.ADVANCE_STAGE, stage=Stage.EXPERIMENTING)
    p = manual.transition(p.id, Action.ADVANCE_STAGE, stage="experimenting", reason="need one more run")
    assert p.stage is Stage.EXPERIMENTING and p.history[-1].reason == "need one more run"
    p = manual.transition(p.id, Action.COMPLETE)
    assert p.status is PointStatus.COMPLETED
    assert [h.action for h in p.history] == [
        "create",
        "request_verify",
        "start_verify",
        "finish_verify",
        "select",
        "start_work",
        "advance_stage",
        "advance_stage",
        "complete",
    ]


def test_dequeue_and_abort(manual: PointService) -> None:
    user = manual.add_user_point("idea")
    manual.transition(user.id, Action.REQUEST_VERIFY)
    assert manual.transition(user.id, Action.DEQUEUE).status is PointStatus.UNVERIFIED
    agent = candidate(manual)
    manual.transition(agent.id, Action.ENQUEUE)
    assert manual.transition(agent.id, Action.DEQUEUE).status is PointStatus.CANDIDATE
    to_verifying(manual, agent.id)
    assert manual.transition(agent.id, Action.ABORT).status is PointStatus.QUEUED


def test_start_verify_guards(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    manual.transition(p.id, Action.ENQUEUE)
    workspace.commit(
        NewEvent(
            type="question.created",
            actor=Actor.agent("clarifier"),
            subject="Q0001",
            data={
                "display_id": "Q0001",
                "blocking": True,
                "point_id": p.id,
                "category": "metric",
                "text": "Which metric?",
                "why": "",
                "options": [],
                "asked_by": "clarifier",
                "ask_policy": "balanced",
            },
        )
    )
    with pytest.raises(InvalidTransition) as info:
        manual.transition(p.id, Action.START_VERIFY)
    assert info.value.reason == "needs_input"
    assert manual.verification_queue() == []
    workspace.commit(
        NewEvent(
            type="question.answered",
            actor=Actor.user(),
            subject="Q0001",
            data={"answer": "F1", "answered_by": "user", "job_ids": [], "blocking": True},
        )
    )
    manual.pause(p.id, "budget")
    with pytest.raises(InvalidTransition) as info:
        manual.transition(p.id, Action.START_VERIFY)
    assert info.value.reason == "paused"
    manual.resume(p.id)
    assert manual.transition(p.id, Action.START_VERIFY).status is PointStatus.VERIFYING


def test_expected_revision(manual: PointService) -> None:
    p = candidate(manual)
    with pytest.raises(ConflictError):
        manual.transition(p.id, Action.ENQUEUE, expected_revision=p.revision + 1)
    assert manual.transition(p.id, Action.ENQUEUE, expected_revision=p.revision).status is PointStatus.QUEUED


def test_invalid_transitions_write_nothing(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    seq = workspace.events.last_seq
    for action in (
        Action.SELECT,
        Action.START_VERIFY,
        Action.RESTORE,
        Action.PURGE,
        Action.COMPLETE,
        "bogus",
    ):
        with pytest.raises(InvalidTransition):
            manual.transition(p.id, action)
    with pytest.raises(InvalidTransition) as info:
        manual.transition(p.id, Action.FINISH_VERIFY)
    assert info.value.reason == "missing_outcome"
    with pytest.raises(PointNotFound):
        manual.transition("P0999", Action.ENQUEUE)
    assert workspace.events.last_seq == seq


def test_transition_replay_with_idem(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    manual.transition(p.id, Action.ENQUEUE, idem="job1:enqueue")
    again = manual.transition(p.id, Action.ENQUEUE, idem="job1:enqueue")  # would be invalid now
    assert again.status is PointStatus.QUEUED
    assert len(events_of(workspace, "point.transitioned")) == 1


def test_request_verification(manual: PointService) -> None:
    user = manual.add_user_point("idea")
    assert manual.request_verification(user.id).status is PointStatus.QUEUED
    assert manual.request_verification(user.id).status is PointStatus.QUEUED  # no-op
    agent = candidate(manual)
    assert manual.request_verification(agent.id).status is PointStatus.QUEUED
    to_verifying(manual, agent.id)
    manual.finish_verification(agent.id, "inconclusive", evidence_type="experiment")
    assert manual.request_verification(agent.id).status is PointStatus.QUEUED
    to_verifying(manual, agent.id)
    manual.finish_verification(
        agent.id, "verified", evidence_type="reasoning", upgrade_experiment="3-seed run on a subset"
    )
    with pytest.raises(InvalidTransition):
        manual.request_verification(agent.id)


# --- verification results ---------------------------------------------------------------------


def test_below_bar_agent_points_become_negative_memory(manual: PointService, workspace: Workspace) -> None:
    agent = candidate(manual)
    to_verifying(manual, agent.id)
    seq = workspace.events.last_seq
    p = manual.finish_verification(
        agent.id, PointStatus.BELOW_BAR, evidence_type="experiment", scores={"E": measured(3)}, rigor=ALL_R
    )
    assert p.status is PointStatus.ARCHIVED and p.archived_from is PointStatus.BELOW_BAR
    assert p.negative_memory and p.archive_reason == "below_bar"
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.below_bar"
    batch = list(workspace.events.iter_events(seq))
    assert [e.type for e in batch] == ["point.scored", "point.transitioned", "point.archived"]
    assert len({e.ts for e in batch}) == 1  # one atomic batch
    assert [n.id for n in manual.negative_memory()] == [agent.id]
    assert manual.list() == []

    user = manual.add_user_point("mine")
    to_verifying(manual, user.id)
    p = manual.finish_verification(user.id, "below_bar", evidence_type="reasoning")
    assert p.status is PointStatus.BELOW_BAR and not p.negative_memory
    assert [s.id for s in manual.list()] == [user.id]


def test_finish_verification_records_everything(manual: PointService) -> None:
    p = candidate(manual)
    to_verifying(manual, p.id)
    p = manual.finish_verification(
        p.id,
        "rejected",
        evidence_type="reasoning",
        reasoning_reviews=[
            {"model": "openai:gpt", "family": "openai", "passed": False},
            {"model": "anthropic:c", "family": "anthropic", "passed": False},
        ],
        refuted_by={"key": "doi:10.1/prior", "title": "Prior art", "verified": True},
        ethics_block=None,
        reason="refuted",
        actor=Actor.agent("novelty_critic"),
    )
    assert p.status is PointStatus.REJECTED
    assert p.refuted_by is not None and p.refuted_by.key == "doi:10.1/prior"
    assert len(p.reasoning_reviews) == 2
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.novelty_refuted_by"
    assert p.history[-1].actor == Actor.agent("novelty_critic") and p.history[-1].reason == "refuted"


def test_finish_verification_validation(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    with pytest.raises(InvalidTransition):
        manual.finish_verification(p.id, "verified")  # not verifying
    to_verifying(manual, p.id)
    seq = workspace.events.last_seq
    with pytest.raises(InvalidTransition) as info:
        manual.finish_verification(p.id, "selected", scores={"E": measured(4)})
    assert info.value.reason == "invalid_outcome"
    with pytest.raises(ValidationFailed):
        manual.finish_verification(p.id, "verified", scores={"E": measured(9)})
    assert workspace.events.last_seq == seq
    done = manual.finish_verification(p.id, "verified", evidence_type="experiment", idem="job:finish")
    again = manual.finish_verification(p.id, "verified", evidence_type="experiment", idem="job:finish")
    assert done.revision == again.revision
    assert (
        manual.transition(p.id, Action.FINISH_VERIFY, outcome="verified", idem="job:finish").status
        is PointStatus.VERIFIED
    )


def test_transition_finish_verify_delegates(manual: PointService) -> None:
    p = candidate(manual)
    to_verifying(manual, p.id)
    p = manual.transition(p.id, Action.FINISH_VERIFY, outcome="below_bar", evidence_type="experiment")
    assert p.status is PointStatus.ARCHIVED and p.negative_memory


# --- edits ------------------------------------------------------------------------------------


def test_edit(manual: PointService) -> None:
    p = manual.add_user_point("idea")
    p2 = manual.edit(
        p.id,
        {"title": "Better title", "risks": ["data access"], "validation": {"kind": "reasoning"}},
        expected_revision=p.revision,
    )
    assert (
        p2.title == "Better title" and p2.risks == ["data access"] and p2.validation.kind.value == "reasoning"
    )
    assert p2.revision == p.revision + 1
    assert p2.slug == p.slug  # the directory name stays stable
    with pytest.raises(ConflictError) as info:
        manual.edit(p.id, {"title": "stale"}, expected_revision=p.revision)
    assert info.value.details["revision"] == p2.revision
    with pytest.raises(FieldNotEditable) as info:
        manual.edit(p.id, {"status": "verified", "scores": {}}, expected_revision=p2.revision)
    assert info.value.details["fields"] == ["scores", "status"]
    with pytest.raises(ValidationFailed):
        manual.edit(p.id, {"risks": "not a list"}, expected_revision=p2.revision)
    with pytest.raises(ValidationFailed):
        manual.edit(p.id, {"title": "   "}, expected_revision=p2.revision)
    same = manual.edit(p.id, {"title": "Better title"}, expected_revision=p2.revision)
    assert same.revision == p2.revision  # nothing changed, nothing written


def test_edit_after_verification_marks_stale(manual: PointService) -> None:
    p = candidate(manual)
    to_verifying(manual, p.id)
    p = manual.finish_verification(p.id, "verified", evidence_type="reasoning", upgrade_experiment="run it")
    p = manual.edit(p.id, {"title": "renamed"}, expected_revision=p.revision)
    assert not p.flags.stale
    p = manual.edit(p.id, {"hypothesis": "changed"}, expected_revision=p.revision)
    assert p.flags.stale and p.flags.stale_reasons == ["edited_after_verification"]
    rev = p.revision
    p = manual.edit(p.id, {"method": "changed too"}, expected_revision=rev)
    assert p.revision == rev + 1  # no second flag event


def test_update_fields(manual: PointService) -> None:
    p = candidate(manual)
    p = manual.update_fields(
        p.id, {"ethics_block": "human subjects", "provenance": {"traces": ["t1"]}}, idem="x"
    )
    assert p.ethics_block == "human subjects" and p.provenance.traces == ["t1"]
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.ethics_block"
    with pytest.raises(FieldNotEditable):
        manual.update_fields(p.id, {"status": "verified"})
    assert manual.update_fields(p.id, {"ethics_block": "other"}, idem="x").ethics_block == "human subjects"


# --- scores, verdicts, flags --------------------------------------------------------------------


def test_record_scores_and_legacy(manual: PointService) -> None:
    p = candidate(manual, scores=WEAK)
    judges = [
        JudgeScore(model="a:1", family="a", value=4),
        JudgeScore(model="b:1", family="b", value=5),
        JudgeScore(model="a:2", family="a", value=5),
    ]
    p = manual.record_scores(p.id, {"N": aggregate_judges(judges, ["doi:1"])})
    assert p.scores[Dimension.N].value == pytest.approx(4.666667) and p.scores[Dimension.S].value == 2
    assert p.scores[Dimension.N].evidence == ["doi:1"]
    p = manual.record_scores(p.id, {"N": panel(3)}, rubric_version="rubric-0")
    assert set(p.scores) == {Dimension.N} and p.rubric_version == "rubric-0"
    summary = manual.summary(p)
    assert summary.legacy_scores and summary.primary_score is None
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.legacy_scores"
    with pytest.raises(ValidationFailed):
        manual.record_scores(p.id, {"N": {**panel(1), "value": -1}})
    with pytest.raises(PointNotFound):
        manual.record_scores("P0404", {"N": panel(1)})


def test_record_venue_verdicts(manual: PointService) -> None:
    p = candidate(manual)
    p = manual.record_venue_verdicts(
        p.id, [{"target_id": "ccf-a", "level": "borderline", "gaps": ["ablation"]}]
    )
    assert p.venue_fit[0].level is VerdictLevel.BORDERLINE
    assert p.conclusion is not None and p.conclusion.next_step_key == "points.next_step.close_gap"
    assert p.conclusion.args == {"target": "ccf-a", "gaps": 1, "gap": "ablation"}
    rev = p.revision
    assert manual.record_venue_verdicts(p.id, []).revision == rev
    with pytest.raises(ValidationFailed):
        manual.record_venue_verdicts(p.id, [{"target_id": "x", "level": "probably"}])


def test_flags(manual: PointService) -> None:
    p = candidate(manual)
    p = manual.set_flag(p.id, "failed", True)
    assert p.flags.failed
    rev = p.revision
    assert manual.set_flag(p.id, "failed", True).revision == rev  # no-op
    p = manual.set_flag(p.id, "stale", True, "direction_changed")
    p = manual.set_flag(p.id, "stale", True, "new_literature")
    assert p.flags.stale_reasons == ["direction_changed", "new_literature"]
    p = manual.set_flag(p.id, "stale", False)
    assert not p.flags.stale and p.flags.stale_reasons == []
    with pytest.raises(InvalidFlag):
        manual.set_flag(p.id, "needs_input", True)
    with pytest.raises(InvalidFlag):
        manual.set_flag(p.id, "bogus", True)


def test_mark_stale(manual: PointService) -> None:
    a = candidate(manual, "a")
    b = candidate(manual, "b")
    manual.archive(b.id)
    assert manual.mark_stale("targets_changed") == [a.id]
    assert manual.mark_stale("targets_changed") == []
    assert manual.mark_stale("new_literature", [b.id]) == [b.id]
    assert manual.get(a.id).flags.stale_reasons == ["targets_changed"]


# --- archive / restore / purge ----------------------------------------------------------------


def test_archive_restore_purge(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    to_verifying(manual, p.id)
    p = manual.archive(p.id, "duplicate of P0002")
    assert p.status is PointStatus.ARCHIVED and p.archived_from is PointStatus.VERIFYING
    with pytest.raises(InvalidTransition):
        manual.archive(p.id)
    p = manual.transition(p.id, Action.RESTORE)
    assert p.status is PointStatus.QUEUED  # verification was interrupted
    with pytest.raises(InvalidTransition):
        manual.purge(p.id)
    write_views(workspace, p.id)
    directory = workspace.paths.points / p.views_dirname()
    assert (directory / "point.md").exists()
    manual.transition(p.id, Action.ARCHIVE, negative_memory=True)
    gone = manual.purge(p.id, idem="purge-1")
    assert gone is not None and gone.id == p.id
    assert not manual.exists(p.id) and not directory.exists()
    assert manual.purge(p.id, idem="purge-1") is None
    with pytest.raises(PointNotFound):
        manual.get(p.id)


def test_archive_again_amends(manual: PointService, workspace: Workspace) -> None:
    """The user can add a reason or a block to an archived point without restoring it."""
    p = manual.add_user_point("idea")
    manual.archive(p.id, actor=Actor.user("cli"))
    for nothing in (None, "   "):
        with pytest.raises(InvalidTransition) as refused:
            manual.archive(p.id, nothing)
        assert refused.value.reason == "already_archived"

    named = manual.archive(p.id, " only a benchmark table ", actor=Actor.user("web"))
    assert named.archive_reason == "only a benchmark table" and not named.negative_memory
    blocked = manual.archive(p.id, negative_memory=True)
    assert blocked.archive_reason == "only a benchmark table" and blocked.negative_memory
    assert blocked.conclusion is not None and blocked.conclusion.next_step_key == "points.next_step.none"
    again = manual.archive(p.id, "too small a step")  # a new reason does not lift the block
    assert again.archive_reason == "too small a step" and again.negative_memory
    assert again.status is PointStatus.ARCHIVED and again.archived_from is PointStatus.UNVERIFIED
    assert [(h.from_, h.reason) for h in again.history[-2:]] == [
        (PointStatus.ARCHIVED, "only a benchmark table"),
        (PointStatus.ARCHIVED, "too small a step"),
    ]
    last = events_of(workspace, "point.archived")[-1]
    assert (last.data["from"], last.data["action"]) == ("archived", "archive")

    seq = workspace.events.last_seq
    assert manual.archive(p.id, "too small a step", negative_memory=True).revision == again.revision
    assert manual.archive(p.id, "too small a step").revision == again.revision
    assert workspace.events.last_seq == seq  # nothing new to say, nothing written
    with pytest.raises(ConflictError):
        manual.archive(p.id, "other", expected_revision=again.revision - 1)
    for actor in (Actor.agent("explorer"), Actor.system("points")):
        with pytest.raises(InvalidTransition):
            manual.archive(p.id, "other", negative_memory=True, actor=actor)

    restored = manual.restore(p.id)
    assert restored.status is PointStatus.UNVERIFIED
    assert restored.archive_reason is None and not restored.negative_memory
    assert manual.negative_memory() == []


def test_archive_reason_can_be_removed(manual: PointService) -> None:
    """A sentence typed by mistake goes away with an empty one; the block and Orange's codes stay."""
    mine, aged = candidate(manual, "mine"), candidate(manual, "aged")
    manual.archive(mine.id, "wrong window", negative_memory=True)
    removed = manual.archive(mine.id, " ")
    assert removed.archive_reason is None and removed.negative_memory
    assert archive_reason_entry(removed) is None
    manual.transition(aged.id, Action.AGE_OUT)
    with pytest.raises(InvalidTransition):
        manual.archive(aged.id, "")
    assert manual.archive(aged.id, "", negative_memory=True).archive_reason == "aged_out"
    assert manual.archive(aged.id, "not for me").archive_reason == "not for me"
    assert manual.archive(aged.id, "").archive_reason is None


@pytest.mark.parametrize("code", ["aged_out", "below_bar", "novelty_low,feasibility_low"])
def test_never_again_for_a_point_orange_archived(manual: PointService, workspace: Workspace, code: str) -> None:
    """Orange had set the block already, so the user's "never suggest again" changed nothing: no event, and
    neither the place in the prompt nor the wording check that only the user's own blocks get."""
    p = candidate(manual, "pool-based active learning")
    if code == "aged_out":
        manual.transition(p.id, Action.AGE_OUT)
    elif code == "below_bar":
        to_verifying(manual, p.id)
        manual.finish_verification(p.id, "below_bar", evidence_type="experiment", scores={"E": measured(3)})
    else:
        manual.archive(p.id, code, negative_memory=True, actor=Actor.agent("explorer"))
    before = manual.get(p.id)
    assert (before.status, before.archive_reason, before.negative_memory) == (PointStatus.ARCHIVED, code, True)
    assert [(i.by_user, i.reason) for i in manual.negative_memory()] == [(False, code)]
    assert not done_by_user(last_archiving(before)) and not done_by_user(archive_reason_entry(before))

    after = manual.archive(p.id, negative_memory=True, actor=Actor.user("cli"))
    seq = workspace.events.last_seq
    assert after.revision == before.revision + 1 and events_of(workspace)[-1].type == "point.archived"
    assert after.archived_from is before.archived_from
    assert [(i.by_user, i.reason, i.at_seq) for i in manual.negative_memory()] == [(True, None, seq)]
    # Orange's code stays the reason, and it is still a code and not something the user typed
    assert after.archive_reason == code and done_by_user(last_archiving(after))
    assert archive_reason_entry(after) == archive_reason_entry(before) is not None
    manual.archive(p.id, negative_memory=True)
    assert workspace.events.last_seq == seq  # said once is enough

    typed = manual.archive(p.id, "not my direction")
    assert done_by_user(archive_reason_entry(typed)) and typed.negative_memory


def test_age_candidates(manual: PointService, workspace: Workspace) -> None:
    assert workspace.config.explore.candidate_max_unselected_rounds == 3
    a, b, c, d = (candidate(manual, t) for t in "abcd")
    manual.pin(d.id)
    manual.transition(c.id, Action.ENQUEUE)
    assert manual.age_candidates([b.id], idem="round-1") == []
    assert manual.age_candidates([b.id], idem="round-1") == []  # replay: no change
    assert manual.get(a.id).rounds_unselected == 1
    assert manual.get(b.id).rounds_unselected == 0
    assert manual.get(d.id).rounds_unselected == 0  # pinned candidates do not age
    assert manual.age_candidates([b.id]) == []
    archived = manual.age_candidates([], idem="round-3")
    assert archived == [a.id]
    p = manual.get(a.id)
    assert p.status is PointStatus.ARCHIVED and p.negative_memory and p.archive_reason == "aged_out"
    assert p.history[-1].action == "age_out" and p.rounds_unselected == 3
    assert manual.age_candidates([], idem="round-3") == []
    assert manual.get(b.id).rounds_unselected == 1
    restored = manual.restore(a.id)
    assert restored.status is PointStatus.CANDIDATE and restored.rounds_unselected == 0
    configure(workspace, {"explore": {"candidate_max_unselected_rounds": 1}})
    assert sorted(manual.age_candidates([])) == sorted([a.id, b.id])


def test_age_out_via_transition(manual: PointService) -> None:
    p = candidate(manual)
    p = manual.transition(p.id, Action.AGE_OUT)
    assert p.status is PointStatus.ARCHIVED and p.negative_memory


# --- lists and scheduling ---------------------------------------------------------------------


def test_list_filters_and_sorting(manual: PointService, workspace: Workspace) -> None:
    clock = datetime(2026, 11, 27, 12, tzinfo=UTC)
    with frozen_clock(clock) as fc:
        weak = candidate(manual, "weak", scores=WEAK)
        fc.advance(1)
        strong = candidate(manual, "strong")
        fc.advance(1)
        user = manual.add_user_point("user idea")
        fc.advance(1)
        legacy = candidate(manual, "legacy")
        manual.record_scores(legacy.id, {"N": panel(5)}, rubric_version="rubric-0")
        fc.advance(1)
        gone = candidate(manual, "gone")
        manual.archive(gone.id)
        fc.advance(1)
        manual.edit(weak.id, {"motivation": "m"}, expected_revision=manual.get(weak.id).revision)

    assert [s.id for s in manual.list()] == [strong.id, weak.id, user.id, legacy.id]
    assert [s.id for s in manual.list(sort="created")] == [weak.id, strong.id, user.id, legacy.id]
    assert next(s.id for s in manual.list(sort="updated")) == weak.id
    assert gone.id in [s.id for s in manual.list(include_archived=True)]
    assert [s.id for s in manual.list(status="archived")] == [gone.id]
    assert [s.id for s in manual.list(status=["unverified", "archived"], sort="created")] == [
        user.id,
        gone.id,
    ]
    assert [s.id for s in manual.list(origin="user")] == [user.id]
    manual.pin(legacy.id)
    assert next(s.id for s in manual.list()) == legacy.id
    with pytest.raises(ValidationFailed):
        manual.list(sort="nope")  # type: ignore[arg-type]
    row = next(s for s in manual.list() if s.id == strong.id)
    assert row.primary_score == pytest.approx(80.0) and row.conclusion is Conclusion.RECOMMEND
    assert row.origin is Origin.AGENT and row.title == "strong"


def test_summary_best_target_and_cost(manual: PointService, workspace: Workspace) -> None:
    configure(
        workspace,
        {
            "venues": {
                "targets": [
                    {"id": "ccf-c", "priority": "fallback"},
                    {"id": "ccf-a", "priority": "primary"},
                    {"id": "ccf-b", "priority": "secondary"},
                ]
            }
        },
    )
    p = candidate(manual)
    manual.record_venue_verdicts(
        p.id,
        [
            {"target_id": "ccf-a", "level": "below"},
            {"target_id": "ccf-b", "level": "borderline"},
            {"target_id": "ccf-c", "level": "borderline"},
        ],
    )
    workspace.commit(
        NewEvent(
            type="budget.charged",
            actor=Actor.system("budget"),
            subject=None,
            data={"cost_usd": 0.42, "point_id": p.id, "role": "explorer", "model": "test:model"},
        )
    )
    s = manual.summary(manual.get(p.id))
    assert s.primary_target == "ccf-a"
    assert (s.best_target, s.best_level) == ("ccf-b", VerdictLevel.BORDERLINE)
    assert s.cost_usd == pytest.approx(0.42)
    configure(workspace, {"venues": {"save_threshold": "meets"}})
    assert manual.summary(manual.get(p.id)).best_target is None


def test_profiles_per_target(workspace: Workspace) -> None:
    configure(
        workspace, {"venues": {"targets": [{"id": "neurips"}, {"id": "ccf-c", "priority": "fallback"}]}}
    )
    profiles = {"neurips": "top", "ccf-c": "entry"}
    svc = PointService(workspace, profile_for=lambda tid: profiles.get(tid, "unknown"))
    p = candidate(
        svc,
        scores={"N": panel(5), "S": panel(4), "F": panel(2), "V": panel(2), "C": panel(4)},
    )
    comps = svc.composites(p)
    assert set(comps) == {"neurips", "ccf-c"}
    assert comps["neurips"] > comps["ccf-c"]
    assert svc.primary_score(p) == comps["neurips"]
    assert svc.composite_for(p, "elsewhere") == svc.composite_for(p, None)  # unknown profile → standard


def test_refresh_conclusions(manual: PointService, workspace: Workspace) -> None:
    p = candidate(manual)
    manual.record_venue_verdicts(
        p.id, [{"target_id": "a", "level": "meets"}, {"target_id": "b", "level": "meets"}]
    )
    assert manual.refresh_conclusions() == []
    svc = PointService(workspace, profile_for=lambda _t: "entry")
    configure(workspace, {"venues": {"targets": [{"id": "b"}]}})
    changed = svc.refresh_conclusions()
    assert changed == [p.id]
    assert svc.get(p.id).conclusion.args["target"] == "b"
    assert events_of(workspace, "point.concluded")[-1].subject == p.id


def test_scheduling_priority(manual: PointService, workspace: Workspace) -> None:
    agent_hi = candidate(manual, "agent hi")
    agent_lo = candidate(manual, "agent lo", scores=WEAK)
    user = manual.add_user_point("user")
    blocked = candidate(manual, "blocked")
    for pid in (agent_lo.id, agent_hi.id, blocked.id):
        manual.transition(pid, Action.ENQUEUE)
    manual.transition(user.id, Action.REQUEST_VERIFY)
    workspace.commit(
        NewEvent(
            type="question.created",
            actor=Actor.agent("x"),
            subject="Q0001",
            data={
                "display_id": "Q0001",
                "blocking": True,
                "point_id": blocked.id,
                "text": "Blocked?",
                "why": "",
                "options": [],
                "category": "other",
                "asked_by": "x",
                "ask_policy": "balanced",
            },
        )
    )
    assert [p.id for p in manual.verification_queue()] == [user.id, agent_hi.id, agent_lo.id]
    manual.pin(agent_lo.id)
    assert [p.id for p in manual.verification_queue()] == [agent_lo.id, user.id, agent_hi.id]
    selected = manual.get(agent_hi.id).model_copy(update={"status": PointStatus.SELECTED})
    assert manual.priority_key(selected)[1] == 0
    assert manual.priority_key(manual.get(user.id))[1] == 1
    assert manual.priority_key(manual.get(agent_hi.id))[1] == 2


def test_negative_memory(manual: PointService) -> None:
    a = candidate(manual, "a")
    manual.archive(a.id, "dup", negative_memory=True)
    b = candidate(manual, "b")
    manual.archive(b.id, "not interesting")
    c = candidate(manual, "c")
    to_verifying(manual, c.id)
    manual.finish_verification(c.id, "rejected", evidence_type="experiment", scores={"E": measured(0)})
    items = manual.negative_memory()
    assert [(i.id, i.title, i.hypothesis, i.reason) for i in items] == [(a.id, "a", "h", None)]
    with_rejected = manual.negative_memory(include_rejected=True)
    assert [i.id for i in with_rejected] == [a.id, c.id]
    assert with_rejected[1].reason == "evidence_refuted" and with_rejected[1].status is PointStatus.REJECTED


def test_negative_memory_says_what_the_user_archived(manual: PointService) -> None:
    mine = candidate(manual, "mine")
    aged = candidate(manual, "aged")
    failed = candidate(manual, "failed")
    manual.archive(aged.id, "novelty_low", negative_memory=True, actor=Actor.agent("explorer"))
    manual.archive(mine.id, "my own words", negative_memory=True)
    to_verifying(manual, failed.id)
    manual.finish_verification(failed.id, "rejected", evidence_type="experiment", scores={"E": measured(0)})

    def view() -> dict[str, tuple[bool, str | None]]:
        items = manual.negative_memory(include_rejected=True)
        return {i.title: (i.by_user, i.reason) for i in items}

    # what the user typed is not among the codes
    assert view() == {"mine": (True, None), "aged": (False, "novelty_low"), "failed": (False, "evidence_refuted")}
    seqs = {i.title: i.at_seq for i in manual.negative_memory(include_rejected=True)}
    assert seqs["mine"] > seqs["aged"] > 0 == seqs["failed"]
    # archived by the user: a rejected point keeps the code of its failure
    manual.archive(failed.id, "I agree")
    manual.archive(aged.id, "not for me")
    assert view() == {"mine": (True, None), "aged": (True, None), "failed": (True, "evidence_refuted")}


def test_get_returns_copies(manual: PointService) -> None:
    p = candidate(manual)
    copy = manual.get(p.id)
    copy.title = "mutated"
    copy.flags.open_blocking_questions.add("Q9")
    assert manual.get(p.id).title == p.title
    assert not manual.get(p.id).flags.needs_input


def test_dequeue_with_queued_from_restores_status_stale_and_conclusion(
    manual: PointService, workspace: Workspace
) -> None:
    from orange_core.points.events import project_point

    p = candidate(manual)
    to_verifying(manual, p.id)
    manual.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type="reasoning",
        verdicts=[{"target_id": "ccf-a", "level": "meets"}],
        upgrade_experiment="3-seed subset run",
    )
    manual.set_flag(p.id, "stale", True, "direction_changed")
    manual.set_flag(p.id, "stale", True, "point_edited")
    before = manual.get(p.id)
    assert before.status is PointStatus.VERIFIED
    assert before.flags.stale and before.flags.stale_reasons == ["direction_changed", "point_edited"]

    seq_before_queue = workspace.events.last_seq
    queued = manual.request_verification(p.id, actor=Actor.system("verify"), reason="verify_job", idem="J1:a0:v0:request")
    assert queued.status is PointStatus.QUEUED and not queued.flags.stale and queued.flags.stale_reasons == []

    # project_point reconstructs the exact stale reasons right before queuing (also works on old logs)
    replayed = project_point(workspace.events.effective_events(0), p.id, before_seq=seq_before_queue + 1)
    assert replayed is not None
    assert replayed.status is PointStatus.VERIFIED
    assert replayed.flags.stale and replayed.flags.stale_reasons == ["direction_changed", "point_edited"]

    restored = manual.transition(
        p.id,
        Action.DEQUEUE,
        actor=Actor.system("verify"),
        reason="verify_cancelled",
        idem="J1:cancel_dequeue:" + p.id,
        queued_from=PointStatus.VERIFIED,
        restore_stale=True,
        stale_reasons=replayed.flags.stale_reasons,
    )
    assert restored is not None
    assert restored.status is PointStatus.VERIFIED
    assert restored.flags.stale and restored.flags.stale_reasons == ["direction_changed", "point_edited"]
    assert restored.scores == before.scores
    assert restored.venue_fit == before.venue_fit
    assert restored.conclusion == before.conclusion
    assert restored.history[-1].action == "dequeue" and restored.history[-1].reason == "verify_cancelled"

    # Idempotency: replaying the same dequeue writes nothing twice
    seq_after = workspace.events.last_seq
    again = manual.transition(
        p.id,
        Action.DEQUEUE,
        actor=Actor.system("verify"),
        reason="verify_cancelled",
        idem="J1:cancel_dequeue:" + p.id,
        queued_from=PointStatus.VERIFIED,
        restore_stale=True,
        stale_reasons=replayed.flags.stale_reasons,
    )
    assert again is not None and workspace.events.last_seq == seq_after


def test_point_summary_exposes_revision_pending(manual: PointService) -> None:
    from datetime import UTC, datetime

    p = candidate(manual)
    to_verifying(manual, p.id)
    manual.finish_verification(p.id, PointStatus.REJECTED, evidence_type="reasoning")
    assert manual.summary(manual.get(p.id)).revision_pending is False

    manual.update_fields(
        p.id,
        {
            "title": "Revised title",
            "revisions": [
                {
                    "previous": {"title": p.title},
                    "reviews": [],
                    "changes": [{"objection": "flaw", "response": "fixed"}],
                    "model": "demo:m",
                    "ts": datetime(2026, 12, 28, tzinfo=UTC).isoformat(),
                }
            ],
        },
        actor=Actor.agent("explorer"),
    )
    assert manual.summary(manual.get(p.id)).revision_pending is True
    assert manual.list()[0].revision_pending is True

    # Next verification completes -> revision_pending clears
    manual.transition(p.id, Action.RECHECK)
    manual.transition(p.id, Action.START_VERIFY)
    manual.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type="reasoning",
        verdicts=[{"target_id": "ccf-a", "level": "meets"}],
        upgrade_experiment="3-seed run",
    )
    assert manual.summary(manual.get(p.id)).revision_pending is False


def test_fix_lifecycle_and_legacy_recheck(manual: PointService, workspace: Workspace) -> None:
    pid = candidate(manual).id
    with pytest.raises(FixRefused) as exc:
        manual.mark_fix(pid, "D1", True)
    assert exc.value.details["reason"] == "no_check" and exc.value.http_status == 409
    reviews = [{"model": f"x:{f}", "family": f, "passed": True} for f in "ab"]
    fix = {"id": "D1", "severity": "fixable", "kind": "control", "statement": "Add control",
           "raised_by": ["a"], "state": "todo"}
    to_verifying(manual, pid)
    p = manual.finish_verification(
        pid, "verified", evidence_type="reasoning", reasoning_reviews=reviews,
        reasoning_check={"rule": "defects-1", "outcome": "passed", "defects": [fix]},
        upgrade_experiment="Test the matched control",
    )
    patch = events_of(workspace, "point.updated")[-1].data["patch"]
    assert {"reasoning_check", "reasoning_reviews"} <= patch.keys()
    assert manual.summary(p).open_fixes == 1 and not manual.summary(p).earlier_review_rule
    assert manual.check_revisable(pid).id == pid
    with pytest.raises(FixRefused) as exc:
        manual.mark_fix(pid, "D2", True)
    assert exc.value.details["reason"] == "no_such_item"
    with pytest.raises(ConflictError):
        manual.mark_fix(pid, "D1", True, expected_revision=p.revision - 1)
    ticked = manual.mark_fix(pid, "D1", True, expected_revision=p.revision, idem="tick")
    seq = workspace.events.last_seq
    assert ticked.revision == p.revision + 1 and ticked.status == p.status
    assert ticked.scores == p.scores and ticked.conclusion == p.conclusion
    assert manual.summary(ticked).open_fixes == 0
    assert manual.mark_fix(pid, "D1", True) == ticked
    assert workspace.events.last_seq == seq
    with pytest.raises(PointReviseRefused) as exc:
        manual.request_verification(pid, revise=True)
    assert exc.value.reason == "wrong_status"
    reopened = manual.mark_fix(pid, "D1", False, actor=Actor.user("test"))
    assert manual.mark_fix(pid, "D1", True, idem="tick") == reopened
    assert [e.data["done"] for e in events_of(workspace, "point.fix_marked")] == [True, False]
    assert manual.request_verification(pid, revise=True).status == PointStatus.QUEUED
    with pytest.raises(FixRefused) as exc:  # queued: the list is about to be replaced
        manual.mark_fix(pid, "D1", True)
    assert exc.value.details["reason"] == "busy"
    to_verifying(manual, pid)
    with pytest.raises(FixRefused) as exc:
        manual.mark_fix(pid, "D1", True)
    assert exc.value.details["reason"] == "busy"
    older = manual.finish_verification(pid, "verified", evidence_type="reasoning", reasoning_reviews=reviews)
    assert older.reasoning_check is None
    assert manual.summary(older).open_fixes is None and manual.summary(older).earlier_review_rule
    assert not older.flags.stale
    assert manual.request_verification(pid).status == PointStatus.QUEUED


def test_edits_after_a_check_under_the_earlier_rule(manual: PointService) -> None:
    """Without the text of the check only the flags tell, as before."""
    pid = candidate(manual).id
    to_verifying(manual, pid)
    p = manual.finish_verification(
        pid, "verified", evidence_type="reasoning", upgrade_experiment="Plan",
        reasoning_reviews=[{"model": f"x:{f}", "family": f, "passed": True} for f in "ab"],
    )
    before = p.hypothesis
    for patch, outdated in (({"claimed_delta": "Another contribution"}, False), ({"hypothesis": "Another"}, True),
                            ({"hypothesis": before}, True)):
        p = manual.edit(pid, patch, expected_revision=p.revision)
        assert manual.summary(p).check_outdated == outdated and manual.summary(p).earlier_review_rule


@pytest.mark.parametrize("state", ["fatal", "undecided"])
def test_open_claims_cannot_be_ticked(manual: PointService, state: str) -> None:
    pid = candidate(manual).id
    manual.update_fields(pid, {"reasoning_check": {
        "rule": "defects-1", "outcome": "failed" if state == "fatal" else "undecided",
        "defects": [{"id": "D1", "kind": "other", "severity": "fatal", "statement": "Fault",
                     "state": state, "raised_by": ["a"]}],
    }})
    with pytest.raises(FixRefused) as exc:
        manual.mark_fix(pid, "D1", True)
    assert exc.value.details["reason"] == "not_a_fix"


@pytest.mark.parametrize("status", ["verified", "below_bar", "rejected"])
def test_legacy_recheck_without_edit(manual: PointService, workspace: Workspace, status: str) -> None:
    pid = candidate(manual).id
    to_verifying(manual, pid)
    point = manual.finish_verification(
        pid, status, evidence_type="reasoning", upgrade_experiment="Plan",
        reasoning_reviews=[{"model": f"x:{f}", "family": f, "passed": status != "rejected"} for f in "ab"],
        archive_below_bar=False,
    )
    assert "reasoning_check" not in events_of(workspace, "point.updated")[-1].data["patch"]
    assert manual.summary(point).earlier_review_rule and not point.flags.stale
    for archived in (PointStatus.ARCHIVED, PointStatus.QUEUED, PointStatus.VERIFYING):
        assert not manual.summary(point.model_copy(update={"status": archived})).earlier_review_rule
    assert not manual.summary(point.model_copy(update={"evidence_type": EvidenceType.EXPERIMENT})).earlier_review_rule
    assert manual.request_verification(pid).status == PointStatus.QUEUED
