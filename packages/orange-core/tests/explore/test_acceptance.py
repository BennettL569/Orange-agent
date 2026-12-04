"""Job contracts (plan D1′, DeerFlow ``batch_task``; ``orange_core.explore.acceptance``): the acceptance
criteria recorded at creation, the verification receipt checked against the workspace state, the
delegation ledger and their projection into the job record."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore import acceptance
from orange_core.explore.acceptance import CRITERIA, contract_for, evaluate_receipt, requested_points
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.jobs import delegation_entry
from orange_core.explore.pipelines import verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobKind, JobState
from orange_core.workspace import Workspace


def _services(workspace: Workspace) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    workspace.save_config(cfg)
    s = make_demo_services(workspace)
    s.direction.set_text("Fatigue crack growth surrogates", expected_revision=0, actor=Actor.user())
    return s


def test_every_kind_has_criteria_with_a_check_and_a_label() -> None:
    import json
    from pathlib import Path

    from orange_core.resources import content_root

    labels: dict[str, dict[str, str]] = {}
    for loc in ("en", "zh-CN"):
        labels[loc] = json.loads(
            Path(content_root(), "locales", loc, "jobs.json").read_text(encoding="utf-8")
        )
    for kind in JobKind:
        assert CRITERIA.get(kind), kind
        for criterion in CRITERIA[kind]:
            assert criterion.id in acceptance.CHECKS
            assert criterion.description_key == f"jobs.criterion.{criterion.id}"
            for loc in labels:
                assert criterion.description_key in labels[loc], (loc, criterion.description_key)
    contract = contract_for("verify")
    assert contract["version"] == acceptance.CONTRACT_VERSION
    assert [c["id"] for c in contract["acceptance_criteria"]] == [c.id for c in CRITERIA[JobKind.VERIFY]]
    assert contract_for("nonsense") == {"version": acceptance.CONTRACT_VERSION, "acceptance_criteria": []}


def test_requested_points() -> None:
    assert requested_points({"point_ids": ["P0001", " P0002 "]}) == ["P0001", "P0002"]
    assert requested_points({"ids": "P0003"}) == ["P0003"]
    assert requested_points({}) == []


def test_delegation_entry() -> None:
    assert delegation_entry(Actor.user()) == {"via": "user"}
    assert delegation_entry(Actor.agent("chat")) == {"via": "chat"}
    assert delegation_entry(Actor.system("auto_verify")) == {"via": "api"}
    assert delegation_entry(Actor.system("auto_verify"), {"via": "auto_verify"}) == {"via": "auto_verify"}
    entry = delegation_entry(
        Actor.user(), {"via": "answer", "question_id": " Q0004 ", "conversation_id": "", "other": "x"}
    )
    assert entry == {"via": "answer", "question_id": "Q0004"}
    assert delegation_entry(Actor.user(), {"via": "bogus"}) == {"via": "user"}


def test_created_job_records_contract_and_delegation(workspace: Workspace) -> None:
    s = _services(workspace)
    job = s.jobs.create(
        "verify",
        {"ids": ["P0001"]},
        actor=Actor.agent("chat"),
        delegation={"via": "chat", "conversation_id": "t1"},
    )
    view = s.jobs.get(job.id)
    assert [c["id"] for c in view.contract["acceptance_criteria"]] == [c.id for c in CRITERIA[JobKind.VERIFY]]
    assert view.delegation == {"via": "chat", "conversation_id": "t1"}
    assert view.created_by == {"kind": "agent", "id": "chat"}
    assert view.receipt is None
    assert [j.id for j in s.jobs.list(via="chat")] == [job.id]
    assert s.jobs.list(via="user") == []
    # the receipt is recorded once (idempotency key <job_id>:receipt) and projected
    receipt = {
        "state": "completed",
        "criteria": [],
        "passed": True,
        "status": "ok",
        "checked_at": "2026-12-04T00:00:00Z",
    }
    assert s.jobs.record_receipt(job.id, receipt) is True
    assert s.jobs.record_receipt(job.id, receipt) is False
    assert s.jobs.get(job.id).receipt["passed"] is True
    assert s.jobs.get(job.id).api_dict()["receipt"]["status"] == "ok"


async def test_demo_verification_passes_its_criteria(workspace: Workspace) -> None:
    s = _services(workspace)
    point = s.points.add_user_point("Graph surrogates for crack growth", papers=["doi:10.1000/demo-paper"])
    job = s.jobs.create("verify", {"point_ids": [point.id]}, actor=Actor.user())
    await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[point.id])
    )
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    by_id = {c.id: c for c in receipt.criteria}
    assert receipt.passed, receipt
    assert by_id["points_settled"].status == "passed"
    assert by_id["points_settled"].evidence["points"] == [point.id]
    assert by_id["scores_have_evidence"].status in ("passed", "not_applicable")


def test_unsettled_point_fails_and_a_raising_check_is_an_error(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _services(workspace)
    point = s.points.add_user_point("An idea nobody verified yet")
    job = s.jobs.create("verify", {"point_ids": [point.id, "P9999"]}, actor=Actor.user())
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    settled = next(c for c in receipt.criteria if c.id == "points_settled")
    assert settled.status == "failed" and settled.evidence["unsettled"] == [point.id]
    assert settled.evidence["missing"] == ["P9999"]
    assert receipt.passed is False

    def boom(_s: Any, _job: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setitem(acceptance.CHECKS, "points_settled", boom)
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    errored = next(c for c in receipt.criteria if c.id == "points_settled")
    assert errored.status == "error" and errored.evidence == {"error": "RuntimeError"}
    assert receipt.passed is False


def test_cancelled_job_unmet_criteria_are_not_applicable(workspace: Workspace) -> None:
    s = _services(workspace)
    point = s.points.add_user_point("Another idea")
    job = s.jobs.create("verify", {"point_ids": [point.id]}, actor=Actor.user())
    s.jobs.set_state(job.id, JobState.CANCELLED, actor=Actor.user(), reason="user")
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    assert receipt.state == "cancelled"
    assert {c.status for c in receipt.criteria} <= {"passed", "not_applicable"}
    assert receipt.passed is True


def test_scan_and_analyze_criteria_fail_without_their_output(workspace: Workspace) -> None:
    s = _services(workspace)
    scan = s.jobs.create("scan", {}, actor=Actor.user())
    receipt = evaluate_receipt(s, s.jobs.get(scan.id))
    assert {c.id: c.status for c in receipt.criteria} == {
        "scan_written": "failed",
        "scope_question_asked": "failed",
    }
    analyze = s.jobs.create("analyze", {}, actor=Actor.user())
    receipt = evaluate_receipt(s, s.jobs.get(analyze.id))
    assert [c.status for c in receipt.criteria] == ["failed"]
    write = s.jobs.create("write", {}, actor=Actor.user())
    receipt = evaluate_receipt(s, s.jobs.get(write.id))  # no paper named: nothing applies
    assert {c.id: c.status for c in receipt.criteria if c.id != "within_budget"} == {
        "outline_confirmed": "not_applicable",
        "sections_written": "not_applicable",
        "build_attempted": "not_applicable",
    }


def test_failed_job_cannot_pass_even_when_no_criterion_failed(workspace: Workspace) -> None:
    s = _services(workspace)
    job = s.jobs.create("write", {}, actor=Actor.user())
    s.jobs.set_state(job.id, JobState.FAILED, actor=Actor.user(), reason="internal")
    receipt = evaluate_receipt(s, s.jobs.get(job.id))
    assert {c.status for c in receipt.criteria} <= {"passed", "not_applicable"}
    assert receipt.state == "failed" and not receipt.passed
