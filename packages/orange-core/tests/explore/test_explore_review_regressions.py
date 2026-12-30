"""Regression tests for reviewed bugs of the exploration engine (one test per bug).

* waiting on a question another job asked registers the job as a waiter (answer delivery);
* a cancelled scope / clarification question is asked again instead of blocking the direction;
* a scope answer naming no sub-direction selects nothing, is kept as a note and is asked again;
* pause / cancel requested while pending or waiting survive the job becoming running;
* the exploration time window starts after the direction gate;
* a point being verified by another live job is not verified twice; stranded points are taken over;
* any error during verification returns the point to the queue;
* the venue save rule looks past the primary target at quick depth;
* ``cards_per_explorer`` is clamped to the output schema;
* invented work keys in free text are scrubbed;
* ``job.progress`` agents carry a stable ``activity_key``.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from orange_core.config import VenueTarget
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreParams, ScanParams, VerifyParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.direction import means_all
from orange_core.explore.pipelines import (
    _verification_queue,
    explore_pipeline,
    scan_pipeline,
    verify_pipeline,
)
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import Answer, Control, JobCancelled, JobState
from orange_core.points import Action, PointStatus
from orange_core.questions import QuestionStatus
from orange_core.runtime_api import AgentCall, AgentResult
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

from .review_answers import review_answer

COARSE = "Retrieval-augmented generation"
DETAILED = (
    "Improve retrieval-augmented generation with a transformer model on the HotpotQA dataset using one GPU."
)
FAKE_KEY = "doi:10.9999/invented.2025.001"


def _services(
    workspace: Workspace,
    *,
    runtime: Any = None,
    targets: list[VenueTarget] | None = None,
    cards_per_explorer: int | None = None,
) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = targets if targets is not None else [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    if cards_per_explorer is not None:
        cfg.explore.cards_per_explorer = cards_per_explorer
    workspace.save_config(cfg)
    return make_demo_services(workspace, runtime=runtime)


def _user_point(
    s: Any, title: str = "Self-consistency voting for multi-hop questions on HotpotQA data"
) -> str:
    p = s.points.add_user_point(
        title,
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
    )
    return str(p.id)


class CancelWhileWaiting(AutoAnswerJobContext):
    """The user cancels the job while it waits for an answer."""

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        self.waited.append(question_id)
        self.services.jobs.request_control(self.job_id, Control.CANCEL, actor=Actor.user())
        raise JobCancelled("cancel requested")


class WaiterSpy(AutoAnswerJobContext):
    """Records the question's waiters when the job starts waiting."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.job_ids_at_wait: dict[str, list[str]] = {}
        self.blocking_for_job: list[str] = []

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        self.job_ids_at_wait[question_id] = list(self.services.questions.get(question_id).job_ids)
        self.blocking_for_job = [q.id for q in self.services.questions.open_blocking_for_job(self.job_id)]
        return await super().wait_for_answer(question_id, timeout_s)


# --------------------------------------------------------------------------------------------
# direction gate: waiters, cancelled questions, unclear scope answers
# --------------------------------------------------------------------------------------------


async def test_exploration_joins_the_scope_question_of_a_scan_job(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    scan_job = s.jobs.create("scan", {}, actor=Actor.user())
    scanned = await scan_pipeline(AutoAnswerJobContext(s, scan_job.id), s, ScanParams(job_id=scan_job.id))
    assert scanned.question_id and s.questions.get(scanned.question_id).job_ids == [scan_job.id]

    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = WaiterSpy(s, job.id, answer=lambda q: "1")
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1))

    assert result.outcome == "done"
    assert job.id in ctx.job_ids_at_wait[scanned.question_id]
    assert scanned.question_id in ctx.blocking_for_job
    answered = [
        e
        for e in workspace.events.iter_events()
        if e.type == "question.answered" and e.subject == scanned.question_id
    ]
    assert job.id in answered[0].data["job_ids"]  # the server delivers the answer to this workflow


async def test_cancelled_scope_question_is_asked_again(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    first = s.jobs.create("explore", {}, actor=Actor.user())
    r1 = await explore_pipeline(
        CancelWhileWaiting(s, first.id), s, ExploreParams(job_id=first.id, max_rounds=1)
    )
    assert r1.outcome == "cancelled"
    old_qid = s.direction.get().scope_question_id
    assert old_qid and s.questions.get(old_qid).status is QuestionStatus.CANCELLED

    second = s.jobs.create("explore", {}, actor=Actor.user())

    class SelectInWeb(AutoAnswerJobContext):
        """The user ticks sub-directions in the web UI instead of answering in the inbox."""

        async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
            self.waited.append(question_id)
            view = self.services.direction.get()
            assert view.scope_question_id == question_id  # the new question replaced the cancelled one
            self.services.direction.select_subdirections(
                [view.subdirections[0].id], expected_revision=view.revision, actor=Actor.user("web")
            )
            return self.services.questions.get(question_id).to_job_answer()

    ctx = SelectInWeb(s, second.id)
    r2 = await explore_pipeline(ctx, s, ExploreParams(job_id=second.id, max_rounds=1))
    assert r2.outcome == "done", r2
    assert len(ctx.waited) == 1 and ctx.waited[0] != old_qid
    new_q = s.questions.get(ctx.waited[0])
    assert new_q.status is QuestionStatus.ANSWERED and second.id in new_q.job_ids
    assert new_q.options == s.questions.get(old_qid).options
    assert s.direction.get().selected == [s.direction.get().subdirections[0].id]
    reasked = [e for e in workspace.events.iter_events() if e.type == "direction.question_reasked"]
    assert [(e.data["item"], e.data["previous_question_id"]) for e in reasked] == [("scope", old_qid)]


async def test_cancelled_clarification_question_is_asked_again(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(DETAILED, expected_revision=0, actor=Actor.user())
    first = s.jobs.create("explore", {}, actor=Actor.user())
    await explore_pipeline(CancelWhileWaiting(s, first.id), s, ExploreParams(job_id=first.id, max_rounds=1))
    view = s.direction.get()
    assert view.kind == "detailed" and view.clarification_questions
    old = dict(view.clarification_questions)
    assert all(s.questions.get(q).status is QuestionStatus.CANCELLED for q in old.values())

    second = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = AutoAnswerJobContext(s, second.id, answer=lambda q: "Exact match on the HotpotQA dev set")
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=second.id, max_rounds=1))
    assert result.outcome == "done", result
    assert ctx.waited and not set(ctx.waited) & set(old.values())
    renewed = s.direction.get().clarification_questions
    assert set(renewed) == set(old) and set(renewed.values()) == set(ctx.waited)
    item = next(iter(old))
    assert s.questions.get(renewed[item]).text == s.questions.get(old[item]).text
    assert "Exact match on the HotpotQA dev set" in s.direction.clarifications_text()


async def test_scope_answer_naming_no_subdirection_is_asked_again(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    answers = iter(["none of these, focus on retrieval for long documents", "2"])
    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = AutoAnswerJobContext(s, job.id, answer=lambda q: next(answers))
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1))

    assert result.outcome == "done", result
    assert len(ctx.waited) == 2 and ctx.waited[0] != ctx.waited[1]
    view = s.direction.get()
    assert view.selected == [view.subdirections[1].id]  # not every sub-direction
    reask = s.questions.get(ctx.waited[1])
    assert "none of these" in reask.text and reask.options == s.questions.get(ctx.waited[0]).options
    assert view.scope_question_id == ctx.waited[1]
    # the unclear answer is kept as a clarification note for the explorers
    assert "focus on retrieval for long documents" in s.direction.clarifications_text()


def test_only_an_explicit_all_selects_every_subdirection(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    s.direction.record_scan(
        [{"title": "Long documents"}, {"title": "Multi-hop retrieval"}],
        text_sha256=s.direction.get().text_sha256 or "",
        job_id=None,
        queries=[],
        works=[],
        dropped_keys=[],
        overview="",
        locale="en",
        idem="t:scan",
    )
    qid = s.direction.get().scope_question_id
    assert s.direction.apply_scope_answer("whatever you think", None, question_id=qid, idem="t:a1") == []
    assert s.direction.get().selected == []
    chosen = s.direction.apply_scope_answer("All of them.", None, question_id=qid, idem="t:a2")
    assert chosen == [sd.id for sd in s.direction.get().subdirections]
    assert means_all("全部") and means_all("all") and not means_all("none of these")


# --------------------------------------------------------------------------------------------
# control and time window
# --------------------------------------------------------------------------------------------


class ControlWhileWaiting(AutoAnswerJobContext):
    def __init__(self, *args: Any, control: Control, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.request = control

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        self.services.jobs.request_control(self.job_id, self.request, actor=Actor.user())
        return await super().wait_for_answer(question_id, timeout_s)


async def test_pause_requested_while_waiting_is_honoured(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = ControlWhileWaiting(s, job.id, answer=lambda q: "1", control=Control.PAUSE)
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1))
    assert result.outcome == "paused" and result.rounds == 0
    assert s.jobs.get(job.id).state is JobState.PAUSED


async def test_cancel_requested_while_waiting_is_honoured(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = ControlWhileWaiting(s, job.id, answer=lambda q: "1", control=Control.CANCEL)
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1))
    assert result.outcome == "cancelled"
    assert s.jobs.get(job.id).state is JobState.CANCELLED


async def test_pause_requested_while_pending_is_honoured(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    s.jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())
    ctx = AutoAnswerJobContext(s, job.id, answer=lambda q: "1")
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, max_rounds=1))
    assert result.outcome == "paused" and result.rounds == 0
    assert s.questions.list() == [] and ctx.waited == []  # paused before any work (no scan, no question)


async def test_time_window_starts_after_the_direction_is_settled(workspace: Workspace) -> None:
    clock = {"now": datetime(2026, 11, 27, 22, 0, tzinfo=UTC)}

    class SlowUser(AutoAnswerJobContext):
        async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
            clock["now"] += timedelta(hours=10)  # answered the next morning
            return await super().wait_for_answer(question_id, timeout_s)

    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    ctx = SlowUser(s, job.id, answer=lambda q: "1", clock=lambda: clock["now"])
    result = await explore_pipeline(ctx, s, ExploreParams(job_id=job.id, hours=8, max_rounds=2))
    assert result.outcome == "done" and result.reason == "max_rounds" and result.rounds == 2


# --------------------------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------------------------


class NestedVerifyRuntime:
    """Runs a second verify job for the same point while the first one is in reasoning verification."""

    def __init__(self, inner: FakeRuntime) -> None:
        self.inner = inner
        self.services: Any = None
        self.nested: Any = None
        self.calls: list[tuple[str, str | None, str | None]] = []

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        prompt = call.prompt_ref.split("@", 1)[0]
        self.calls.append((prompt, call.attribution.point_id, call.attribution.job_id))
        if prompt == "judge.reasoning_review" and self.nested is None and self.services is not None:
            s = self.services
            pid = call.attribution.point_id
            other = s.jobs.create("verify", {}, actor=Actor.user())
            self.nested = await verify_pipeline(
                AutoAnswerJobContext(s, other.id), s, VerifyParams(job_id=other.id, point_ids=[pid])
            )
        return await self.inner.run(call)


async def test_point_being_verified_by_a_live_job_is_not_verified_twice(workspace: Workspace) -> None:
    runtime = NestedVerifyRuntime(FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.002))
    s = _services(workspace, runtime=runtime)
    runtime.services = s
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )

    assert runtime.nested is not None and runtime.nested.outcomes == {pid: "skipped"}
    assert result.outcomes[pid] in ("verified", "inconclusive", "below_bar", "rejected")
    by_job = Counter(j for prompt, p, j in runtime.calls if prompt == "judge.reasoning_review" and p == pid)
    assert set(by_job) == {job.id}
    history = [h.action for h in s.points.get(pid).history]
    assert history.count(Action.START_VERIFY.value) == 1 and Action.ABORT.value not in history


async def test_point_left_verifying_by_an_ended_job_is_taken_over(workspace: Workspace) -> None:
    s = _services(workspace)
    pid = _user_point(s)
    dead = s.jobs.create("verify", {}, actor=Actor.user())
    s.jobs.set_state(dead.id, JobState.RUNNING, actor=Actor.system("t"))
    s.points.transition(
        pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=f"{dead.id}:a0:v0:{pid}:begin"
    )
    live = s.jobs.create("verify", {}, actor=Actor.user())
    # while the owner is alive the point is not stranded
    assert _verification_queue(s, 10, live.id) == []
    s.jobs.set_state(dead.id, JobState.FAILED, reason="crash", actor=Actor.system("t"))
    assert _verification_queue(s, 10, live.id) == [pid]

    result = await verify_pipeline(
        AutoAnswerJobContext(s, live.id), s, VerifyParams(job_id=live.id, point_ids=[pid])
    )
    assert result.outcomes[pid] != "skipped"
    assert s.points.get(pid).status is not PointStatus.VERIFYING


class PromptBroken(OrangeError):
    code = "prompt.render_failed"


async def test_any_error_during_verification_returns_the_point_to_the_queue(workspace: Workspace) -> None:
    def handler(call: AgentCall[Any]) -> Any:
        if call.prompt_ref.startswith("judge.reasoning_review"):
            raise PromptBroken("variable missing")
        return demo_handler(call)

    s = _services(workspace, runtime=FakeRuntime(default=handler))
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )

    assert result.outcome == "failed" and result.reason == "prompt.render_failed"
    point = s.points.get(pid)
    assert point.status is PointStatus.QUEUED
    assert [h.reason for h in point.history if h.action == Action.ABORT.value] == ["verification_error"]
    assert pid in [p.id for p in s.points.verification_queue()]


def _venue_runtime(levels: dict[str, str], calls: list[str]) -> FakeRuntime:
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
            target = str(call.metadata.get("target_id"))
            calls.append(target)
            if prompt == "venue_assessor.simulated_review":
                level = levels[target]
                produced = {
                    **produced,
                    "level": level,
                    "missing": [] if level == "meets" else ["[DEMO] more"],
                }
        return produced

    return FakeRuntime(default=handler, usd_per_1k_tokens=0.002)


async def test_save_rule_considers_secondary_targets_at_quick_depth(workspace: Workspace) -> None:
    calls: list[str] = []
    runtime = _venue_runtime({"tier/ccf-a-ai-ml-conf": "below", "tier/ccf-b-ai-ml-conf": "meets"}, calls)
    targets = [
        VenueTarget(id="tier/ccf-b-ai-ml-conf", priority="secondary"),
        VenueTarget(id="tier/ccf-a-ai-ml-conf", priority="primary"),
    ]
    s = _services(workspace, runtime=runtime, targets=targets)
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )

    assert result.outcomes[pid] == "verified", result
    assessed = list(dict.fromkeys(calls))
    # primary first; ccf-a stays below for reasoning-only evidence, ccf-b (secondary) reaches the bar
    assert assessed == ["tier/ccf-a-ai-ml-conf", "tier/ccf-b-ai-ml-conf"]
    assert {v.target_id for v in s.points.get(pid).venue_fit} == set(assessed)


async def test_quick_depth_stops_assessing_once_the_save_rule_is_met(workspace: Workspace) -> None:
    calls: list[str] = []
    runtime = _venue_runtime({"tier/ccf-b-ai-ml-conf": "meets", "tier/ccf-c-ai-ml-conf": "meets"}, calls)
    targets = [
        VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="fallback"),
        VenueTarget(id="tier/ccf-b-ai-ml-conf", priority="primary"),
    ]
    s = _services(workspace, runtime=runtime, targets=targets)
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )
    assert result.outcomes[pid] == "verified"
    assert set(calls) == {"tier/ccf-b-ai-ml-conf"}  # the fallback target was not needed


async def test_the_evaluation_basis_reaches_the_judgment_record_canonically(workspace: Workspace) -> None:
    """``[venues] systems = ["jcr", "cas", "jcr"]``: the judges and the record see the canonical,
    deduplicated basis, and the record keeps the rank imported for the target."""
    from orange_core.venues.importers import import_csv

    import_csv(
        b"name,issn,tier\nJournal of Computational Physics,0021-9991,Q1\n", system="jcr", edition="JCR 2025"
    )
    calls: list[str] = []
    runtime = _venue_runtime({"venue/jcp": "meets"}, calls)
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.systems = ["jcr", "cas", "jcr"]
    workspace.save_config(cfg)
    s = _services(workspace, runtime=runtime, targets=[VenueTarget(id="venue/jcp")])
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid])
    )

    assert result.outcomes[pid] == "verified", result
    (verdict,) = s.points.get(pid).venue_fit
    assert verdict.record is not None
    assert verdict.record.systems == ["jcr", "cas2025"]
    imported = [r for r in verdict.record.ranks if r.origin == "import"]
    assert [(r.system, r.tier, r.edition) for r in imported] == [("jcr", "Q1", "JCR 2025")]
    prompts = [c.instructions + c.user_prompt for c in runtime.calls if c.prompt_ref.startswith("venue_assessor.")]
    assert prompts and all("[imported list]" in p for p in prompts)
    assert any("JCR 2025" in p for p in prompts)


# --------------------------------------------------------------------------------------------
# explorers, hallucinated keys, progress
# --------------------------------------------------------------------------------------------


async def test_cards_per_explorer_is_clamped_to_the_output_schema(workspace: Workspace) -> None:
    asked: list[int] = []

    def handler(call: AgentCall[Any]) -> Any:
        if call.prompt_ref.startswith("explorer."):
            m = re.search(r"at most (\d+) research idea cards", call.instructions)
            if m:
                asked.append(int(m.group(1)))
        return demo_handler(call)

    s = _services(
        workspace, runtime=FakeRuntime(default=handler, usd_per_1k_tokens=0.002), cards_per_explorer=8
    )
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    result = await explore_pipeline(
        AutoAnswerJobContext(s, job.id, answer=lambda q: "1"), s, ExploreParams(job_id=job.id, max_rounds=1)
    )
    assert result.outcome == "done" and asked and set(asked) == {5}
    assert not [f for f in workspace.state.memory.findings if f.kind == "explorer_failed"]


async def test_invented_keys_in_free_text_are_scrubbed(workspace: Workspace) -> None:
    def handler(call: AgentCall[Any]) -> Any:
        produced = demo_handler(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        if prompt == "judge.reasoning_review":
            produced = {
                **produced,
                "argument": f"As shown by [{FAKE_KEY}], the effect is known; the idea still holds.",
            }
        elif prompt.startswith("judge.score_v"):
            produced = {**produced, "rationale": f"Prior work [{FAKE_KEY}] covers most of this."}
        elif prompt == "novelty_critic.screen":
            produced = {**produced, "rationale": f"Close to {FAKE_KEY}, but different data."}
        return produced

    s = _services(workspace, runtime=FakeRuntime(default=handler, usd_per_1k_tokens=0.002))
    pid = _user_point(s)
    job = s.jobs.create("verify", {}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    point = s.points.get(pid)
    assert FAKE_KEY not in point.model_dump_json()
    assert point.reasoning_reviews and all(
        "[unverified reference removed]" in r.rationale for r in point.reasoning_reviews
    )
    judges = [j for score in point.scores.values() for j in score.judges]
    assert judges and all("[unverified reference removed]" in j.rationale for j in judges)
    assert [f for f in workspace.state.memory.findings if f.kind == "hallucinated_keys" and f.point_id == pid]


async def test_progress_agents_carry_a_stable_activity_key(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    await explore_pipeline(
        AutoAnswerJobContext(s, job.id, answer=lambda q: "1"), s, ExploreParams(job_id=job.id, max_rounds=1)
    )
    agents = [
        a
        for e in workspace.events.iter_events()
        if e.type == "job.progress"
        for a in e.data["progress"].get("agents", [])
    ]
    assert agents and all(a.get("activity_key") and a.get("activity") for a in agents)
    assert {"exploring", "screening", "scoring"} <= {a["activity_key"] for a in agents}
