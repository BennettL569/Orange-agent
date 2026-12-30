"""verify_pipeline: user-added points (complete_card + NeedsInput → point-level question, job continues),
analyze / scan pipelines on their own; verification with recorded experiment evidence (design §6)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore import pipelines
from orange_core.explore.contracts import AnalyzeParams, ScanParams, VerifyParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import analyze_direction_pipeline, scan_pipeline, verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobState
from orange_core.points import PointStatus
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.runtime_api import AgentCall
from orange_core.shared_types import Dimension, EvidenceType, RigorItem
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

from .review_answers import review_answer


def _services(workspace: Workspace, runtime: Any = None):  # type: ignore[no-untyped-def]
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    workspace.save_config(cfg)
    return make_demo_services(workspace, runtime=runtime)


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


# --- verification with recorded experiment evidence (design §6, test 23) ----------------------------


def _import_run(s: Any, tmp_path: Path, name: str, value: float, seed: int, point_id: str) -> str:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (src / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
    )
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return str(ExperimentService(s.workspace).import_run(src, point_id=point_id).run.id)


def _evidence_request(
    s: Any, tmp_path: Path, pid: str, tag: str, *, seeds: int = 3, rigor: dict | None = None
) -> EvidenceRequest:
    method = [0.9 + 0.05 * i for i in range(seeds)]
    baseline = [0.5 + 0.05 * i for i in range(seeds)]
    mids = [_import_run(s, tmp_path, f"{tag}-m{i}", v, i, pid) for i, v in enumerate(method, start=1)]
    bids = [_import_run(s, tmp_path, f"{tag}-b{i}", v, i, pid) for i, v in enumerate(baseline, start=1)]
    return EvidenceRequest(
        metric="acc",
        better="higher",
        method=mids,
        baseline=bids,
        rigor={item: True for item in RigorItem} if rigor is None else rigor,
    )


def _evidence_runtime(calls: list[str], *, novelty: int = 3) -> FakeRuntime:
    def handler(call: AgentCall[Any]) -> Any:
        produced = demo_handler(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        calls.append(prompt)
        if prompt == "judge.reasoning_review":
            produced = review_answer(produced, True)
        elif prompt == "novelty_critic.screen":
            produced = {**produced, "n_score": novelty, "refuted_by": None}
        elif prompt.startswith("judge.score_v"):
            produced = {**produced, **{d: {**produced[d], "value": 3} for d in ("N", "S", "F", "V", "C")}}
        return produced

    return FakeRuntime(default=handler, usd_per_1k_tokens=0.002)


def _meets_assessor(on_call: Any = None) -> Any:
    async def fake(s: Any, payload: dict[str, Any]) -> dict[str, Any]:
        if on_call is not None:
            on_call(s, payload)
        version = s.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    return fake


def _queued_point(s: Any) -> str:
    return s.points.add_user_point(
        "Self-consistency voting for multi-hop questions on HotpotQA data",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
        dataset="HotpotQA",
    ).id


async def test_passing_evidence_verifies_without_reasoning_calls(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    assert s.points.get(pid).status is PointStatus.QUEUED
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "pass"))
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )
    assert result.outcomes[pid] == "verified", result
    assert "judge.reasoning_review" not in calls
    done = s.points.get(pid)
    assert done.status is PointStatus.VERIFIED
    assert done.evidence_type is EvidenceType.EXPERIMENT
    assert done.validation.kind.value == "experiment"
    assert done.scores[Dimension.E].value == 3.0
    assert done.experiment_evidence is not None and done.experiment_evidence.passes
    assert done.reasoning_reviews == []
    assert not done.flags.stale


async def test_weak_evidence_takes_the_reasoning_path(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "weak", seeds=2))
    assert s.points.get(pid).experiment_evidence.e_score == 2
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )
    assert result.outcomes[pid] == "verified", result
    assert "judge.reasoning_review" in calls
    done = s.points.get(pid)
    assert done.evidence_type is EvidenceType.REASONING
    assert len(done.reasoning_reviews) >= 2
    # the recorded evidence is kept and still decides E (the reducer re-applies it)
    assert done.experiment_evidence is not None and done.experiment_evidence.e_score == 2
    assert done.scores[Dimension.E].value == 2.0


async def test_incomplete_rigor_reaches_venue_during_reasoning_verification(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _services(workspace, runtime=_evidence_runtime([]))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    rigor = {item: True for item in RigorItem}
    rigor.pop(next(iter(RigorItem)))
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "open", rigor=rigor))
    seen: dict[str, Any] = {}

    def capture(_s: Any, payload: dict[str, Any]) -> None:
        seen.update(payload["point"])

    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor(capture))
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )
    assert seen["scores"]["E"] == 3
    assert seen["evidence_type"] == "experiment"
    assert seen["seeds"] == 3
    assert seen["rigor_passed"] is False
    assert result.outcomes[pid] == "verified"
    assert s.points.get(pid).evidence_type is EvidenceType.REASONING


async def test_a_void_before_finish_gives_inconclusive(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    request = _evidence_request(s, tmp_path, pid, "void")
    s.points.record_evidence(pid, request)

    def void_during(s_: Any, _payload: dict[str, Any]) -> None:
        ExperimentService(s_.workspace).mark_run(request.method[0], "void", reason="bad data")

    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor(void_during))
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )
    assert result.outcomes[pid] == "inconclusive", result
    assert "judge.reasoning_review" not in calls
    done = s.points.get(pid)
    assert done.status is PointStatus.INCONCLUSIVE
    assert done.experiment_evidence is None  # the new verification replaces the invalid evidence
    assert Dimension.E not in done.scores
    assert done.history[-1].reason == "evidence_run_void"
    findings = [f for f in s.workspace.state.memory.latest(30) if f.kind == "inconclusive"]
    assert findings and pid in findings[0].text


@pytest.mark.parametrize("level", ["meets", "borderline", "below"])
@pytest.mark.parametrize("change", ["void", "edit"])
async def test_an_outcome_decided_by_lost_verdicts_is_inconclusive(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, change: str
) -> None:
    """Weak evidence takes the reasoning path, but the venue verdicts were made with it."""
    s = _services(workspace, runtime=_evidence_runtime([]))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    score = {"value": 4, "evidence": ["x"], "judges": [{"model": f"{f}:m", "family": f, "value": 4} for f in "abc"]}
    pid = s.points.create_candidate(  # the agent's own point: below_bar would archive it at once
        title="Voting for multi-hop questions", problem="p", hypothesis="Voting helps", method="Vote",
        scores={d: score for d in "NSFVC"},
    ).id  # fmt: skip
    s.points.transition(pid, "enqueue")
    request = _evidence_request(s, tmp_path, pid, "weak", seeds=2)
    s.points.record_evidence(pid, request)

    async def assess(s_: Any, payload: dict[str, Any]) -> dict[str, Any]:
        version = s_.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": level, "profile_version": version}}

    finish = pipelines._finish_point

    def change_first(s_: Any, pid_: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert payload["verdicts"] and payload["outcome"] in ("verified", "below_bar")
        if change == "void":
            ExperimentService(workspace).mark_run(request.method[0], "void", reason="bad data")
        else:
            s_.points.update_fields(pid_, {"hypothesis": "Voting hurts"}, actor=Actor.user())
        return finish(s_, pid_, payload)

    monkeypatch.setattr(pipelines, "_assess_venue", assess)
    monkeypatch.setattr(pipelines, "_finish_point", change_first)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )
    assert result.outcomes[pid] == "inconclusive", result
    done = s.points.get(pid)
    assert done.status is PointStatus.INCONCLUSIVE and done.venue_fit == []
    assert done.history[-1].reason == ("evidence_run_void" if change == "void" else "evidence_card_changed")
    assert done.conclusion.value.value not in ("recommend", "not_recommended")


@pytest.mark.parametrize(
    ("refuting", "novelty", "expected", "reason"),
    [
        (True, 3, "inconclusive", "evidence_run_void"),
        (False, 0, "rejected", "novelty_refuted"),
        (True, 0, "rejected", "novelty_refuted,mve_fallback_reasoning"),
    ],
)
async def test_void_before_finish_removes_only_the_experiment_rejection(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    refuting: bool, novelty: int, expected: str, reason: str,
) -> None:
    s = _services(workspace, runtime=_evidence_runtime([], novelty=novelty))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    request = _evidence_request(s, tmp_path, pid, "rejected")
    if refuting:
        request.better = "lower"
    s.points.record_evidence(pid, request)
    finish = pipelines._finish_point

    # Provisional rejections skip venue assessment. Void the run just before the finish step.
    def void_then_finish(services: Any, point_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert payload["outcome"] == "rejected"
        ExperimentService(workspace).mark_run(request.method[0], "void", reason="bad data")
        return finish(services, point_id, payload)

    monkeypatch.setattr(pipelines, "_finish_point", void_then_finish)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="standard")
    )
    done = s.points.get(pid)
    assert result.outcomes[pid] == done.status.value == expected
    assert done.history[-1].reason == reason
    assert done.evidence_type is (EvidenceType.REASONING if refuting else None)
    assert done.experiment_evidence is None and Dimension.E not in done.scores
    finding = next(f for f in workspace.state.memory.latest(30) if f.kind == expected)
    assert finding.data["reasons"] == reason.replace(",", ", ")


# --- evidence that changes around a verification (second review of the evidence rule) ----------------


async def _verify(s: Any, pid: str) -> Any:
    job = s.jobs.create("verify", {}, actor=Actor.user())
    return await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )


async def test_evidence_recorded_after_the_load_counts(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    refuting = _evidence_request(s, tmp_path, pid, "late").model_copy(update={"better": "lower"})
    begin = pipelines._begin_verification

    def record_then_begin(*args: Any) -> dict[str, Any]:
        s.points.record_evidence(pid, refuting)
        return begin(*args)

    monkeypatch.setattr(pipelines, "_begin_verification", record_then_begin)
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    result = await _verify(s, pid)
    assert result.outcomes[pid] == "rejected"
    done = s.points.get(pid)
    assert done.scores[Dimension.E].value == 0 and "evidence_refuted" in str(done.history[-1].reason)


async def test_a_begin_step_recorded_without_the_snapshot_uses_the_loaded_one(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "old"))
    begin = pipelines._begin_verification
    monkeypatch.setattr(pipelines, "_begin_verification", lambda *args: {"status": begin(*args)["status"]})
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    assert (await _verify(s, pid)).outcomes[pid] == "verified"
    assert "judge.reasoning_review" not in calls
    assert [v.level.value for v in s.points.get(pid).venue_fit] == ["meets"]


@pytest.mark.parametrize("change", ["void", "edit"])
async def test_verdicts_made_with_evidence_that_changed_are_not_kept(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    s = _services(workspace, runtime=_evidence_runtime([]))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    # incomplete rigor: the reasoning path verifies the point, the venues still see the experiment
    request = _evidence_request(s, tmp_path, pid, "gone", rigor={})
    s.points.record_evidence(pid, request)
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    finish = pipelines._finish_point

    def change_then_finish(s_: Any, pid_: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert [v["level"] for v in payload["verdicts"]] == ["meets"]
        if change == "void":
            ExperimentService(s_.workspace).mark_run(request.method[0], "void", reason="bad data")
        else:
            s_.points.update_fields(pid_, {"hypothesis": "Voting lowers latency."})
        return finish(s_, pid_, payload)

    monkeypatch.setattr(pipelines, "_finish_point", change_then_finish)
    await _verify(s, pid)
    done = s.points.get(pid)
    assert done.venue_fit == [] and done.experiment_evidence is None
    assert done.conclusion is not None and done.conclusion.reason_key != "points.reason.meets_target"


async def test_invalid_evidence_is_not_used_and_new_verdicts_are_kept(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=_evidence_runtime(calls))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "edited"))
    s.points.update_fields(pid, {"method": "Use one long prompt instead."})
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    assert (await _verify(s, pid)).outcomes[pid] == "verified"
    assert "judge.reasoning_review" in calls  # the old experiment tested another method
    done = s.points.get(pid)
    assert done.evidence_type is EvidenceType.REASONING and Dimension.E not in done.scores
    assert [v.level.value for v in done.venue_fit] == ["meets"] and done.outdated_verdicts == []


async def test_evidence_without_a_comparison_is_not_an_experiment_for_the_venue(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _services(workspace, runtime=_evidence_runtime([]))
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    pid = _queued_point(s)
    request = _evidence_request(s, tmp_path, pid, "none")
    ambiguous = []
    for i, arm in enumerate(("m", "b")):
        src = tmp_path / f"failed-{arm}"
        src.mkdir()
        (src / "run.json").write_text(json.dumps({"exit_code": 1, "note": arm}), encoding="utf-8")
        (src / "metrics.jsonl").write_text(json.dumps({"name": "acc", "value": 0.5 + i, "seed": 1}) + "\n")
        ambiguous.append(ExperimentService(s.workspace).import_run(src, point_id=pid).run.id)
    s.points.record_evidence(
        pid, request.model_copy(update={"method": [ambiguous[0]], "baseline": [ambiguous[1]]})
    )
    assert pipelines._assess_point_like(s.points.get(pid))["evidence_type"] is None
    seen: dict[str, Any] = {}
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor(lambda _s, p: seen.update(p["point"])))
    await _verify(s, pid)
    assert (seen["evidence_type"], seen["seeds"], seen["rigor_passed"]) == ("reasoning", None, None)
