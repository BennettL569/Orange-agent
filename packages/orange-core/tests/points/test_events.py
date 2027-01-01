"""The ``points`` projection slice: reducers, cross-module events, entity rows, replay."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.events import Actor, NewEvent, registered_slices
from orange_core.events.registry_modules import SLICE_MODULES
from orange_core.points.events import EVENT_TYPES, PointsState, simulate
from orange_core.points.model import (
    EvidenceArm,
    EvidenceRun,
    EvidenceValue,
    ExperimentEvidence,
    ResearchPoint,
)
from orange_core.points.scoring import build_conclusion
from orange_core.points.states import PointStatus, Stage
from orange_core.shared_types import Conclusion, Dimension, EvidenceType, Origin, RigorItem, VerdictLevel
from orange_core.workspace import Workspace, open_workspace

USER = Actor.user()
AGENT = Actor.agent("explorer")
SYSTEM = Actor.system("test")


def card(**extra: Any) -> dict[str, Any]:
    base = {"origin": "agent", "status": "candidate", "title": "Sparse attention", "slug": "sparse-attention"}
    base.update(extra)
    return base


def create(ws: Workspace, pid: str = "P0001", **extra: Any) -> ResearchPoint:
    ws.commit(
        NewEvent(
            type="point.created", actor=AGENT, subject=pid, data={"display_id": pid, "point": card(**extra)}
        )
    )
    return ws.state.points.get(pid)


def emit(
    ws: Workspace, type_: str, subject: str | None, data: dict[str, Any] | None = None, actor: Actor = SYSTEM
) -> None:
    ws.commit(NewEvent(type=type_, actor=actor, subject=subject, data=data or {}))


@pytest.fixture(autouse=True)
def _no_strict_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    # These are reducer / projection tests driven by synthetic minimal payloads (including deliberately
    # malformed ones); the payload contract is covered by tests/foundation/test_event_payloads.py.
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)


def test_slice_is_registered_and_listed() -> None:
    assert "points" in registered_slices()
    assert "orange_core.points.events" in SLICE_MODULES
    assert len(EVENT_TYPES) == len(set(EVENT_TYPES)) == 19
    assert "point.fix_marked" in EVENT_TYPES


def test_created(workspace: Workspace) -> None:
    ts = datetime(2026, 11, 27, 12, tzinfo=UTC)
    with frozen_clock(ts):
        p = create(workspace, scores={"N": {"value": 3}}, rubric_version="rubric-1")
    assert isinstance(workspace.state.points, PointsState)
    assert p.id == "P0001" and p.status is PointStatus.CANDIDATE and p.origin is Origin.AGENT
    assert p.revision == 1 and p.created_at == ts == p.updated_at
    assert p.scores[Dimension.N].value == 3
    assert [(h.from_, h.to, h.action) for h in p.history] == [(None, PointStatus.CANDIDATE, "create")]
    assert p.history[0].actor == AGENT
    # display-id counter follows point.created
    assert workspace.state.counters["P"] == 1
    # a duplicate creation is ignored
    create(workspace, title="other")
    assert workspace.state.points.get("P0001").title == "Sparse attention"


def test_updated_patch_only_patchable_fields(workspace: Workspace) -> None:
    create(workspace)
    emit(
        workspace,
        "point.updated",
        "P0001",
        {
            "patch": {
                "title": "New",
                "hypothesis": "H",
                "status": "verified",
                "revision": 99,
                "id": "X",
                "risks": ["r"],
            }
        },
    )
    p = workspace.state.points.get("P0001")
    assert (p.title, p.hypothesis, p.risks) == ("New", "H", ["r"])
    assert p.status is PointStatus.CANDIDATE and p.id == "P0001"
    assert p.revision == 2


def test_transitioned_and_history(workspace: Workspace) -> None:
    create(workspace, status="verified", origin="user")
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "select", "from": "verified", "to": "selected", "primary_venue": "ccf-a", "reason": "go"},
        USER,
    )
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "start_work", "from": "selected", "to": "in_progress", "stage": "planning"},
    )
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "advance_stage", "from": "in_progress", "to": "in_progress", "stage": "writing"},
    )
    p = workspace.state.points.get("P0001")
    assert p.status is PointStatus.IN_PROGRESS and p.stage is Stage.WRITING
    assert p.primary_venue == "ccf-a"
    assert [h.action for h in p.history] == ["create", "select", "start_work", "advance_stage"]
    assert p.history[1].reason == "go" and p.history[1].actor == USER
    assert p.history[3].stage is Stage.WRITING and p.history[3].seq is not None
    assert p.revision == 4
    # complete keeps the last stage
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "complete", "from": "in_progress", "to": "completed"},
    )
    assert workspace.state.points.get("P0001").stage is Stage.WRITING
    dumped = p.history[1].model_dump(mode="json")
    assert dumped["from"] == "verified" and dumped["to"] == "selected"


def test_transitioned_sets_evidence_type_and_resets_rounds(workspace: Workspace) -> None:
    create(workspace, status="verifying", rounds_unselected=2)
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "finish_verify", "from": "verifying", "to": "verified", "evidence_type": "reasoning"},
    )
    p = workspace.state.points.get("P0001")
    assert p.evidence_type.value == "reasoning"
    emit(workspace, "point.transitioned", "P0002", {"action": "x", "to": "queued"})  # unknown point: ignored
    create(workspace, "P0003", rounds_unselected=2)
    emit(workspace, "point.transitioned", "P0003", {"action": "enqueue", "from": "candidate", "to": "queued"})
    assert workspace.state.points.get("P0003").rounds_unselected == 0
    emit(workspace, "point.transitioned", "P0003", {"action": "?", "to": "not-a-status"})  # tolerated
    assert workspace.state.points.get("P0003").status is PointStatus.QUEUED


def test_scored_merges_and_replaces_on_new_rubric(workspace: Workspace) -> None:
    create(workspace)
    emit(
        workspace,
        "point.scored",
        "P0001",
        {"scores": {"N": {"value": 3}, "S": {"value": 2}}, "rubric_version": "rubric-1"},
    )
    emit(
        workspace,
        "point.scored",
        "P0001",
        {
            "scores": {"E": {"value": 4}},
            "rubric_version": "rubric-1",
            "rigor": {"no_leakage": True, "fair_baseline": None},
        },
    )
    p = workspace.state.points.get("P0001")
    assert set(p.scores) == {Dimension.N, Dimension.S, Dimension.E}
    assert p.rigor == {RigorItem.NO_LEAKAGE: True, RigorItem.FAIR_BASELINE: None}
    emit(workspace, "point.scored", "P0001", {"scores": {"N": {"value": 5}}, "rubric_version": "rubric-2"})
    p = workspace.state.points.get("P0001")
    assert set(p.scores) == {Dimension.N} and p.rubric_version == "rubric-2"
    assert p.revision == 4


def test_venue_assessed_merges_by_target(workspace: Workspace) -> None:
    create(workspace)
    emit(
        workspace,
        "point.venue_assessed",
        "P0001",
        {"verdicts": [{"target_id": "a", "level": "below"}, {"target_id": "b", "level": "meets"}]},
    )
    emit(
        workspace,
        "point.venue_assessed",
        "P0001",
        {"verdicts": [{"target_id": "a", "level": "borderline"}, {"target_id": "c", "level": "below"}]},
    )
    p = workspace.state.points.get("P0001")
    assert [(v.target_id, v.level) for v in p.venue_fit] == [
        ("a", VerdictLevel.BORDERLINE),
        ("b", VerdictLevel.MEETS),
        ("c", VerdictLevel.BELOW),
    ]


def test_flags(workspace: Workspace) -> None:
    create(workspace)
    emit(workspace, "point.flagged", "P0001", {"flag": "paused", "value": True})
    emit(workspace, "point.flagged", "P0001", {"flag": "failed", "value": True})
    emit(workspace, "point.flagged", "P0001", {"flag": "stale", "value": True, "reason": "direction_changed"})
    emit(workspace, "point.flagged", "P0001", {"flag": "stale", "value": True, "reason": "direction_changed"})
    emit(workspace, "point.flagged", "P0001", {"flag": "stale", "value": True, "reason": "new_literature"})
    emit(workspace, "point.flagged", "P0001", {"flag": "needs_input", "value": True})  # derived: ignored
    f = workspace.state.points.get("P0001").flags
    assert (f.paused, f.failed, f.stale, f.needs_input) == (True, True, True, False)
    assert f.stale_reasons == ["direction_changed", "new_literature"]
    emit(workspace, "point.flagged", "P0001", {"flag": "stale", "value": False})
    emit(workspace, "point.flagged", "P0001", {"flag": "paused", "value": False})
    f = workspace.state.points.get("P0001").flags
    assert (f.paused, f.stale, f.stale_reasons) == (False, False, [])


def test_pin_archive_restore_purge(workspace: Workspace) -> None:
    create(workspace, status="queued")
    emit(workspace, "point.pinned", "P0001")
    assert workspace.state.points.get("P0001").pinned
    emit(workspace, "point.unpinned", "P0001")
    assert not workspace.state.points.get("P0001").pinned
    emit(
        workspace,
        "point.archived",
        "P0001",
        {"action": "archive", "from": "queued", "reason": "dup", "negative_memory": True},
    )
    p = workspace.state.points.get("P0001")
    assert (p.status, p.archived_from, p.archive_reason, p.negative_memory) == (
        PointStatus.ARCHIVED,
        PointStatus.QUEUED,
        "dup",
        True,
    )
    emit(workspace, "point.restored", "P0001", {"from": "archived", "to": "queued"})
    p = workspace.state.points.get("P0001")
    assert (p.status, p.archived_from, p.archive_reason, p.negative_memory) == (
        PointStatus.QUEUED,
        None,
        None,
        False,
    )
    assert [h.action for h in p.history] == ["create", "archive", "restore"]
    emit(workspace, "point.archived", "P0001", {"action": "archive", "from": "queued"})
    emit(
        workspace, "question.created", "Q0001", {"display_id": "Q0001", "blocking": True, "point_id": "P0001"}
    )
    emit(workspace, "point.purged", "P0001")
    assert "P0001" not in workspace.state.points
    assert "P0001" in workspace.state.points.purged
    assert workspace.state.points.question_owner == {}
    # later events about the purged id are ignored, a re-creation too
    emit(workspace, "point.updated", "P0001", {"patch": {"title": "x"}})
    create(workspace)
    assert "P0001" not in workspace.state.points
    assert [r["id"] for r in workspace.query_entities("point")] == []


def test_archived_twice_keeps_first_origin_status(workspace: Workspace) -> None:
    create(workspace, status="verified")
    emit(workspace, "point.archived", "P0001", {"action": "archive", "from": "verified"})
    emit(workspace, "point.archived", "P0001", {"action": "archive", "from": "archived"})
    assert workspace.state.points.get("P0001").archived_from is PointStatus.VERIFIED


def test_concluded_and_aged(workspace: Workspace) -> None:
    create(workspace)
    conclusion = {
        "value": "recommend",
        "reason_key": "points.reason.high_score",
        "next_step_key": "points.next_step.verify",
        "args": {"score": 70},
    }
    emit(workspace, "point.concluded", "P0001", {"conclusion": conclusion})
    p = workspace.state.points.get("P0001")
    assert p.conclusion is not None and p.conclusion.args == {"score": 70}
    emit(workspace, "point.concluded", "P0001", {"conclusion": None})
    assert workspace.state.points.get("P0001").conclusion is None
    emit(workspace, "point.aged", "P0001", {"rounds_unselected": 2})
    assert workspace.state.points.get("P0001").rounds_unselected == 2
    # any point.* event may carry a conclusion
    emit(workspace, "point.pinned", "P0001", {"conclusion": conclusion})
    assert workspace.state.points.get("P0001").conclusion.value.value == "recommend"


# --- cross-module ---------------------------------------------------------------------------


def test_blocking_questions_drive_needs_input(workspace: Workspace) -> None:
    create(workspace)
    create(workspace, "P0002")
    rev = workspace.state.points.get("P0001").revision
    emit(
        workspace,
        "question.created",
        "Q0001",
        {"display_id": "Q0001", "blocking": True, "point_id": "P0001", "category": "metric"},
    )
    emit(
        workspace, "question.created", "Q0002", {"display_id": "Q0002", "blocking": True, "point_id": "P0001"}
    )
    emit(
        workspace,
        "question.created",
        "Q0003",
        {"display_id": "Q0003", "blocking": False, "point_id": "P0001"},
    )
    emit(workspace, "question.created", "Q0004", {"display_id": "Q0004", "blocking": True, "point_id": None})
    emit(
        workspace, "question.created", "Q0005", {"display_id": "Q0005", "blocking": True, "point_id": "P0009"}
    )
    p = workspace.state.points.get("P0001")
    assert p.flags.needs_input and p.flags.open_blocking_questions == {"Q0001", "Q0002"}
    assert p.revision == rev  # bookkeeping does not bump the revision
    assert not workspace.state.points.get("P0002").flags.needs_input
    emit(workspace, "question.answered", "Q0001", {"answer": "F1"})
    assert workspace.state.points.get("P0001").flags.needs_input
    emit(workspace, "question.cancelled", "Q0002")
    emit(workspace, "question.answered", "Q0003", {"answer": "x"})  # non-blocking: nothing to do
    emit(workspace, "question.answered", "Q0099", {"answer": "x"})
    p = workspace.state.points.get("P0001")
    assert not p.flags.needs_input and p.flags.open_blocking_questions == set()
    assert p.model_dump(mode="json")["flags"]["needs_input"] is False
    assert workspace.state.counters.get("Q") == 5


def test_budget_charges_accumulate(workspace: Workspace) -> None:
    create(workspace)
    for cost in (0.25, 0.5, None, "x", True):
        emit(workspace, "budget.charged", "J0001", {"cost_usd": cost, "point_id": "P0001", "job_id": "J0001"})
    emit(workspace, "budget.charged", None, {"cost_usd": 3.0, "point_id": None})
    emit(workspace, "budget.charged", None, {"cost_usd": 3.0, "point_id": "P0404"})
    p = workspace.state.points.get("P0001")
    assert p.cost_usd == pytest.approx(0.75)
    assert p.revision == 1


# --- rows + replay ----------------------------------------------------------------------------


def test_entity_rows_in_state_db(workspace: Workspace) -> None:
    create(workspace, scores={"N": {"value": 3}}, rubric_version="rubric-1")
    emit(workspace, "budget.charged", None, {"cost_usd": 0.5, "point_id": "P0001"})
    rows = workspace.query_entities("point")
    assert len(rows) == 1
    row = rows[0]
    assert (row["id"], row["status"], row["revision"]) == ("P0001", "candidate", 1)
    assert row["data"]["title"] == "Sparse attention"
    assert row["data"]["scores"] == {"N": 3.0}
    assert row["data"]["cost_usd"] == 0.5
    assert row["updated_seq"] == workspace.events.last_seq
    emit(workspace, "point.transitioned", "P0001", {"action": "enqueue", "from": "candidate", "to": "queued"})
    assert [r["status"] for r in workspace.query_entities("point", status="queued")] == ["queued"]


def test_replay_gives_the_same_state(workspace: Workspace) -> None:
    create(workspace, scores={"N": {"value": 3}}, rubric_version="rubric-1")
    create(workspace, "P0002", origin="user", status="unverified")
    emit(workspace, "question.created", "Q0001", {"blocking": True, "point_id": "P0002"})
    emit(workspace, "point.transitioned", "P0001", {"action": "enqueue", "from": "candidate", "to": "queued"})
    emit(workspace, "budget.charged", None, {"cost_usd": 1.5, "point_id": "P0001"})
    emit(
        workspace,
        "point.archived",
        "P0002",
        {"action": "archive", "from": "unverified", "negative_memory": False},
    )
    before = {pid: p.model_dump(mode="json") for pid, p in workspace.state.points.points.items()}
    owners = dict(workspace.state.points.question_owner)
    root = workspace.root
    workspace.close()
    reopened = open_workspace(root, strict_reducers=True)
    try:
        after = {pid: p.model_dump(mode="json") for pid, p in reopened.state.points.points.items()}
        assert after == before
        assert reopened.state.points.question_owner == owners
    finally:
        reopened.close()


def test_simulate_does_not_touch_state(workspace: Workspace) -> None:
    create(workspace)
    state = workspace.state.points
    out = simulate(
        state,
        [
            NewEvent(
                type="point.transitioned",
                actor=SYSTEM,
                subject="P0001",
                data={"action": "enqueue", "from": "candidate", "to": "queued"},
            ),
            NewEvent(
                type="point.created",
                actor=SYSTEM,
                subject="P0002",
                data={"display_id": "P0002", "point": card(title="b")},
            ),
        ],
        ts=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert out.get("P0001").status is PointStatus.QUEUED
    assert out.get("P0002").title == "b"
    assert state.get("P0001").status is PointStatus.CANDIDATE
    assert "P0002" not in state


def test_malformed_payloads_are_ignored(workspace: Workspace) -> None:
    """Reducers tolerate payloads they cannot use (strict reducers are on in tests)."""
    emit(workspace, "point.created", "P0001", {"display_id": "P0001", "title": "foreign payload"})
    emit(workspace, "point.created", "P0002", {"display_id": "P0002", "point": {"title": "no origin"}})
    assert "P0001" not in workspace.state.points and "P0002" not in workspace.state.points
    assert workspace.state.counters["P"] == 2  # ids stay reserved
    create(workspace, "P0003")
    emit(workspace, "point.updated", "P0003", {"patch": {"risks": "not a list", "title": "ok"}})
    p = workspace.state.points.get("P0003")
    assert (p.title, p.risks, p.revision) == ("ok", [], 2)
    for type_, data in [
        ("point.updated", {"patch": "bad"}),
        ("point.transitioned", {"action": "x", "to": "queued", "stage": "bogus"}),
        ("point.transitioned", {"action": "x", "to": "queued", "evidence_type": "vibes"}),
        ("point.scored", {"scores": {"Z": {"value": 1}}}),
        ("point.scored", {"scores": {"N": {"value": 9}}}),
        ("point.scored", {"scores": {"N": {"value": 1}}, "rigor": {"bogus": True}}),
        ("point.venue_assessed", {"verdicts": [{"target_id": "a", "level": "x"}]}),
        ("point.venue_assessed", {"verdicts": 5}),
    ]:
        emit(workspace, type_, "P0003", data)
        p = workspace.state.points.get("P0003")
        assert (p.status, p.revision, p.scores, p.venue_fit) == (PointStatus.CANDIDATE, 2, {}, []), type_
    emit(workspace, "point.pinned", "P0003", {"conclusion": {"value": "bogus"}})
    p = workspace.state.points.get("P0003")
    assert p.pinned and p.conclusion is None and p.revision == 3


# --- experiment evidence (design §4, tests 16–17 without the conclusion) ------------------------


def evidence_payload(**over: Any) -> dict[str, Any]:
    evidence = ExperimentEvidence(
        metric="acc",
        better="higher",
        runs=[
            EvidenceRun(run_id="R0001", experiment_id="E0001", arm="method", used=True),
            EvidenceRun(run_id="R0002", experiment_id="E0001", arm="baseline", used=True),
            EvidenceRun(
                run_id="R0003", experiment_id="E0001", arm="ablation", used=False, reason="metric_missing"
            ),
        ],
        values=[
            EvidenceValue(run_id="R0001", entry_id="led_1", seed=1, value=0.9),
            EvidenceValue(run_id="R0002", entry_id="led_2", seed=1, value=0.5),
        ],
        method=EvidenceArm(seeds=[1], n=1, mean=0.9, std=None),
        baseline=EvidenceArm(seeds=[1], n=1, mean=0.5, std=None),
        difference=0.4,
        paired=True,
        stable=False,
        p_value=None,
        seeds=1,
        e_score=3,
        reason="stable",
        notes=[],
        rule_version="experiment-evidence-1",
        rigor={item: True for item in RigorItem},
    )
    data = evidence.model_dump(
        mode="json", exclude={"recorded_by", "recorded_at", "recorded_seq", "void_runs"}
    )
    data.update(over)
    return data


def void_run(workspace: Workspace, rid: str) -> None:
    emit(
        workspace,
        "run.marked",
        rid,
        {"mark": "void", "previous": "none", "reason": "bad data", "experiment_id": "E0001", "point_id": None},
    )


def test_scored_and_finish_verify_do_not_replace_valid_evidence(workspace: Workspace) -> None:
    create(workspace, status="verifying", scores={"N": {"value": 3}}, rubric_version="rubric-1")
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload()}, USER)
    p = workspace.state.points.get("P0001")
    assert p.experiment_evidence is not None and p.experiment_evidence.valid
    assert p.experiment_evidence.recorded_by == USER
    assert p.experiment_evidence.recorded_seq == workspace.events.last_seq
    assert p.experiment_evidence.recorded_at is not None
    assert p.experiment_evidence.void_runs == []
    assert p.scores[Dimension.E].value == 3
    assert p.scores[Dimension.E].evidence == ["R0001", "R0002"]
    assert p.evidence_type is EvidenceType.EXPERIMENT
    assert all(p.rigor[item] is True for item in RigorItem)
    # a new rubric replaces all scores and rigor, but the evidence re-derives E and R
    emit(
        workspace,
        "point.scored",
        "P0001",
        {
            "scores": {"N": {"value": 4}, "E": {"value": 1}},
            "rubric_version": "rubric-2",
            "rigor": {"no_leakage": False},
        },
    )
    p = workspace.state.points.get("P0001")
    assert p.rubric_version == "rubric-2" and p.scores[Dimension.N].value == 4
    assert p.scores[Dimension.E].value == 3
    assert p.rigor[RigorItem.NO_LEAKAGE] is True
    assert p.evidence_type is EvidenceType.EXPERIMENT
    # a reasoning finish_verify does not replace the evidence either
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "finish_verify", "from": "verifying", "to": "verified", "evidence_type": "reasoning"},
    )
    p = workspace.state.points.get("P0001")
    assert p.status is PointStatus.VERIFIED
    assert p.evidence_type is EvidenceType.EXPERIMENT
    assert p.scores[Dimension.E].value == 3
    assert p.experiment_evidence is not None and p.experiment_evidence.valid


def test_evidence_without_other_scores_does_not_add_e(workspace: Workspace) -> None:
    create(workspace)
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload()}, USER)
    p = workspace.state.points.get("P0001")
    assert Dimension.E not in p.scores
    assert all(p.rigor[item] is True for item in RigorItem)
    assert p.evidence_type is EvidenceType.EXPERIMENT


def test_weak_evidence_falls_back_to_reasoning(workspace: Workspace) -> None:
    reviews = [
        {"model": "openai:gpt", "family": "openai", "passed": True},
        {"model": "anthropic:claude", "family": "anthropic", "passed": True},
    ]
    create(
        workspace,
        status="verified",
        evidence_type="experiment",
        scores={"N": {"value": 3}},
        rubric_version="rubric-1",
        reasoning_reviews=reviews,
    )
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload(e_score=2)}, USER)
    p = workspace.state.points.get("P0001")
    assert p.scores[Dimension.E].value == 2
    assert p.evidence_type is EvidenceType.REASONING
    assert p.experiment_evidence is not None and not p.experiment_evidence.passes


def test_void_of_a_used_run_invalidates_evidence(workspace: Workspace) -> None:
    create(
        workspace,
        status="verified",
        evidence_type="experiment",
        scores={"N": {"value": 3}},
        rubric_version="rubric-1",
    )
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload()}, USER)
    rev = workspace.state.points.get("P0001").revision
    # voiding an excluded run changes nothing
    void_run(workspace, "R0003")
    p = workspace.state.points.get("P0001")
    assert p.experiment_evidence.void_runs == [] and p.experiment_evidence.valid
    assert p.scores[Dimension.E].value == 3 and not p.flags.stale and p.revision == rev
    # voiding a used run invalidates the evidence in the same reducer
    void_run(workspace, "R0001")
    p = workspace.state.points.get("P0001")
    assert p.experiment_evidence.void_runs == ["R0001"] and not p.experiment_evidence.valid
    assert Dimension.E not in p.scores and p.rigor == {}
    assert p.evidence_type is None
    assert p.flags.stale and p.flags.stale_reasons == ["evidence_run_void"]
    assert p.revision == rev  # cross-module: no revision bump
    # the conclusion names the voided evidence (design §7)
    conclusion = build_conclusion(p, 70)
    assert conclusion.value is Conclusion.DOABLE_WITH_GAPS
    assert conclusion.reason_key == "points.reason.evidence_void"
    assert conclusion.next_step_key == "points.next_step.record_evidence"
    assert conclusion.args == {"runs": "R0001"}
    void_run(workspace, "R0001")  # void is final; a second mark changes nothing more
    assert workspace.state.points.get("P0001").experiment_evidence.void_runs == ["R0001"]
    # recording again replaces the evidence and drops the stale reason
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload()}, USER)
    p = workspace.state.points.get("P0001")
    assert p.experiment_evidence.valid and p.experiment_evidence.void_runs == []
    assert p.scores[Dimension.E].value == 3 and p.evidence_type is EvidenceType.EXPERIMENT
    assert not p.flags.stale and p.flags.stale_reasons == []
    # a finish_verify after a void replaces the invalid evidence
    void_run(workspace, "R0002")
    emit(
        workspace,
        "point.transitioned",
        "P0001",
        {"action": "finish_verify", "from": "verified", "to": "inconclusive", "evidence_type": "reasoning"},
    )
    p = workspace.state.points.get("P0001")
    assert p.experiment_evidence is None
    assert p.evidence_type is EvidenceType.REASONING and Dimension.E not in p.scores


def test_void_does_not_flag_pre_verification_points(workspace: Workspace) -> None:
    create(workspace, "P0002", origin="user", status="unverified")
    emit(workspace, "point.evidence_recorded", "P0002", {"evidence": evidence_payload()}, USER)
    void_run(workspace, "R0001")
    p = workspace.state.points.get("P0002")
    assert not p.experiment_evidence.valid
    assert not p.flags.stale and p.flags.stale_reasons == []


def test_evidence_replay_gives_the_same_state(workspace: Workspace) -> None:
    create(workspace, status="verified", scores={"N": {"value": 3}}, rubric_version="rubric-1")
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload()}, USER)
    void_run(workspace, "R0001")
    before = {pid: p.model_dump(mode="json") for pid, p in workspace.state.points.points.items()}
    root = workspace.root
    workspace.close()
    reopened = open_workspace(root, strict_reducers=True)
    try:
        after = {pid: p.model_dump(mode="json") for pid, p in reopened.state.points.points.items()}
        assert after == before
    finally:
        reopened.close()


def test_v010_fixture_loads_without_evidence(tmp_path: Path, orange_home: Path) -> None:
    sample = Path(__file__).resolve().parents[1] / "fixtures" / "workspaces" / "v0.1.0" / "workspace"
    root = tmp_path / "ws"
    shutil.copytree(sample, root)
    ws = open_workspace(root, strict_reducers=True)
    try:
        assert not ws.state.errors
        assert len(ws.state.points) > 0
        for point in ws.state.points.values():
            assert point.experiment_evidence is None
            assert point.reasoning_check is None
            assert point.revisions == []
    finally:
        ws.close()


def test_revisions_seq_tracks_event_and_old_points_default_empty(workspace: Workspace) -> None:
    p0 = create(workspace, status="verifying")
    assert p0.revisions == []
    emit(
        workspace,
        "point.updated",
        "P0001",
        {
            "patch": {
                "hypothesis": "Narrowed hypothesis",
                "revisions": [
                    {
                        "previous": {"hypothesis": "Old hypothesis"},
                        "reviews": [{"model": "a:1", "family": "a", "passed": False, "rationale": "flaw"}],
                        "changes": [{"objection": "flaw", "response": "narrowed"}],
                        "model": "deepseek:v3",
                        "ts": "2026-12-27T12:00:00Z",
                    }
                ],
            }
        },
        AGENT,
    )
    p1 = workspace.state.points.get("P0001")
    assert len(p1.revisions) == 1
    first_seq = p1.revisions[0].seq
    assert first_seq == workspace.events.last_seq
    # Appending a second revision preserves the first revision's seq and fills the new one's seq
    emit(
        workspace,
        "point.updated",
        "P0001",
        {
            "patch": {
                "revisions": [
                    p1.revisions[0].model_dump(mode="json"),
                    {
                        "previous": {"method": "Old method"},
                        "reviews": [],
                        "changes": [{"objection": "o2", "response": "r2"}],
                        "model": "deepseek:v3",
                        "ts": "2026-12-27T13:00:00Z",
                    },
                ]
            }
        },
        AGENT,
    )
    p2 = workspace.state.points.get("P0001")
    assert len(p2.revisions) == 2
    assert p2.revisions[0].seq == first_seq
    assert p2.revisions[1].seq == workspace.events.last_seq
    assert p2.revisions[1].seq > first_seq



def test_fix_marked_only_changes_the_named_todo(workspace: Workspace) -> None:
    base = {"severity": "fatal", "kind": "other", "statement": "example", "raised_by": ["a"]}
    create(workspace, reasoning_check={
        "rule": "defects-1", "outcome": "failed",
        "defects": [{**base, "id": "D1", "state": "fatal"}, {**base, "id": "D2", "state": "todo"}],
    })
    for name in ("D1", "D99"):
        emit(workspace, "point.fix_marked", "P0001", {"defect_id": name, "done": True})
    assert workspace.state.points.get("P0001").revision == 1
    emit(workspace, "point.fix_marked", "P0001", {"defect_id": "D2", "done": True})
    p = workspace.state.points.get("P0001")
    assert p.revision == 2 and [d.done for d in p.reasoning_check.defects] == [False, True]
    assert p.reasoning_check.outcome == "failed"


@pytest.mark.parametrize(("check", "fallback"), [("passed", EvidenceType.REASONING), ("failed", None), ("undecided", None)])
def test_evidence_fallback_uses_the_stored_decision(workspace, check, fallback):
    create(
        workspace, status="verified", evidence_type="experiment", scores={"N": {"value": 3}},
        reasoning_check={"rule": "defects-1", "outcome": check},
        reasoning_reviews=[{"model": f"x:{f}", "family": f, "passed": check != "passed"} for f in "ab"],
    )
    emit(workspace, "point.evidence_recorded", "P0001", {"evidence": evidence_payload(e_score=2)}, USER)
    assert workspace.state.points.get("P0001").evidence_type is fallback
