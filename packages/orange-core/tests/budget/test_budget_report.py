"""Cost baseline (plan M0 P1-4): literature request counting, ``budget.literature_used`` and the report."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core.budget import BudgetService
from orange_core.budget.events import ChargeData, LiteratureUseData
from orange_core.budget.report import VERIFICATION_STAGES, build_report, percentile
from orange_core.config import VenueTarget, patch_config
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreParams
from orange_core.explore.pipelines import explore_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.literature import count_literature_calls
from orange_core.literature.testing import FakeLiteratureService, make_test_http
from orange_core.points import PointService
from orange_core.workspace import Workspace

OA = "https://api.openalex.org/works"


# --- counting ---------------------------------------------------------------------------------


@respx.mock
async def test_requests_retries_and_cache_hits_are_counted(tmp_path: Path) -> None:
    route = respx.get(OA).mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json={"results": []})]
    )
    http = make_test_http(tmp_path)
    with count_literature_calls() as outer:
        with count_literature_calls() as inner:
            await http.request("openalex", OA, params={"search": "x"})  # 503, retried, 200
        await http.request("openalex", OA, params={"search": "x"})  # cache hit
    await http.request("openalex", OA, params={"search": "x"})  # outside: not counted
    assert route.call_count == 2
    assert inner.as_json() == {"requests": {"openalex": 2}, "cache_hits": {}}
    assert outer.as_json() == {"requests": {"openalex": 2}, "cache_hits": {"openalex": 1}}
    assert outer.total_requests == 2 and not outer.empty


async def test_concurrent_tasks_share_the_counter() -> None:
    svc = FakeLiteratureService()
    with count_literature_calls() as calls:
        await asyncio.gather(svc.search("graph transfer"), svc.search("sparse attention"))
    # the in-memory corpus counts one lookup per enabled keyword source and search
    assert calls.total_requests == 2 * len(svc.keyword_sources)
    assert set(calls.requests) == set(svc.keyword_sources)


# --- events -----------------------------------------------------------------------------------


def test_literature_events_and_point_jobs(workspace: Workspace) -> None:
    budget = BudgetService(workspace)
    assert budget.record_literature_use(LiteratureUseData(job_id="J0001", stage="scan")) is None
    first = budget.record_literature_use(
        LiteratureUseData(job_id="J0001", point_id="P0001", stage="verify", requests={"openalex": 2, "Bad Name": 3}),
        idem="budget.literature_used:J0001:a0:x",
    )
    again = budget.record_literature_use(
        LiteratureUseData(job_id="J0001", point_id="P0001", stage="verify", requests={"openalex": 2}),
        idem="budget.literature_used:J0001:a0:x",
    )
    assert first is not None and again is not None and first.seq == again.seq
    uses = budget.literature_uses(point_id="P0001")
    assert len(uses) == 1 and uses[0].requests == {"openalex": 2}  # invalid service names dropped
    svc = PointService(workspace)
    by_job = svc.create_candidate(title="From a job", idem="J0002:a0:round:1:create:0")
    by_hand = svc.add_user_point("By hand")
    assert budget.point_jobs() == {by_job.id: "J0002"}
    assert by_hand.id not in budget.point_jobs()


# --- report -----------------------------------------------------------------------------------


def test_percentile() -> None:
    assert percentile([], 0.5) is None
    assert percentile([3.0], 0.9) == 3.0
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([1, 2, 3, 4], 0.9) == pytest.approx(3.7)
    assert percentile([4, 1, 3, 2], 0.0) == 1.0 and percentile([4, 1, 3, 2], 1.0) == 4.0


def _charge(
    budget: BudgetService,
    *,
    cost: float | None,
    stage: str,
    job: str | None,
    point: str | None,
    tokens: int = 1000,
    card: str | None = None,
) -> None:
    budget.record_charge(
        ChargeData(
            cost_usd=cost,
            role="judge",
            model="openai:gpt-5",
            job_id=job,
            point_id=point,
            stage=stage,
            card=card,
            input_tokens=tokens,
            output_tokens=tokens // 2,
            requests=1,
        )
    )


@pytest.fixture
def ledger(workspace: Workspace) -> BudgetService:
    """J0001 explores (0.4 USD unattributed) and creates P0001-P0003; P0001 and P0002 are verified
    in J0001 (0.5 / 1.0 USD) and P0001 again in the verify job J0002 (0.25 USD); a scan job J0003
    costs 0.3 USD and creates no point."""
    workspace.save_config(patch_config(workspace.config, {"budget": {"currency": "CNY", "usd_to_cny": 7.0}}))
    budget = BudgetService(workspace)
    svc = PointService(workspace)
    for i in range(3):
        svc.create_candidate(title=f"Idea {i}", idem=f"J0001:a0:round:1:create:{i}")
    _charge(budget, cost=0.3, stage="explore", job="J0001", point=None)
    _charge(budget, cost=0.1, stage="screen", job="J0001", point=None)
    _charge(budget, cost=0.2, stage="verify", job="J0001", point="P0001")
    _charge(budget, cost=0.3, stage="score", job="J0001", point="P0001")
    _charge(budget, cost=1.0, stage="verify", job="J0001", point="P0002", tokens=4000)
    _charge(budget, cost=0.25, stage="venue_assess", job="J0002", point="P0001")
    _charge(budget, cost=0.3, stage="scan", job="J0003", point=None)
    _charge(budget, cost=None, stage="verify", job="J0002", point="P0001")
    lit = [
        ("J0001", None, "screen", {"openalex": 3, "crossref": 3}),
        ("J0001", "P0001", "verify", {"openalex": 2, "arxiv": 1}),
        ("J0001", "P0002", "verify", {"openalex": 4}),
        ("J0003", None, "scan", {"openalex": 2}),
    ]
    for job, point, stage, requests in lit:
        budget.record_literature_use(LiteratureUseData(job_id=job, point_id=point, stage=stage, requests=requests))
    return budget


def test_report_per_point_verification_and_target(ledger: BudgetService) -> None:
    report = build_report(ledger)
    assert report.currency == "CNY" and report.totals.calls == 8 and report.totals.jobs == 3
    assert report.totals.cost == pytest.approx(2.45 * 7)
    assert report.totals.literature == {"arxiv": 1, "crossref": 3, "openalex": 11}
    assert report.totals.unknown_cost_calls == 1 and "unknown_prices" in report.notes
    assert report.totals.unshared_cost == pytest.approx(0.3 * 7)  # the scan created no point
    rows = {p.point_id: p for p in report.points}
    assert set(rows) == {"P0001", "P0002", "P0003"}
    assert rows["P0001"].cost == pytest.approx(0.75 * 7) and rows["P0001"].verifications == 2
    assert rows["P0003"].cost == 0 and rows["P0003"].created_by_job == "J0001"
    share = 0.4 / 3 * 7
    assert all(r.share == pytest.approx(share, abs=1e-6) for r in rows.values())
    assert rows["P0002"].all_in == pytest.approx(1.0 * 7 + share, abs=1e-6)
    assert rows["P0001"].literature == {"arxiv": 1, "openalex": 2} and rows["P0002"].literature_share == 2.0
    # per point: attributed 5.25, 7, 0 CNY → P50 5.25, P90 6.65
    assert report.per_point.units == 3
    assert report.per_point.cost.p50 == pytest.approx(5.25) and report.per_point.cost.p90 == pytest.approx(6.65)
    assert report.per_point.literature_by_source["openalex"].p50 == 2.0
    assert report.per_point_all_in.cost.p50 == pytest.approx(5.25 + share, abs=1e-5)
    # verifications: (P0001, J0001) 3.5, (P0002, J0001) 7, (P0001, J0002) 1.75 CNY
    assert report.per_verification.units == 3
    assert report.per_verification.cost.p50 == pytest.approx(3.5)
    assert report.target.target == 5.0 and report.target.status == "pass" and report.target.verifications == 3
    stages = {s.stage: s for s in report.stages}
    assert set(stages) == {"explore", "screen", "verify", "score", "venue_assess", "scan"}
    assert {s.stage: s.unit for s in report.stages} == {
        "explore": "job",
        "screen": "job",
        "verify": "point",
        "score": "point",
        "venue_assess": "point",
        "scan": "job",
    }
    assert stages["verify"].verification and not stages["explore"].verification
    assert stages["verify"].metrics.units == 3  # P0001/J0001, P0002/J0001, P0001/J0002
    assert stages["screen"].metrics.literature_by_source["crossref"].total == 3
    assert {"complete_card", "verify", "score", "venue_assess"} == VERIFICATION_STAGES


def test_stage_rows_never_mix_points_cards_and_jobs(workspace: Workspace) -> None:
    """The pre-scores of an exploration round (stage ``score``, no point yet, one card each) and the
    verification's re-score (stage ``score`` with a point) are separate rows; pre-point work logged
    without a card counts per job."""
    workspace.save_config(patch_config(workspace.config, {"budget": {"currency": "USD"}}))
    budget = BudgetService(workspace)
    for card, cost in (("r1:0", 0.01), ("r1:1", 0.02), ("r1:2", 0.03), ("r2:0", 0.04)):
        for _judge in range(3):  # three judges per card
            _charge(budget, cost=cost, stage="score", job="J0001", point=None, card=card)
    _charge(budget, cost=0.5, stage="score", job="J0001", point="P0001")
    _charge(budget, cost=0.7, stage="score", job="J0001", point="P0002")
    _charge(budget, cost=0.9, stage="score", job="J0002", point=None)  # an older log: no card
    budget.record_literature_use(
        LiteratureUseData(job_id="J0001", stage="screen", card="r1:0", requests={"openalex": 2})
    )
    budget.record_literature_use(
        LiteratureUseData(job_id="J0001", stage="screen", card="r1:1", requests={"openalex": 4})
    )
    report = build_report(budget)
    rows = {(s.stage, s.unit): s for s in report.stages}
    assert set(rows) == {("score", "point"), ("score", "card"), ("score", "job"), ("screen", "card")}
    per_card = rows[("score", "card")].metrics
    assert per_card.units == 4 and per_card.calls.p50 == 3
    assert per_card.cost.p50 == pytest.approx(0.075) and per_card.cost.total == pytest.approx(0.3)
    per_point = rows[("score", "point")].metrics
    assert per_point.units == 2 and per_point.cost.p50 == pytest.approx(0.6)
    assert rows[("score", "job")].metrics.units == 1
    assert rows[("score", "point")].verification and not rows[("score", "card")].verification
    assert rows[("screen", "card")].metrics.literature.p50 == 3.0
    # the card is part of the event only when set, and survives the projection
    charged = [e for e in workspace.events.iter_events() if e.type == "budget.charged"]
    assert charged[0].data["card"] == "r1:0" and "card" not in charged[-1].data
    assert {c.card for c in budget.charges()} == {"r1:0", "r1:1", "r1:2", "r2:0", None}


def test_report_filters_and_failing_target(ledger: BudgetService, workspace: Workspace) -> None:
    only = build_report(ledger, job_id="J0002")
    assert only.totals.calls == 2 and only.per_verification.units == 1
    assert only.per_verification.cost.p50 == pytest.approx(1.75)
    assert [p.point_id for p in only.points] == ["P0001"]
    assert "no_literature_counts" in only.notes
    later = build_report(ledger, since=date(2999, 1, 1))
    assert later.totals.calls == 0 and later.target.status == "no_data" and "no_data" in later.notes
    assert build_report(ledger, since="2000-01-01").totals.calls == 8
    workspace.save_config(patch_config(workspace.config, {"budget": {"verify_cost_target": 2}}))
    failing = build_report(BudgetService(workspace))
    assert failing.target.status == "fail" and failing.target.target == 2


async def test_demo_exploration_counts_literature_per_point(workspace: Workspace) -> None:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    workspace.save_config(cfg)
    services = make_demo_services(workspace)
    services.direction.set_text("Retrieval-augmented generation", expected_revision=0, actor=Actor.user())
    job = services.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user("cli"))
    ctx = AutoAnswerJobContext(services, job.id, answer=lambda q: "1")
    result: Any = await explore_pipeline(ctx, services, ExploreParams(job_id=job.id, max_rounds=1, depth="quick"))
    assert result.outcome in ("done", "paused"), result
    budget = BudgetService(workspace)
    uses = budget.literature_uses(job_id=job.id)
    stages = {u.stage for u in uses}
    assert "scan" in stages and "screen" in stages and "verify" in stages
    verified = {u.point_id for u in uses if u.stage == "verify"}
    assert verified and all(p and p.startswith("P") for p in verified)
    # the cheap screen of each kept card is counted per card (no point exists yet)
    screens = [u for u in uses if u.stage == "screen"]
    assert screens and all(u.card and u.card.startswith("r1:") and u.point_id is None for u in screens)
    assert len({u.card for u in screens}) == len(screens)
    pre_scores = [c for c in budget.charges() if c.stage == "score" and c.point_id is None]
    assert pre_scores and all(c.card for c in pre_scores)
    report = build_report(budget, job_id=job.id)
    units = {(s.stage, s.unit) for s in report.stages}
    assert ("score", "card") in units and ("screen", "card") in units and ("score", "job") not in units
    assert report.per_verification.units >= 1 and report.per_verification.literature.p50
    assert report.per_point.units >= len(verified) and report.target.status in ("pass", "fail")
    assert report.per_point_all_in.cost.total >= report.per_point.cost.total
    # one event per lookup step: replaying the same run would not add events (idempotency keys)
    keys = [e.idem for e in workspace.events.iter_events() if e.type == "budget.literature_used"]
    assert len(keys) == len(set(keys)) == len(uses)
