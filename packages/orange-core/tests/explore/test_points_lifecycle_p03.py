"""p03 engine parts: re-scoring legacy points, a point's own budget pausing only that point, the
literature watch, and the pure helpers behind them (plan §5.2, §5.6, §5.20)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from orange_core.config import LiteratureSection, VenueTarget
from orange_core.errors import BudgetExceeded
from orange_core.events import Actor
from orange_core.explore.contracts import RescoreParams, VerifyParams
from orange_core.explore.demo import demo_handler, demo_literature
from orange_core.explore.pipelines import (
    _literature_watch,
    _Run,
    _watch_point,
    lookup_failed,
    new_works,
    point_budget_exhausted,
    rescore_pipeline,
    verify_pipeline,
    watch_candidates,
)
from orange_core.explore.rescore import estimate_rescore, median_charge, rescore_plan
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.jobs import JobState
from orange_core.literature import Work
from orange_core.literature.errors import SourceUnavailable
from orange_core.literature.http import CORE_SOURCES
from orange_core.literature.model import WorkIds
from orange_core.literature.testing import FakeLiteratureService
from orange_core.points import Action, PointStatus
from orange_core.points.scoring import RUBRIC_VERSION
from orange_core.shared_types import Dimension, EvidenceType
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
READY = {
    "hypothesis": "Voting over 5 samples improves exact match by 2 points on HotpotQA.",
    "method": "Sample 5 chains, majority-vote the answer, compare with greedy decoding.",
    "dataset": "HotpotQA",
}


def _services(workspace: Workspace, **kw: Any):  # type: ignore[no-untyped-def]
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.verify_mode = "manual"
    workspace.save_config(cfg)
    s = make_demo_services(workspace, **kw)
    s.direction.set_text("Multi-hop question answering with LLMs", expected_revision=0, actor=Actor.user())
    return s


def _legacy(s: Any, title: str = "Self-consistency voting for multi-hop questions") -> str:
    p = s.points.add_user_point(title, **READY)
    scores = {
        d: {"value": 3, "evidence": ["doi:10.1/x"], "judges": [{"model": m, "family": f, "value": 3} for m, f in PANEL]}
        for d in "NSFVC"
    }
    s.points.record_scores(p.id, {**scores, "E": {"value": 2, "evidence": ["run:mve-1"]}}, rubric_version="rubric-0")
    return p.id


# --- pure helpers ------------------------------------------------------------------------------------


@dataclass
class _Charge:
    role: str
    stage: str | None
    cost_usd: float | None
    cached: bool = False


def test_rescore_plan_and_estimate(workspace: Workspace) -> None:
    s = _services(workspace)
    legacy = _legacy(s)
    current = s.points.add_user_point("Current rubric point", **READY)
    plan = rescore_plan(s.points.all())
    assert plan.point_ids == [legacy]
    plan = rescore_plan(s.points.all(), [legacy, current.id, "P0099"])
    assert plan.point_ids == [legacy] and plan.skipped == {current.id: "not_scored", "P0099": "not_found"}

    charges = [_Charge("judge", "score", 0.02), _Charge("judge", "rescore", 0.04), _Charge("judge", "score", 0.03)]
    assert median_charge(charges, "judge", {"score", "rescore"}) == (0.03, 3)
    assert median_charge(charges, "novelty_critic", {"verify"}) == (None, 0)
    # answers from the LLM request cache (cost 0) say nothing about what a real call costs
    replayed = [*charges, *(_Charge("judge", "score", 0.0, cached=True) for _ in range(5))]
    assert median_charge(replayed, "judge", {"score", "rescore"}) == (0.03, 3)
    est = estimate_rescore(charges, 2, judges=3, catalog_price=lambda role, i, o: 0.01)
    assert est.basis == {"judge": "ledger", "novelty_critic": "catalog"}
    assert est.per_point_usd == pytest.approx(0.03 * 3 + 0.01) and est.usd == pytest.approx(0.2)
    unknown = estimate_rescore([], 2, judges=3)
    assert unknown.usd is None and unknown.basis == {"judge": "unknown", "novelty_critic": "unknown"}
    assert unknown.as_json()["amount"] is None


def test_point_budget_exhausted_only_matches_its_point() -> None:
    exc = BudgetExceeded("x", details={"scope": "point", "id": "P0001"})
    assert point_budget_exhausted(exc, "P0001")
    assert not point_budget_exhausted(exc, "P0002")
    assert not point_budget_exhausted(BudgetExceeded("x", details={"scope": "job", "id": "J0001"}), "P0001")
    assert not point_budget_exhausted(ValueError("x"), "P0001")


def test_watch_candidates_and_new_works(workspace: Workspace) -> None:
    s = _services(workspace)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert watch_candidates(s.points.all(), now, limit=3, days=30) == []  # nothing verified yet

    @dataclass
    class P:
        id: str
        status: PointStatus
        literature_checked_at: datetime | None
        created_at: datetime | None = None
        stale_reasons: tuple[str, ...] = ()

        @property
        def flags(self) -> Any:
            return type("F", (), {"stale_reasons": list(self.stale_reasons)})()

        history: tuple[Any, ...] = ()
        closest_work: tuple[Any, ...] = ()
        refuted_by: Any = None

    points = [
        P("P1", PointStatus.VERIFIED, None, created_at=datetime(2026, 1, 1, tzinfo=UTC)),
        P("P2", PointStatus.SELECTED, now - timedelta(days=5)),  # checked recently
        P("P3", PointStatus.IN_PROGRESS, now - timedelta(days=90)),
        P("P4", PointStatus.CANDIDATE, None),  # nothing at stake
        P("P5", PointStatus.VERIFIED, None, stale_reasons=("new_literature",)),  # already flagged
    ]
    picked = watch_candidates(points, now, limit=3, days=30)
    assert [p["id"] for p in picked] == ["P1", "P3"]
    assert picked[0]["since_year"] == 2026 and picked[1]["since_year"] == 2026
    assert [p["id"] for p in watch_candidates(points, now, limit=1, days=30)] == ["P1"]
    assert watch_candidates(points, now, limit=0, days=30) == []

    works = [
        {"key": "arxiv:1", "year": 2026},
        {"key": "arxiv:2", "year": 2024},
        {"key": "arxiv:3", "year": None},
        {"key": "arxiv:4", "year": 2026},
    ]
    assert [w["key"] for w in new_works(works, ["arxiv:4"], 2025)] == ["arxiv:1"]


# --- re-score ------------------------------------------------------------------------------------------


async def test_rescore_pipeline_rescores_legacy_points_and_keeps_e(workspace: Workspace) -> None:
    s = _services(workspace)
    legacy = _legacy(s)
    before = s.points.get(legacy)
    job = s.jobs.create("rescore", {"point_ids": [legacy]}, actor=Actor.user())
    result = await rescore_pipeline(AutoAnswerJobContext(s, job.id), s, RescoreParams(job_id=job.id, point_ids=[legacy]))
    assert result.outcome == "done" and result.outcomes == {legacy: "rescored"}
    after = s.points.get(legacy)
    assert after.rubric_version == RUBRIC_VERSION
    assert set(after.scores) == {Dimension.N, Dimension.S, Dimension.F, Dimension.V, Dimension.C, Dimension.E}
    assert after.scores[Dimension.E].value == 2  # measured, carried over
    assert after.status is before.status  # nothing but the scores changed
    assert s.jobs.get(job.id).state is JobState.COMPLETED
    stages = {c.stage for c in s.budget.charges(job_id=job.id)}
    assert stages <= {"rescore"} and stages

    # a second run skips it: it uses the current rubric now
    job2 = s.jobs.create("rescore", {"point_ids": [legacy]}, actor=Actor.user())
    again = await rescore_pipeline(AutoAnswerJobContext(s, job2.id), s, RescoreParams(job_id=job2.id, point_ids=[legacy]))
    assert again.outcomes == {legacy: "skipped:current_rubric"}


async def test_legacy_scores_are_judged_again_by_a_verification(workspace: Workspace) -> None:
    s = _services(workspace)
    legacy = _legacy(s)
    s.points.request_verification(legacy, actor=Actor.user())
    job = s.jobs.create("verify", {"point_ids": [legacy]}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[legacy]))
    point = s.points.get(legacy)
    assert point.rubric_version == RUBRIC_VERSION  # the panel scored it again instead of reusing old scores


# --- per-point budget --------------------------------------------------------------------------------


async def test_point_budget_pauses_only_that_point(workspace: Workspace) -> None:
    s = _services(workspace, runtime=FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.05))
    poor = s.points.add_user_point("Self-consistency voting for multi-hop questions", **READY)
    rich = s.points.add_user_point("Retrieval reranking with small cross-encoders", **READY)
    s.budget.set_limit("point", poor.id, 0.0, actor=Actor.user())
    job = s.jobs.create("verify", {"point_ids": [poor.id, rich.id]}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[poor.id, rich.id])
    )
    assert result.outcome == "done"
    assert result.outcomes[poor.id] == "paused_budget"
    assert result.outcomes[rich.id] in {"verified", "inconclusive", "rejected", "below_bar"}
    paused = s.points.get(poor.id)
    assert paused.status is PointStatus.QUEUED and paused.flags.paused and paused.flags.paused_reason == "budget"
    assert s.jobs.get(job.id).state is JobState.COMPLETED
    findings = [f for f in s.workspace.state.memory.latest(20) if f.kind == "point_budget"]
    assert findings and poor.id in findings[0].text


async def test_job_budget_still_pauses_the_whole_job(workspace: Workspace) -> None:
    s = _services(workspace, runtime=FakeRuntime(default=demo_handler, usd_per_1k_tokens=0.05))
    a = s.points.add_user_point("Self-consistency voting for multi-hop questions", **READY)
    b = s.points.add_user_point("Retrieval reranking with small cross-encoders", **READY)
    job = s.jobs.create("verify", {"point_ids": [a.id, b.id]}, actor=Actor.user())
    s.budget.set_limit("job", job.id, 0.0, actor=Actor.user())
    result = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[a.id, b.id]))
    assert result.outcome == "paused"
    assert s.jobs.get(job.id).state is JobState.PAUSED
    point = s.points.get(a.id)
    assert point.status is PointStatus.QUEUED and not point.flags.paused  # the job stops, not the point


# --- literature watch --------------------------------------------------------------------------------

TITLE = "Self-consistency voting for multi-hop question answering"
FRESH_KEY = "arxiv:2611.01234"
GOOD = {
    d: {"value": 4, "evidence": ["doi:10.1/x"], "judges": [{"model": m, "family": f, "value": 4} for m, f in PANEL]}
    for d in "NSFVC"
}


def _fresh_work(year: int | None = 2026) -> Work:
    return Work(ids=WorkIds(arxiv="2611.01234"), title=TITLE + " at scale", year=year, venue="arXiv")


def _screening(calls: list[str], *, n_score: int = 0, refuted: str | None = FRESH_KEY) -> Any:
    """FakeRuntime handler: the novelty screen answers as given (and is counted), the rest is DEMO."""

    def handler(call: Any) -> Any:
        if call.prompt_ref.split("@", 1)[0] == "novelty_critic.screen":
            calls.append(call.prompt_ref)
            return {"n_score": n_score, "refuted_by": refuted, "closest": [], "rationale": "same idea"}
        return demo_handler(call)

    return handler


def _verified(s: Any, title: str = TITLE) -> str:
    p = s.points.create_candidate(
        title=title, problem="Multi-hop QA is brittle.", hypothesis=READY["hypothesis"], method=READY["method"], scores=GOOD
    )
    s.points.transition(p.id, Action.ENQUEUE)
    s.points.transition(p.id, Action.START_VERIFY)
    s.points.finish_verification(p.id, PointStatus.VERIFIED, evidence_type=EvidenceType.REASONING, upgrade_experiment="Run the vote on 500 HotpotQA questions.")
    assert s.points.get(p.id).status is PointStatus.VERIFIED
    return p.id


def _watch_run(s: Any, **settings: Any) -> _Run:
    run = _Run(AutoAnswerJobContext(s, "local"), s, "local", "explore")
    run.acc.settings = {"locale": "en", **settings}
    return run


async def test_literature_watch_flags_a_collision(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=FakeRuntime(default=_screening(calls)), literature=demo_literature([_fresh_work()]))
    pid = _verified(s)
    run = _watch_run(s)
    outcome = await _watch_point(run, {"id": pid, "since_year": 2025, "known": []}, f"watch:0:{pid}")
    assert outcome == "collided" and len(calls) == 1
    point = s.points.get(pid)
    assert point.literature_checked_at is not None
    assert point.flags.stale and "new_literature" in point.flags.stale_reasons
    assert point.status is PointStatus.VERIFIED  # only flagged: a recheck decides
    checked = [e for e in workspace.events.iter_events(0) if e.type == "point.literature_checked"]
    assert checked[-1].data == {"new_keys": [FRESH_KEY], "collided": True, "work": FRESH_KEY}
    findings = [f for f in s.workspace.state.memory.latest(20) if f.kind == "literature_collision"]
    assert findings and pid in findings[0].text and FRESH_KEY in findings[0].text and "at scale" in findings[0].text

    # nothing published since the last check: recorded without a model call
    first_check = point.literature_checked_at
    outcome = await _watch_point(run, {"id": pid, "since_year": 2027, "known": []}, f"watch:1:{pid}")
    assert outcome == "clear" and len(calls) == 1
    assert s.points.get(pid).literature_checked_at >= first_check


async def test_literature_watch_known_or_undated_work_needs_no_model_call(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(
        workspace, runtime=FakeRuntime(default=_screening(calls)), literature=demo_literature([_fresh_work(year=None)])
    )
    pid = _verified(s)
    run = _watch_run(s)
    # an undated work cannot be shown to be new
    assert await _watch_point(run, {"id": pid, "since_year": 2025, "known": []}, f"watch:0:{pid}") == "clear"
    # a work the point was already judged against is not new either
    s2 = make_demo_services(workspace, runtime=FakeRuntime(default=_screening(calls)), literature=demo_literature([_fresh_work()]))
    assert await _watch_point(_watch_run(s2), {"id": pid, "since_year": 2025, "known": [FRESH_KEY]}, f"watch:1:{pid}") == "clear"
    assert calls == []
    point = s.points.get(pid)
    assert point.literature_checked_at is not None and not point.flags.stale


async def test_literature_watch_no_collision_when_the_screen_finds_the_point_novel(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(
        workspace,
        runtime=FakeRuntime(default=_screening(calls, n_score=4, refuted=None)),
        literature=demo_literature([_fresh_work()]),
    )
    pid = _verified(s)
    assert await _watch_point(_watch_run(s), {"id": pid, "since_year": 2025, "known": []}, f"watch:0:{pid}") == "clear"
    assert len(calls) == 1 and not s.points.get(pid).flags.stale


async def test_literature_watch_respects_the_limit_and_the_days(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(workspace, runtime=FakeRuntime(default=_screening(calls)), literature=demo_literature([_fresh_work()]))
    first = _verified(s)
    second = _verified(s, TITLE + " revisited")
    now = datetime.now(UTC)

    # just verified: nothing is due yet
    await _literature_watch(_watch_run(s, watch_points=3, watch_days=30, start_round=1), now)
    assert s.points.get(first).literature_checked_at is None and s.points.get(second).literature_checked_at is None

    # 60 days later: one point per exploration (the limit), oldest first
    later = now + timedelta(days=60)
    await _literature_watch(_watch_run(s, watch_points=1, watch_days=30, start_round=1), later)
    checked = [pid for pid in (first, second) if s.points.get(pid).literature_checked_at is not None]
    assert checked == [first]

    # a resumed exploration (round > 1) and a run recorded before the watch existed do not look again
    await _literature_watch(_watch_run(s, watch_points=3, watch_days=30, start_round=2), later)
    await _literature_watch(_watch_run(s, start_round=1), later)
    assert s.points.get(second).literature_checked_at is None

    # turned off
    await _literature_watch(_watch_run(s, watch_points=0, watch_days=30, start_round=1), later)
    assert s.points.get(second).literature_checked_at is None


async def test_literature_watch_point_budget_skips_only_that_point(workspace: Workspace) -> None:
    calls: list[str] = []
    s = _services(
        workspace,
        runtime=FakeRuntime(default=_screening(calls), usd_per_1k_tokens=0.05),
        # the points are verified now, and only a work of that year or later is new to them
        literature=demo_literature([_fresh_work(year=datetime.now(UTC).year)]),
    )
    poor = _verified(s)
    rich = _verified(s, TITLE + " revisited")
    s.budget.set_limit("point", poor, 0.0, actor=Actor.user())
    later = datetime.now(UTC) + timedelta(days=60)
    await _literature_watch(_watch_run(s, watch_points=3, watch_days=30, start_round=1), later)
    assert not s.points.get(poor).flags.stale and s.points.get(poor).literature_checked_at is None
    assert "new_literature" in s.points.get(rich).flags.stale_reasons


def test_lookup_failed_needs_an_answer_to_count_as_a_check() -> None:
    down = "literature.source_unavailable"
    assert lookup_failed({"works": [], "errors": {"*": down}})  # the lookup itself failed
    # every search that was tried failed (each query's error is kept under the query)
    assert lookup_failed({"works": [], "errors": {"kelp radar": down, "kelp canopy": down}, "answered": 0})
    # one search was answered (with nothing): a valid check, even if others failed
    assert not lookup_failed({"works": [], "errors": {"kelp radar": down}, "answered": 1})
    assert not lookup_failed({"works": [], "errors": {}, "answered": 3})
    assert not lookup_failed({"works": [{"key": "doi:10.1/x"}], "errors": {"kelp radar": down}, "answered": 1})
    assert not lookup_failed({"works": [], "errors": {}, "answered": 0})  # nothing was sent at all
    # recorded before the answered count existed: no works and an error is a failure
    assert lookup_failed({"works": [], "errors": {"kelp radar": down}})
    assert not lookup_failed({"works": [], "errors": {}})


async def test_literature_watch_without_any_answer_is_not_a_check(workspace: Workspace) -> None:
    """OpenAlex and the other sources cannot be reached: every query fails, no work comes back. The
    point is not recorded as checked (it is looked at again next time), and nothing is flagged."""
    calls: list[str] = []
    down = FakeLiteratureService(
        [_fresh_work()],
        LiteratureSection(external_search="keywords_only"),
        failures={name: SourceUnavailable(f"{name} cannot be reached") for name in CORE_SOURCES},
    )
    s = _services(workspace, runtime=FakeRuntime(default=_screening(calls)), literature=down)
    pid = _verified(s)
    assert await _watch_point(_watch_run(s), {"id": pid, "since_year": 2025, "known": []}, f"watch:0:{pid}") == "error"
    later = datetime.now(UTC) + timedelta(days=60)
    await _literature_watch(_watch_run(s, watch_points=3, watch_days=30, start_round=1), later)
    point = s.points.get(pid)
    assert point.literature_checked_at is None and not point.flags.stale
    assert calls == []
    assert not [e for e in workspace.events.iter_events(0) if e.type == "point.literature_checked"]
    # still due at the next exploration
    picked = watch_candidates(s.points.all(), later, limit=3, days=30)
    assert [p["id"] for p in picked] == [pid]


class _FirstSearchFails(FakeLiteratureService):
    """The first search fails at every source; the later ones are answered."""

    def __init__(self, works: list[Work]) -> None:
        super().__init__(works, LiteratureSection(external_search="keywords_only"))
        self.searches = 0

    async def search(self, query: str, **kwargs: Any) -> Any:  # type: ignore[override]
        self.searches += 1
        if self.searches == 1:
            raise SourceUnavailable("every source failed", details={"outgoing_query": self.outgoing_query(query)})
        return await super().search(query, **kwargs)


async def test_literature_watch_partial_failure_is_still_a_check(workspace: Workspace) -> None:
    calls: list[str] = []
    flaky = _FirstSearchFails([])
    s = _services(workspace, runtime=FakeRuntime(default=_screening(calls)), literature=flaky)
    pid = _verified(s)
    assert await _watch_point(_watch_run(s), {"id": pid, "since_year": 2025, "known": []}, f"watch:0:{pid}") == "clear"
    assert flaky.searches > 1 and calls == []
    point = s.points.get(pid)
    assert point.literature_checked_at is not None and not point.flags.stale
