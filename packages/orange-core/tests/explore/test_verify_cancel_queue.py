"""Cancelled verify jobs must not leave the points they queued stuck in ``queued``.

Covers every cancellation path (inside ``verify_pipeline`` while running, outside the pipeline via
``report_stopped_job`` while paused by budget / pending / waiting / abandoned mid-verification),
every pre-queue status (candidate, unverified, inconclusive, rejected, below_bar, verified+stale),
pending card revisions, points already queued before the job (``verify_mode = auto`` or waiting for
an exploration), points owned by another live job, paused-not-cancelled jobs, idempotency / crash
recovery, exploration preservation, and deterministic replay of older recordings.
"""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore import pipelines
from orange_core.explore.contracts import ExploreParams, VerifyParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import (
    _cancel_job,
    _release_verify_queue,
    _request_verification,
    explore_pipeline,
    report_stopped_job,
    verify_pipeline,
)
from orange_core.explore.testing import (
    AutoAnswerJobContext,
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.jobs import Control, JobState
from orange_core.literature.testing import FakeLiteratureService
from orange_core.points import Action, PointStatus, revision_pending
from orange_core.runtime_api import AgentCall
from orange_core.shared_types import Dimension
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

from .review_answers import ReviewScript, check_answer, review_answer

DIRECTION = (
    "Problem: accelerate sparse transformer inference for long-context QA; "
    "data: HotpotQA; metric: exact match; compute: one GPU."
)

PANEL = (
    ("demo:gpt-demo-1", "gpt"),
    ("demo:claude-demo-1", "claude"),
    ("demo:deepseek-demo-1", "deepseek"),
)
GOOD_SCORES = {
    d: {
        "value": 3.5,
        "evidence": ["card"],
        "judges": [{"model": m, "family": f, "value": 3.5} for m, f in PANEL],
    }
    for d in ("N", "S", "F", "V", "C")
}
FAILED_REVIEWS = [
    {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": "Assumes symmetric operator."},
    {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": "Missing baseline control."},
]


def _setup(
    workspace: Workspace,
    *,
    runtime: Any = None,
    verify_mode: str = "manual",
    depth: str = "quick",
    revise_after_review: bool = False,
) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.verify_mode = verify_mode
    cfg.points.verify_depth = depth
    cfg.points.revise_after_review = revise_after_review
    workspace.save_config(cfg)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    return s


def _make_runtime(
    *,
    reason_sequence: list[bool] | None = None,
    pass2_judge_value: int = 4,
    captured: list[AgentCall[Any]] | None = None,
    on_call: Any = None,
) -> FakeRuntime:
    script = ReviewScript(reason_sequence or [])
    revised = False

    def handler(call: AgentCall[Any]) -> Any:
        nonlocal revised
        if captured is not None:
            captured.append(call)
        if on_call is not None:
            on_call(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        if prompt == "explorer.revise_card":
            revised = True
            return {
                "give_up": False,
                "give_up_reason": "",
                "title": "Restarted Arnoldi sparse attention for long-context QA",
                "problem": "Non-symmetric operators break Lanczos approximations.",
                "hypothesis": "Restarted Arnoldi reduces latency by 20% at equal EM on HotpotQA.",
                "method": "Use restarted Arnoldi projections with a matched dense baseline.",
                "claimed_delta": "Handles non-symmetric operators without accuracy loss.",
                "datasets": ["HotpotQA"],
                "validation_idea": "Compare against dense and Lanczos baselines on HotpotQA.",
                "search_queries": ["restarted Arnoldi sparse attention"],
                "changes": [
                    {"objection": "Assumes symmetric operator.", "response": "Switched to Arnoldi."},
                    {"objection": "Missing baseline control.", "response": "Added matched dense baseline."},
                ],
            }
        produced = demo_handler(call)
        if prompt == "novelty_critic.screen":
            return {**produced, "n_score": 4, "refuted_by": None}
        if prompt.startswith("judge.score_v"):
            val = pass2_judge_value if revised else 3
            return {**produced, **{d: {**produced[d], "value": val} for d in ("N", "S", "F", "V", "C")}}
        if prompt == "judge.defect_check":
            return check_answer("cannot_tell" if script.split() else "holds")
        if prompt == "judge.reasoning_review":
            passes = script.next(call.model.ref)[1]
            return {
                **review_answer(produced, passes, "Solid reasoning." if passes else "Unaddressed flaw."),
                "upgrade_experiment": "Run 3-seed HotpotQA benchmark.",
            }
        return produced

    return FakeRuntime(default=handler, usd_per_1k_tokens=0.002)


def _meets_assessor() -> Any:
    async def fake(s: Any, payload: dict[str, Any]) -> dict[str, Any]:
        version = s.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    return fake


def _candidate(s: Any, title: str = "Sparse Krylov attention") -> str:
    return s.points.create_candidate(
        title=title,
        problem="Long-context attention is slow.",
        hypothesis="Krylov projection speeds up attention by 2x on HotpotQA.",
        method="Project attention keys onto a Krylov subspace.",
        scores=GOOD_SCORES,
    ).id


def _concluded(
    s: Any,
    status: str,
    *,
    user_origin: bool = False,
    stale: bool = False,
    stale_reasons: tuple[str, ...] = (),
    title: str = "Concluded point",
) -> str:
    if user_origin:
        pid = s.points.add_user_point(
            title,
            hypothesis="Method improves HotpotQA EM by 2 points.",
            method="Compare against dense baseline on HotpotQA.",
            dataset="HotpotQA",
        ).id
        if s.points.get(pid).status is PointStatus.UNVERIFIED:
            s.points.transition(pid, Action.REQUEST_VERIFY)
    else:
        pid = _candidate(s, title=title)
        s.points.transition(pid, Action.ENQUEUE)
    s.points.transition(pid, Action.START_VERIFY)
    kw: dict[str, Any] = {
        "evidence_type": "reasoning",
        "scores": GOOD_SCORES,
        "reasoning_reviews": FAILED_REVIEWS if status in ("rejected", "inconclusive", "below_bar") else [
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": True, "rationale": "ok"},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": True, "rationale": "ok"},
        ],
        "archive_below_bar": False,
    }
    if status == "verified":
        kw["verdicts"] = [{"target_id": "tier/ccf-c-ai-ml-conf", "level": "meets"}]
        kw["upgrade_experiment"] = "Run 3 seeds on HotpotQA."
    elif status == "below_bar":
        kw["verdicts"] = [{"target_id": "tier/ccf-c-ai-ml-conf", "level": "below"}]
    s.points.finish_verification(pid, status, **kw)
    if stale:
        if stale_reasons:
            for r in stale_reasons:
                s.points.set_flag(pid, "stale", True, r)
        else:
            s.points.set_flag(pid, "stale", True)
    return pid


# --------------------------------------------------------------------------------------------
# 1. Cancel while running (inside verify_pipeline)
# --------------------------------------------------------------------------------------------


async def test_cancel_while_running_restores_candidate_and_never_counts_failure(
    workspace: Workspace,
) -> None:
    holder: dict[str, Any] = {"cancelled": False}

    def cancel_during_screen(call: AgentCall[Any]) -> None:
        if not holder["cancelled"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["cancelled"] = True
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=cancel_during_screen))
    pid = _candidate(s)
    before = s.points.get(pid)
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id}

    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert res.outcome == "cancelled"
    assert s.jobs.get(job.id).state is JobState.CANCELLED

    after = s.points.get(pid)
    assert after.status is PointStatus.CANDIDATE
    assert after.scores == before.scores
    assert after.venue_fit == before.venue_fit
    assert after.flags.stale is False
    assert after.flags.failed is False
    assert after.history[-1].action == "dequeue" and after.history[-1].reason == "verify_cancelled"
    assert not any(h.reason == "verification_error" for h in after.history)


async def test_cancel_between_points_keeps_finished_point_and_restores_unfinished(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    holder: dict[str, Any] = {"cancelled": False}

    def cancel_on_second(call: AgentCall[Any]) -> None:
        pid = call.attribution.point_id if call.attribution else None
        if not holder["cancelled"] and pid == holder["p2"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["cancelled"] = True
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=cancel_on_second))
    p1 = _candidate(s, title="First candidate")
    p2 = _concluded(s, "inconclusive", title="Second inconclusive")
    p3 = _candidate(s, title="Third never started")
    p2_before = s.points.get(p2)

    job = s.jobs.create("verify", {"point_ids": [p1, p2, p3]}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id, "p2": p2}

    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[p1, p2, p3])
    )
    assert res.outcome == "cancelled"
    assert s.points.get(p1).status is PointStatus.VERIFIED  # finished point stays finished
    p2_after = s.points.get(p2)
    assert p2_after.status is PointStatus.INCONCLUSIVE
    assert p2_after.scores == p2_before.scores
    assert p2_after.reasoning_reviews == p2_before.reasoning_reviews
    assert p2_after.conclusion == p2_before.conclusion
    assert s.points.get(p3).status is PointStatus.CANDIDATE  # never queued, untouched


# --------------------------------------------------------------------------------------------
# 2. Cancel while paused by the budget (outside pipeline: report_stopped_job)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup_kind", "expected_status", "revise", "stale_reasons"),
    [
        ("candidate", PointStatus.CANDIDATE, False, ()),
        ("unverified", PointStatus.UNVERIFIED, False, ()),
        ("inconclusive", PointStatus.INCONCLUSIVE, False, ()),
        ("rejected", PointStatus.REJECTED, True, ()),
        ("below_bar_revise", PointStatus.BELOW_BAR, True, ()),
        ("below_bar_stale", PointStatus.BELOW_BAR, False, ("direction_changed",)),
        ("verified_stale", PointStatus.VERIFIED, False, ("direction_changed", "point_edited")),
        ("verified_stale_bare", PointStatus.VERIFIED, False, ()),
    ],
)
async def test_budget_pause_then_cancel_restores_every_prior_status_and_stale(
    workspace: Workspace,
    setup_kind: str,
    expected_status: PointStatus,
    revise: bool,
    stale_reasons: tuple[str, ...],
) -> None:
    holder: dict[str, Any] = {"tripped": False}

    def trip_budget(call: AgentCall[Any]) -> None:
        if not holder["tripped"]:
            holder["tripped"] = True
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=trip_budget), verify_mode="manual")
    if setup_kind == "candidate":
        pid = _candidate(s)
    elif setup_kind == "unverified":
        pid = s.points.add_user_point(
            "Manual user idea",
            hypothesis="Improves accuracy by 2 points.",
            method="Run baseline comparison.",
            dataset="HotpotQA",
        ).id
    elif setup_kind == "inconclusive":
        pid = _concluded(s, "inconclusive")
    elif setup_kind == "rejected":
        pid = _concluded(s, "rejected")
    elif setup_kind == "below_bar_revise":
        pid = _concluded(s, "below_bar")
    elif setup_kind == "below_bar_stale":
        pid = _concluded(s, "below_bar", user_origin=True, stale=True, stale_reasons=stale_reasons)
    elif setup_kind == "verified_stale":
        pid = _concluded(s, "verified", stale=True, stale_reasons=stale_reasons)
    else:
        pid = _concluded(s, "verified", stale=True, stale_reasons=())

    before = s.points.get(pid)
    assert before.status is expected_status

    job = s.jobs.create("verify", {"point_ids": [pid], "revise": revise}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id}

    paused = await verify_pipeline(
        AutoAnswerJobContext(s, job.id),
        s,
        VerifyParams(job_id=job.id, point_ids=[pid], revise=revise),
    )
    assert paused.outcome == "paused" and paused.reason == "budget"
    assert s.jobs.get(job.id).state is JobState.PAUSED
    # A paused job that is not cancelled changes nothing: point stays queued
    assert s.points.get(pid).status is PointStatus.QUEUED
    assert report_stopped_job(s, job.id, outcome="paused", reason="budget") is None
    assert s.points.get(pid).status is PointStatus.QUEUED

    # Cancel the paused job outside its pipeline (as orange-server runner does)
    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(job.id).state is JobState.CANCELLED

    after = s.points.get(pid)
    assert after.status is expected_status
    assert after.scores == before.scores
    assert after.venue_fit == before.venue_fit
    assert after.reasoning_reviews == before.reasoning_reviews
    assert after.evidence_type == before.evidence_type
    assert after.flags.stale is before.flags.stale
    assert after.flags.stale_reasons == before.flags.stale_reasons
    if revise:  # the rewritten card is kept: what is left to do is to check it
        assert after.conclusion.next_step_key == "points.next_step.verify_again"
        after.conclusion.next_step_key = before.conclusion.next_step_key
    assert after.conclusion == before.conclusion
    assert after.history[-1].action == "dequeue" and after.history[-1].reason == "verify_cancelled"


# --------------------------------------------------------------------------------------------
# 3. Cancel while pending
# --------------------------------------------------------------------------------------------


async def test_cancel_while_pending_releases_any_queued_and_leaves_unqueued_alone(
    workspace: Workspace,
) -> None:
    s = _setup(workspace, verify_mode="manual")
    unqueued = _candidate(s, title="Never queued")
    queued_for_job = _candidate(s, title="Queued for pending job")

    # Plain pending job: never queued anything
    j_plain = s.jobs.create("verify", {"point_ids": [unqueued]}, actor=Actor.user())
    assert s.jobs.get(j_plain.id).state is JobState.PENDING
    report_stopped_job(s, j_plain.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j_plain.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(j_plain.id).state is JobState.CANCELLED
    assert s.points.get(unqueued).status is PointStatus.CANDIDATE

    # Pending job where a point was queued under the job's idem before the job became running
    j_pre = s.jobs.create("verify", {"point_ids": [queued_for_job]}, actor=Actor.user())
    _request_verification(s, queued_for_job, f"{j_pre.id}:a0:v0:request")
    assert s.points.get(queued_for_job).status is PointStatus.QUEUED
    assert s.jobs.get(j_pre.id).state is JobState.PENDING
    report_stopped_job(s, j_pre.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j_pre.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(j_pre.id).state is JobState.CANCELLED
    assert s.points.get(queued_for_job).status is PointStatus.CANDIDATE


# --------------------------------------------------------------------------------------------
# 4. Revision pending: card revision stays and next verify finishes it without a second revision
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("next_revise", [False, True])
async def test_cancel_after_revision_keeps_revision_pending_for_next_verification(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, next_revise: bool
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    holder: dict[str, Any] = {"tripped": False}

    def trip_after_revise(call: AgentCall[Any]) -> None:
        if not holder["tripped"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["tripped"] = True
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    captured_1: list[AgentCall[Any]] = []
    s1 = _setup(workspace, runtime=_make_runtime(captured=captured_1, on_call=trip_after_revise), depth="standard")
    pid = _concluded(s1, "rejected")
    before = s1.points.get(pid)
    assert not before.flags.stale

    job1 = s1.jobs.create("verify", {"point_ids": [pid], "revise": True}, actor=Actor.user())
    holder |= {"s": s1, "job_id": job1.id}
    res1 = await verify_pipeline(
        AutoAnswerJobContext(s1, job1.id), s1, VerifyParams(job_id=job1.id, point_ids=[pid], revise=True)
    )
    assert res1.outcome == "paused" and res1.reason == "budget"
    assert s1.points.get(pid).status is PointStatus.QUEUED
    assert revision_pending(s1.points.get(pid))
    assert len([c for c in captured_1 if c.prompt_ref.startswith("explorer.revise_card")]) == 1

    # Cancel the paused job
    report_stopped_job(s1, job1.id, outcome="cancelled", reason="user")
    s1.jobs.request_control(job1.id, Control.CANCEL, actor=Actor.user())

    cancelled_point = s1.points.get(pid)
    assert cancelled_point.status is PointStatus.REJECTED
    assert cancelled_point.flags.stale is False
    assert "Arnoldi" in cancelled_point.title
    assert len(cancelled_point.revisions) == 1
    assert revision_pending(cancelled_point)

    # Next verification (with or without --revise) verifies the revised card afresh with NO second revision
    captured_2: list[AgentCall[Any]] = []
    s2 = make_demo_services(
        workspace, runtime=_make_runtime(reason_sequence=[True, True], pass2_judge_value=4, captured=captured_2)
    )
    job2 = s2.jobs.create("verify", {"point_ids": [pid], "revise": next_revise}, actor=Actor.user())
    res2 = await verify_pipeline(
        AutoAnswerJobContext(s2, job2.id), s2, VerifyParams(job_id=job2.id, point_ids=[pid], revise=next_revise)
    )
    assert res2.outcome == "done" and res2.outcomes[pid] == "verified"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured_2)
    assert any(c.prompt_ref.startswith("judge.score_v") for c in captured_2)
    done = s2.points.get(pid)
    assert done.status is PointStatus.VERIFIED
    assert len(done.revisions) == 1
    assert not revision_pending(done)
    assert done.scores[Dimension.S].value == pytest.approx(3.0)


async def test_cancel_after_auto_revision_returns_candidate_with_revision_pending(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    holder: dict[str, Any] = {"cancelled": False, "seen_revise": False}

    def cancel_after_revise(call: AgentCall[Any]) -> None:
        if call.prompt_ref.startswith("explorer.revise_card"):
            holder["seen_revise"] = True
        elif holder["seen_revise"] and not holder["cancelled"]:
            holder["cancelled"] = True
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())

    captured_1: list[AgentCall[Any]] = []
    s1 = _setup(
        workspace,
        runtime=_make_runtime(reason_sequence=[False, False], captured=captured_1, on_call=cancel_after_revise),
        depth="standard",
        revise_after_review=True,
    )
    pid = _candidate(s1)
    job1 = s1.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    holder |= {"s": s1, "job_id": job1.id}

    res1 = await verify_pipeline(
        AutoAnswerJobContext(s1, job1.id), s1, VerifyParams(job_id=job1.id, point_ids=[pid], depth="standard")
    )
    assert res1.outcome == "cancelled"
    point = s1.points.get(pid)
    assert point.status is PointStatus.CANDIDATE
    assert "Arnoldi" in point.title
    assert len(point.revisions) == 1
    assert revision_pending(point)

    captured_2: list[AgentCall[Any]] = []
    s2 = make_demo_services(
        workspace, runtime=_make_runtime(reason_sequence=[True, True], captured=captured_2)
    )
    job2 = s2.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    res2 = await verify_pipeline(
        AutoAnswerJobContext(s2, job2.id), s2, VerifyParams(job_id=job2.id, point_ids=[pid], depth="standard")
    )
    assert res2.outcome == "done" and res2.outcomes[pid] == "verified"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured_2)
    assert any(c.prompt_ref.startswith("judge.score_v") for c in captured_2)
    assert not revision_pending(s2.points.get(pid))


async def test_pause_resume_then_cancel_still_restores_prior_status_from_attempt_zero(
    workspace: Workspace,
) -> None:
    holder: dict[str, Any] = {"mode": "budget", "tripped": False}

    def on_call(call: AgentCall[Any]) -> None:
        if not call.prompt_ref.startswith("novelty_critic.screen") or holder["tripped"]:
            return
        holder["tripped"] = True
        if holder["mode"] == "budget":
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())
        else:
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=on_call))
    pid = _concluded(s, "inconclusive")
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id}
    params = VerifyParams(job_id=job.id, point_ids=[pid])

    # Attempt 0 queues pid from inconclusive and pauses on budget
    r0 = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert r0.outcome == "paused" and r0.reason == "budget"
    assert s.points.get(pid).status is PointStatus.QUEUED

    # Attempt 1 resumes (pid is already queued, so attempt 1 emits no request event) and is cancelled
    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    holder |= {"mode": "cancel", "tripped": False}
    r1 = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert r1.outcome == "cancelled"
    assert s.points.get(pid).status is PointStatus.INCONCLUSIVE


# --------------------------------------------------------------------------------------------
# 5. Points queued by Orange itself stay queued; user-queued points named in point_ids return
# --------------------------------------------------------------------------------------------


async def test_points_queued_by_orange_stay_queued_even_when_named_in_verify_job(
    workspace: Workspace,
) -> None:
    holder: dict[str, Any] = {"tripped": False}

    def trip_budget(call: AgentCall[Any]) -> None:
        if not holder["tripped"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["tripped"] = True
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=trip_budget), verify_mode="auto")
    # 1. Queued automatically by verify_mode = auto (actor=system:points)
    auto_pid = s.points.add_user_point(
        "Auto-queued point",
        hypothesis="Improves exact match by 2 points.",
        method="Compare on HotpotQA.",
        dataset="HotpotQA",
    ).id
    assert s.points.get(auto_pid).status is PointStatus.QUEUED

    # 2. Queued by an exploration (actor=system:explore, reason=selected)
    explore_pid = _candidate(s, title="Queued by exploration")
    explore_job = s.jobs.create("explore", {}, actor=Actor.user())
    s.points.transition(
        explore_pid,
        Action.ENQUEUE,
        actor=Actor.system("explore"),
        reason="selected",
        idem=f"{explore_job.id}:a0:r1:select:enqueue:{explore_pid}",
    )
    assert s.points.get(explore_pid).status is PointStatus.QUEUED

    # 3. Queued by another verify job (actor=system:verify), even after that other job failed
    other_job_pid = _candidate(s, title="Queued by earlier verify job")
    earlier = s.jobs.create("verify", {"point_ids": [other_job_pid]}, actor=Actor.user())
    _request_verification(s, other_job_pid, f"{earlier.id}:a0:v0:request")
    s.jobs.set_state(earlier.id, JobState.FAILED, reason="transient", actor=Actor.system("explore"))
    assert s.points.get(other_job_pid).status is PointStatus.QUEUED

    # 4. Queued by a chat agent tool (actor=agent:chat)
    agent_pid = _candidate(s, title="Queued by chat agent")
    s.points.request_verification(agent_pid, actor=Actor.agent("chat"))
    assert s.points.get(agent_pid).status is PointStatus.QUEUED

    all_pids = [auto_pid, explore_pid, other_job_pid, agent_pid]
    job = s.jobs.create("verify", {"point_ids": all_pids}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id}

    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=all_pids)
    )
    assert res.outcome == "paused" and res.reason == "budget"

    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())

    for pid in all_pids:
        assert s.points.get(pid).status is PointStatus.QUEUED


@pytest.mark.parametrize("cancel_when", ["pending", "running", "budget_paused"])
@pytest.mark.parametrize(
    ("setup_kind", "expected_status", "stale_reasons"),
    [
        ("candidate", PointStatus.CANDIDATE, ()),
        ("unverified", PointStatus.UNVERIFIED, ()),
        ("inconclusive", PointStatus.INCONCLUSIVE, ()),
        ("verified_stale", PointStatus.VERIFIED, ("direction_changed", "point_edited")),
        ("verified_stale_bare", PointStatus.VERIFIED, ()),
    ],
)
async def test_user_queued_point_named_in_verify_job_restored_on_cancel(
    workspace: Workspace,
    cancel_when: str,
    setup_kind: str,
    expected_status: PointStatus,
    stale_reasons: tuple[str, ...],
) -> None:
    """CLI / web sequence: the user queues the point first (``actor.kind == 'user'``), then starts
    a verify job naming it in ``point_ids``; cancelling the job returns the point to its status and
    stale reasons from before that user request."""
    holder: dict[str, Any] = {"triggered": False}

    def on_call(call: AgentCall[Any]) -> None:
        if holder["triggered"] or not call.prompt_ref.startswith("novelty_critic.screen"):
            return
        holder["triggered"] = True
        if cancel_when == "running":
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())
        elif cancel_when == "budget_paused":
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=on_call), verify_mode="manual")
    if setup_kind == "candidate":
        pid = _candidate(s)
    elif setup_kind == "unverified":
        pid = s.points.add_user_point(
            "User idea queued by CLI",
            hypothesis="Improves accuracy by 2 points.",
            method="Run baseline comparison.",
            dataset="HotpotQA",
        ).id
    elif setup_kind == "inconclusive":
        pid = _concluded(s, "inconclusive")
    elif setup_kind == "verified_stale":
        pid = _concluded(s, "verified", stale=True, stale_reasons=stale_reasons)
    else:
        pid = _concluded(s, "verified", stale=True, stale_reasons=())

    before = s.points.get(pid)
    assert before.status is expected_status

    # User queues the point first (as POST .../points/{pid}/verify does)
    queued = s.points.request_verification(pid, actor=Actor.user("cli"))
    assert queued.status is PointStatus.QUEUED
    assert queued.flags.stale is False

    # Then creates the verify job naming the point (as POST .../points:verify does)
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user("cli"))
    holder |= {"s": s, "job_id": job.id}

    if cancel_when == "pending":
        assert s.jobs.get(job.id).state is JobState.PENDING
        report_stopped_job(s, job.id, outcome="cancelled", reason="user")
        s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    elif cancel_when == "running":
        res = await verify_pipeline(
            AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
        )
        assert res.outcome == "cancelled"
    else:
        paused = await verify_pipeline(
            AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
        )
        assert paused.outcome == "paused" and paused.reason == "budget"
        assert s.points.get(pid).status is PointStatus.QUEUED
        report_stopped_job(s, job.id, outcome="cancelled", reason="user")
        s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())

    assert s.jobs.get(job.id).state is JobState.CANCELLED
    after = s.points.get(pid)
    assert after.status is expected_status
    assert after.scores == before.scores
    assert after.venue_fit == before.venue_fit
    assert after.reasoning_reviews == before.reasoning_reviews
    assert after.conclusion == before.conclusion
    assert after.flags.stale is before.flags.stale
    assert after.flags.stale_reasons == before.flags.stale_reasons
    assert after.history[-1].action == "dequeue" and after.history[-1].reason == "verify_cancelled"


async def test_user_queued_point_finished_by_job_then_requeued_stays_queued_on_cancel(
    workspace: Workspace,
) -> None:
    holder: dict[str, Any] = {"tripped": False}

    def trip_on_second(call: AgentCall[Any]) -> None:
        pid = call.attribution.point_id if call.attribution else None
        if not holder["tripped"] and pid == holder["p2"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["tripped"] = True
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    # Split reasoning on p1 -> finishes as inconclusive; then trips budget on p2
    s = _setup(
        workspace,
        runtime=_make_runtime(reason_sequence=[True, False], on_call=trip_on_second),
        verify_mode="manual",
    )
    p1 = _candidate(s, title="Finishes inconclusive")
    p2 = _candidate(s, title="Unfinished candidate")
    s.points.request_verification(p1, actor=Actor.user("cli"))
    s.points.request_verification(p2, actor=Actor.user("cli"))
    job = s.jobs.create("verify", {"point_ids": [p1, p2]}, actor=Actor.user("cli"))
    holder |= {"s": s, "job_id": job.id, "p2": p2}

    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[p1, p2])
    )
    assert res.outcome == "paused" and res.reason == "budget"
    assert s.points.get(p1).status is PointStatus.INCONCLUSIVE
    assert s.points.get(p2).status is PointStatus.QUEUED

    # User re-queues p1 after this job already finished it, then cancels the paused job
    s.points.request_verification(p1, actor=Actor.user("cli"))
    assert s.points.get(p1).status is PointStatus.QUEUED

    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())

    assert s.points.get(p1).status is PointStatus.QUEUED  # already finished by this job -> untouched
    assert s.points.get(p2).status is PointStatus.CANDIDATE  # unfinished -> restored


async def test_abandoned_mid_verify_aborts_own_verifying_point_and_respects_prior_queue(
    workspace: Workspace,
) -> None:
    s = _setup(workspace, verify_mode="auto")
    auto_pid = s.points.add_user_point("Auto point", hypothesis="h", method="m").id
    own_pid = _candidate(s, title="Job-queued point")
    user_pid = _candidate(s, title="User-queued point")
    s.points.request_verification(user_pid, actor=Actor.user("cli"))

    job = s.jobs.create("verify", {"point_ids": [auto_pid, own_pid, user_pid]}, actor=Actor.user())
    # Simulate the job having queued own_pid and left all three in VERIFYING before external cancellation
    _request_verification(s, auto_pid, f"{job.id}:a0:v0:request")
    _request_verification(s, own_pid, f"{job.id}:a0:v1:request")
    _request_verification(s, user_pid, f"{job.id}:a0:v2:request")
    s.points.transition(auto_pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{job.id}:a0:v0:{auto_pid}:begin")
    s.points.transition(own_pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{job.id}:a0:v1:{own_pid}:begin")
    s.points.transition(user_pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{job.id}:a0:v2:{user_pid}:begin")

    report_stopped_job(s, job.id, outcome="cancelled", reason="jobs.orphan_abandoned")
    assert s.points.get(auto_pid).status is PointStatus.QUEUED  # aborted back to queue, stays queued
    assert s.points.get(own_pid).status is PointStatus.CANDIDATE  # aborted AND dequeued back to candidate
    assert s.points.get(user_pid).status is PointStatus.CANDIDATE  # user-queued + named -> aborted AND dequeued


# --------------------------------------------------------------------------------------------
# 6. Another live job verifying the point -> not touched
# --------------------------------------------------------------------------------------------


async def test_point_verifying_or_held_by_another_live_job_is_not_touched(workspace: Workspace) -> None:
    s = _setup(workspace, verify_mode="manual")
    p_verifying = _candidate(s, title="Taken by live verifier")
    p_live_queued = _candidate(s, title="Held by live verify job")

    j1 = s.jobs.create("verify", {"point_ids": [p_verifying, p_live_queued]}, actor=Actor.user())
    _request_verification(s, p_verifying, f"{j1.id}:a0:v0:request")
    _request_verification(s, p_live_queued, f"{j1.id}:a0:v1:request")
    s.jobs.set_state(j1.id, JobState.RUNNING, actor=Actor.system("explore"))
    s.jobs.set_state(j1.id, JobState.PAUSED, reason="budget", actor=Actor.system("explore"))

    # Another live job j2 starts verifying p_verifying and holds p_live_queued
    j2 = s.jobs.create("verify", {"point_ids": [p_verifying, p_live_queued]}, actor=Actor.user())
    s.jobs.set_state(j2.id, JobState.RUNNING, actor=Actor.system("explore"))
    s.points.transition(
        p_verifying, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{j2.id}:a0:v0:{p_verifying}:begin"
    )
    rev_verifying = s.points.get(p_verifying).revision
    rev_queued = s.points.get(p_live_queued).revision

    report_stopped_job(s, j1.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j1.id, Control.CANCEL, actor=Actor.user())

    assert s.points.get(p_verifying).status is PointStatus.VERIFYING
    assert s.points.get(p_verifying).revision == rev_verifying
    assert s.points.get(p_live_queued).status is PointStatus.QUEUED
    assert s.points.get(p_live_queued).revision == rev_queued


@pytest.mark.parametrize("other_state", [JobState.PENDING, JobState.RUNNING, JobState.PAUSED])
async def test_second_live_verify_job_naming_user_queued_point_keeps_it_queued_until_both_cancel(
    workspace: Workspace, other_state: JobState
) -> None:
    s = _setup(workspace, verify_mode="manual")
    pid = _candidate(s, title="Shared between two verify jobs")
    s.points.request_verification(pid, actor=Actor.user("cli"))
    rev_queued = s.points.get(pid).revision

    j1 = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user("cli"))
    j2 = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user("cli"))
    if other_state is JobState.RUNNING:
        s.jobs.set_state(j2.id, JobState.RUNNING, actor=Actor.system("explore"))
    elif other_state is JobState.PAUSED:
        s.jobs.set_state(j2.id, JobState.RUNNING, actor=Actor.system("explore"))
        s.jobs.set_state(j2.id, JobState.PAUSED, reason="budget", actor=Actor.system("explore"))

    # Cancel j1 while j2 is still live -> pid is not touched
    report_stopped_job(s, j1.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j1.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(j1.id).state is JobState.CANCELLED
    assert s.points.get(pid).status is PointStatus.QUEUED
    assert s.points.get(pid).revision == rev_queued

    # Once j2 is also cancelled (j1 is terminal), pid returns to candidate
    if other_state is JobState.RUNNING:
        _cancel_job(s, j2.id, f"{j2.id}:a0:cancelled")
    else:
        report_stopped_job(s, j2.id, outcome="cancelled", reason="user")
        s.jobs.request_control(j2.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(j2.id).state is JobState.CANCELLED
    assert s.points.get(pid).status is PointStatus.CANDIDATE


async def test_requeued_after_job_already_cancelled_is_never_dequeued_on_retry(
    workspace: Workspace,
) -> None:
    s = _setup(workspace, verify_mode="manual")
    pid = _candidate(s, title="Queued only after earlier job cancelled")
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user("cli"))
    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    assert s.jobs.get(job.id).state is JobState.CANCELLED
    assert s.points.get(pid).status is PointStatus.CANDIDATE

    # Later user queues pid (e.g. for an exploration)
    s.points.request_verification(pid, actor=Actor.user("cli"))
    assert s.points.get(pid).status is PointStatus.QUEUED

    # Re-running release on the already-cancelled job must never touch the later queue request
    assert _release_verify_queue(s, job.id) == []
    assert s.points.get(pid).status is PointStatus.QUEUED


# --------------------------------------------------------------------------------------------
# 7. Idempotency (double cancel, crash midway) & exploration unchanged
# --------------------------------------------------------------------------------------------


async def test_double_cancel_and_crash_midway_change_nothing_twice(workspace: Workspace) -> None:
    s = _setup(workspace, verify_mode="manual")
    p1 = _candidate(s, title="First")
    p2 = _candidate(s, title="Second")
    job = s.jobs.create("verify", {"point_ids": [p1, p2]}, actor=Actor.user())
    _request_verification(s, p1, f"{job.id}:a0:v0:request")
    _request_verification(s, p2, f"{job.id}:a0:v1:request")

    # Simulate a crash after p1 was dequeued (idem written for p1 only), before p2
    s.points.transition(
        p1,
        Action.DEQUEUE,
        actor=Actor.system("verify"),
        reason="verify_cancelled",
        idem=f"{job.id}:cancel_dequeue:{p1}",
        queued_from=PointStatus.CANDIDATE,
    )
    # Even if p1 is re-queued by the user in the meantime, retrying job's cancel must not touch p1
    s.points.transition(p1, Action.ENQUEUE, actor=Actor.user())
    assert s.points.get(p1).status is PointStatus.QUEUED
    assert s.points.get(p2).status is PointStatus.QUEUED

    released = _release_verify_queue(s, job.id)
    assert released == [p2]
    assert s.points.get(p1).status is PointStatus.QUEUED  # untouched because p1's cancel_dequeue idem exists
    assert s.points.get(p2).status is PointStatus.CANDIDATE

    # Cancelling again (through report_stopped_job and _cancel_job) writes nothing new for points
    seq_before = workspace.events.last_seq
    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    assert workspace.events.last_seq == seq_before
    _cancel_job(s, job.id, f"{job.id}:a0:cancelled")
    seq_after_cancel = workspace.events.last_seq
    _cancel_job(s, job.id, f"{job.id}:a0:cancelled")
    assert workspace.events.last_seq == seq_after_cancel


async def test_cancelled_exploration_keeps_present_behaviour(workspace: Workspace) -> None:
    s = _setup(workspace, verify_mode="manual", depth="quick")
    # Run an exploration in manual verify_mode so it creates & enqueues candidates without verifying them
    job = s.jobs.create("explore", {}, actor=Actor.user())
    res = await explore_pipeline(
        AutoAnswerJobContext(s, job.id), s, ExploreParams(job_id=job.id, max_rounds=1, depth="quick")
    )
    assert res.outcome == "done"
    queued_before = [p.id for p in s.points.all() if p.status is PointStatus.QUEUED]
    assert queued_before

    # Cancelling an exploration (via report_stopped_job / _cancel_job) never dequeues its points
    job2 = s.jobs.create("explore", {}, actor=Actor.user())
    s.points.transition(queued_before[0], Action.DEQUEUE, actor=Actor.user())
    s.points.transition(
        queued_before[0], Action.ENQUEUE, actor=Actor.system("explore"), reason="selected", idem=f"{job2.id}:a0:r1:select:enqueue:{queued_before[0]}"
    )
    report_stopped_job(s, job2.id, outcome="cancelled", reason="user")
    _cancel_job(s, job2.id, f"{job2.id}:a0:cancelled")
    for pid in queued_before:
        assert s.points.get(pid).status is PointStatus.QUEUED


# --------------------------------------------------------------------------------------------
# 8. Durable replay: old recording without verify_stage_cancel & double execution of cancel
# --------------------------------------------------------------------------------------------


async def test_replay_without_verify_stage_cancel_key_keeps_old_step_sequence(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    s = _setup(workspace, runtime=_make_runtime())
    pid = _candidate(s)
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid])
    rec = RecordingJobContext(s, job.id)
    first = await verify_pipeline(rec, s, params)
    assert first.outcome == "done"
    assert any(name.endswith(":cancel") for name in rec.steps)

    # Strip verify_stage_cancel and all :cancel steps to simulate a run recorded before this change
    old_records = []
    for kind, name, value in rec.records:
        if kind == "step" and name.endswith(":cancel"):
            continue
        if kind == "step" and name == "verify:settings" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k != "verify_stage_cancel"}
        old_records.append((kind, name, value))

    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(old_records, job.id, workspace.id)
    second = await verify_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert not any(name.endswith(":cancel") for name in replay.steps)
    assert replay.exhausted


async def test_double_execution_of_cancelled_verify_writes_dequeue_once(workspace: Workspace) -> None:
    holder: dict[str, Any] = {"cancelled": False}

    def cancel_on_screen(call: AgentCall[Any]) -> None:
        if not holder["cancelled"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["cancelled"] = True
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())

    s = _setup(workspace, runtime=_make_runtime(on_call=cancel_on_screen))
    pid = _candidate(s)
    job = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user())
    holder |= {"s": s, "job_id": job.id}

    res = await verify_pipeline(
        DoubleExecJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )
    assert res.outcome == "cancelled"
    assert s.points.get(pid).status is PointStatus.CANDIDATE
    dequeues = [
        e
        for e in workspace.events.iter_events()
        if e.type == "point.transitioned" and e.subject == pid and e.data.get("action") == "dequeue"
    ]
    assert len(dequeues) == 1


# --------------------------------------------------------------------------------------------
# 9. Live exploration protection (only when it really verifies queued points)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("explore_state", [JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT])
async def test_live_auto_exploration_protects_queued_point_from_verify_cancel(
    workspace: Workspace, explore_state: JobState
) -> None:
    s = _setup(workspace, verify_mode="auto")
    user_pid = _candidate(s, title="User-queued point with live auto exploration")
    own_pid = _candidate(s, title="Job-verifying point with live auto exploration")
    s.points.request_verification(user_pid, actor=Actor.user("cli"))
    rev_user = s.points.get(user_pid).revision

    explore = s.jobs.create("explore", {}, actor=Actor.user())
    if explore_state in (JobState.RUNNING, JobState.WAITING_INPUT):
        s.jobs.set_state(explore.id, JobState.RUNNING, actor=Actor.system("explore"))
        s.jobs.progress(
            explore.id,
            {"round": 1, "phase": "exploring", "verify_mode": "auto"},
            idem=f"{explore.id}:a0:progress:auto",
        )
    if explore_state is JobState.WAITING_INPUT:
        s.jobs.set_state(explore.id, JobState.WAITING_INPUT, reason="question:Q1", actor=Actor.system("explore"))

    verify = s.jobs.create("verify", {"point_ids": [user_pid, own_pid]}, actor=Actor.user("cli"))
    _request_verification(s, own_pid, f"{verify.id}:a0:v1:request")
    s.points.transition(
        own_pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{verify.id}:a0:v1:{own_pid}:begin"
    )

    report_stopped_job(s, verify.id, outcome="cancelled", reason="user")
    s.jobs.request_control(verify.id, Control.CANCEL, actor=Actor.user())

    # User-queued point stays queued untouched; job's own verifying point is aborted to queued and stays queued
    assert s.points.get(user_pid).status is PointStatus.QUEUED
    assert s.points.get(user_pid).revision == rev_user
    assert s.points.get(own_pid).status is PointStatus.QUEUED


@pytest.mark.parametrize("explore_state", [JobState.PENDING, JobState.RUNNING])
async def test_live_manual_exploration_does_not_protect_queued_point_on_verify_cancel(
    workspace: Workspace, explore_state: JobState
) -> None:
    s = _setup(workspace, verify_mode="manual")
    pid = _candidate(s, title="User-queued point with manual exploration")
    s.points.request_verification(pid, actor=Actor.user("cli"))

    explore = s.jobs.create("explore", {}, actor=Actor.user())
    if explore_state is JobState.RUNNING:
        s.jobs.set_state(explore.id, JobState.RUNNING, actor=Actor.system("explore"))
        s.jobs.progress(
            explore.id,
            {"round": 1, "phase": "exploring", "verify_mode": "manual"},
            idem=f"{explore.id}:a0:progress:manual",
        )

    verify = s.jobs.create("verify", {"point_ids": [pid]}, actor=Actor.user("cli"))
    report_stopped_job(s, verify.id, outcome="cancelled", reason="user")
    s.jobs.request_control(verify.id, Control.CANCEL, actor=Actor.user())

    # Exploration is in manual verify_mode so it does not verify queued points -> point goes back
    assert s.points.get(pid).status is PointStatus.CANDIDATE


async def test_running_exploration_uses_its_own_recorded_verify_mode_when_config_changes(
    workspace: Workspace,
) -> None:
    # 1. Running exploration started with verify_mode="auto", then config flips to "manual": still protects
    s = _setup(workspace, verify_mode="auto")
    p_keep = _candidate(s, title="Protected by auto-started exploration")
    explore = s.jobs.create("explore", {}, actor=Actor.user())
    s.jobs.set_state(explore.id, JobState.RUNNING, actor=Actor.system("explore"))
    s.jobs.progress(
        explore.id,
        {"round": 1, "phase": "exploring", "verify_mode": "auto"},
        idem=f"{explore.id}:a0:progress:auto",
    )
    cfg = workspace.config.model_copy(deep=True)
    cfg.points.verify_mode = "manual"
    workspace.save_config(cfg)

    s.points.request_verification(p_keep, actor=Actor.user("cli"))
    j1 = s.jobs.create("verify", {"point_ids": [p_keep]}, actor=Actor.user("cli"))
    report_stopped_job(s, j1.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j1.id, Control.CANCEL, actor=Actor.user())
    assert s.points.get(p_keep).status is PointStatus.QUEUED

    # End first exploration, start a manual one, then flip config to "auto": must NOT protect
    s.jobs.set_state(explore.id, JobState.COMPLETED, actor=Actor.system("explore"))
    p_release = _candidate(s, title="Not protected by manual-started exploration")
    explore2 = s.jobs.create("explore", {}, actor=Actor.user())
    s.jobs.set_state(explore2.id, JobState.RUNNING, actor=Actor.system("explore"))
    s.jobs.progress(
        explore2.id,
        {"round": 1, "phase": "exploring", "verify_mode": "manual"},
        idem=f"{explore2.id}:a0:progress:manual",
    )
    cfg = workspace.config.model_copy(deep=True)
    cfg.points.verify_mode = "auto"
    workspace.save_config(cfg)

    s.points.request_verification(p_release, actor=Actor.user("cli"))
    j2 = s.jobs.create("verify", {"point_ids": [p_release]}, actor=Actor.user("cli"))
    report_stopped_job(s, j2.id, outcome="cancelled", reason="user")
    s.jobs.request_control(j2.id, Control.CANCEL, actor=Actor.user())
    assert s.points.get(p_release).status is PointStatus.CANDIDATE


# --------------------------------------------------------------------------------------------
# 10. Archive followed by restore round trip back to queued (and genuine exits stay protected)
# --------------------------------------------------------------------------------------------


async def test_archive_restore_round_trip_still_releases_point_and_protects_purge_and_exits(
    workspace: Workspace,
) -> None:
    s = _setup(workspace, verify_mode="manual")
    p_job = _candidate(s, title="Job-queued then archived and restored")
    p_user_stale = _concluded(s, "verified", stale=True, stale_reasons=("direction_changed",), title="User-queued stale")
    p_verifying = _candidate(s, title="Verifying then archived and restored")
    p_archived = _candidate(s, title="Archived and never restored")
    p_purged = _candidate(s, title="Archived and purged")
    p_exited = _candidate(s, title="Dequeued then auto-requeued")

    s.points.request_verification(p_user_stale, actor=Actor.user("cli"))
    job = s.jobs.create(
        "verify",
        {"point_ids": [p_job, p_user_stale, p_verifying, p_archived, p_purged, p_exited]},
        actor=Actor.user("cli"),
    )
    _request_verification(s, p_job, f"{job.id}:a0:v0:request")
    _request_verification(s, p_verifying, f"{job.id}:a0:v2:request")
    s.points.transition(
        p_verifying, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{job.id}:a0:v2:{p_verifying}:begin"
    )
    _request_verification(s, p_archived, f"{job.id}:a0:v3:request")
    _request_verification(s, p_purged, f"{job.id}:a0:v4:request")
    _request_verification(s, p_exited, f"{job.id}:a0:v5:request")

    # Archive + restore round trips back to queued
    s.points.archive(p_job, "oops", actor=Actor.user())
    s.points.restore(p_job, actor=Actor.user())
    assert s.points.get(p_job).status is PointStatus.QUEUED

    s.points.archive(p_user_stale, "oops", actor=Actor.user())
    s.points.archive(p_user_stale, "a better reason", actor=Actor.user())  # changing the reason is no exit
    s.points.restore(p_user_stale, actor=Actor.user())
    assert s.points.get(p_user_stale).status is PointStatus.QUEUED

    s.points.archive(p_verifying, "oops", actor=Actor.user())
    s.points.restore(p_verifying, actor=Actor.user())
    assert s.points.get(p_verifying).status is PointStatus.QUEUED

    # Stays archived / purged
    s.points.archive(p_archived, "done", actor=Actor.user())
    s.points.archive(p_purged, "drop", actor=Actor.user())
    s.points.purge(p_purged, actor=Actor.user())

    # Genuine exit from queue, then re-queued by Orange (exploration) -> must stay queued
    s.points.transition(p_exited, Action.DEQUEUE, actor=Actor.user())
    s.points.archive(p_exited, "temp", actor=Actor.user())
    s.points.restore(p_exited, actor=Actor.user())
    assert s.points.get(p_exited).status is PointStatus.CANDIDATE
    s.points.transition(p_exited, Action.ENQUEUE, actor=Actor.system("explore"), reason="selected")
    assert s.points.get(p_exited).status is PointStatus.QUEUED

    report_stopped_job(s, job.id, outcome="cancelled", reason="user")
    s.jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())

    assert s.points.get(p_job).status is PointStatus.CANDIDATE
    restored_stale = s.points.get(p_user_stale)
    assert restored_stale.status is PointStatus.VERIFIED
    assert restored_stale.flags.stale is True
    assert restored_stale.flags.stale_reasons == ["direction_changed"]
    assert s.points.get(p_verifying).status is PointStatus.CANDIDATE
    assert s.points.get(p_archived).status is PointStatus.ARCHIVED
    assert not s.points.exists(p_purged)
    assert s.points.get(p_exited).status is PointStatus.QUEUED


# --------------------------------------------------------------------------------------------
# 11. Single event-log read per release (not once per point)
# --------------------------------------------------------------------------------------------


async def test_release_verify_queue_reads_event_log_once_for_batch(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _setup(workspace, verify_mode="manual")
    pids: list[str] = []
    for i in range(15):
        if i % 3 == 0:
            pid = _concluded(s, "verified", stale=True, stale_reasons=("direction_changed",), title=f"Stale {i}")
            s.points.request_verification(pid, actor=Actor.user("cli"))
        else:
            pid = _candidate(s, title=f"Candidate {i}")
        pids.append(pid)

    job = s.jobs.create("verify", {"point_ids": pids}, actor=Actor.user("cli"))
    for i, pid in enumerate(pids):
        if i % 3 != 0:
            _request_verification(s, pid, f"{job.id}:a0:v{i}:request")
        if i == 1:
            s.points.transition(
                pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{job.id}:a0:v{i}:{pid}:begin"
            )

    orig_effective = workspace.events.effective_events
    orig_iter = workspace.events.iter_events
    seq_before = workspace.events.last_seq
    counts = {"effective": 0, "history_reads": 0}

    def counted_effective(since_seq: int = 0) -> Any:
        counts["effective"] += 1
        return orig_effective(since_seq)

    def counted_iter(since_seq: int = 0) -> Any:
        if since_seq < seq_before:
            counts["history_reads"] += 1
        return orig_iter(since_seq)

    monkeypatch.setattr(workspace.events, "effective_events", counted_effective)
    monkeypatch.setattr(workspace.events, "iter_events", counted_iter)

    released = _release_verify_queue(s, job.id)
    assert len(released) == 15
    assert counts["effective"] == 1
    assert counts["history_reads"] == 1
    for i, pid in enumerate(pids):
        point = s.points.get(pid)
        if i % 3 == 0:
            assert point.status is PointStatus.VERIFIED
            assert point.flags.stale is True
            assert point.flags.stale_reasons == ["direction_changed"]
        else:
            assert point.status is PointStatus.CANDIDATE


# --------------------------------------------------------------------------------------------
# 12. Cancel after the last paid call keeps the verdict and stops before the next point
# --------------------------------------------------------------------------------------------


async def test_cancel_after_last_paid_call_keeps_verdict_and_stops_before_next_point(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder: dict[str, Any] = {}

    async def assess_then_cancel(s_arg: Any, payload: dict[str, Any]) -> dict[str, Any]:
        version = s_arg.venues.get(payload["target"]).profile_version
        # Cancel arrives after the last paid call of p1 has completed
        if payload["point_id"] == holder["p1"]:
            holder["s"].jobs.request_control(holder["job_id"], Control.CANCEL, actor=Actor.user())
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    monkeypatch.setattr(pipelines, "_assess_venue", assess_then_cancel)
    s = _setup(workspace, runtime=_make_runtime(), verify_mode="manual")
    p1 = _candidate(s, title="Finished before cancel takes effect")
    p2 = _candidate(s, title="Not started after cancel")
    s.points.request_verification(p1, actor=Actor.user("cli"))
    s.points.request_verification(p2, actor=Actor.user("cli"))

    job = s.jobs.create("verify", {"point_ids": [p1, p2]}, actor=Actor.user("cli"))
    holder |= {"s": s, "job_id": job.id, "p1": p1}

    rec = RecordingJobContext(s, job.id)
    res = await verify_pipeline(rec, s, VerifyParams(job_id=job.id, point_ids=[p1, p2]))
    assert res.outcome == "cancelled"
    assert s.jobs.get(job.id).state is JobState.CANCELLED
    assert not any(name.endswith(":finish:cancel") for name in rec.steps)

    # p1 had every paid call completed -> its verdict is stored and kept
    p1_after = s.points.get(p1)
    assert p1_after.status is PointStatus.VERIFIED
    assert p1_after.venue_fit and p1_after.venue_fit[0].level.value == "meets"
    # Cancel took effect before p2 -> p2 returns to candidate
    assert s.points.get(p2).status is PointStatus.CANDIDATE
