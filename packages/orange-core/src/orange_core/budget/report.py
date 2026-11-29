"""Cost baseline report (plan M0 P1-4): tokens, cost and literature requests per point and per stage.

The plan's exit criterion for P1-4 is "P50 and P90 of tokens, cost and OpenAlex calls per point; the
P50 cost of verifying one point at most a target (e.g. 5 CNY)". :func:`build_report` computes these
from the budget slice (``budget.charged`` and ``budget.literature_used`` events) of one workspace:

* **per point** (``per_point``): what is attributed to each point directly — the calls and lookups
  that carry its id (completing the card, novelty re-check, judges, reasoning verification, venue
  fit). The set of points is every point with attributed activity plus every point created by a job
  in the report (those may have nothing attributed: they were screened out before verification);
* **per point, all in** (``per_point_all_in``): the same plus an equal share of the unattributed
  spend of the job that created the point (idea generation, the cheap screen and the pre-scores of
  cards, which run before the point exists). Spend of jobs that created no point (a domain scan, a
  verify job's own overhead) stays unshared (``totals.unshared_cost``);
* **per verification** (``per_verification``): one unit per (point, job) — the verification stages
  (:data:`VERIFICATION_STAGES`) of one point in one job. ``target`` compares its P50 cost with
  ``[budget] verify_cost_target`` (default 5, in ``[budget] currency``);
* **per stage** (``stages``): one row per ledger stage and kind of unit (``StageCost.unit``), so
  work of different sizes never shares a distribution: ``point`` — one point in one job (work that
  carries a point id, e.g. the verification's re-score); ``card`` — one card of an exploration round
  before it is a point (the cheap screen and the judges' pre-scores carry ``card = r<round>:<index>``);
  ``job`` — one job (work for no point and no card: idea generation, the domain scan, and pre-point
  work logged before cards were recorded). The ``score`` stage thus has a ``point`` row (verification)
  and a ``card`` row (pre-scores).

Distributions (:class:`Distribution`) give ``n``, ``p50``, ``p90``, ``mean``, ``max`` and ``total``.
Percentiles interpolate linearly between the closest ranks (the default of numpy and of R's type 7):
with values ``[1, 2, 3, 4]`` the P50 is 2.5 and the P90 3.7. ``tokens`` are input + output tokens
(cache reads and writes are reported in ``totals``). Money is converted to the display currency
with ``[budget] usd_to_cny`` at report time. Literature counts are network requests per service
(retries included, cache hits excluded; offline demo corpora count their lookups); a log written
before Orange counted them has none (``notes`` then contains ``no_literature_counts``).

Filters: ``job_id`` keeps the calls and lookups of one job; ``since`` keeps those on or after a UTC
date. The report is pure arithmetic over the projected state (no I/O besides reading it).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from orange_core.budget.events import Charge, LiteratureUse
from orange_core.budget.service import BudgetService
from orange_core.clock import utcnow

__all__ = [
    "REPORT_VERSION",
    "VERIFICATION_STAGES",
    "BudgetReport",
    "Distribution",
    "PointCost",
    "ReportTotals",
    "StageCost",
    "TargetCheck",
    "UnitMetrics",
    "build_report",
    "percentile",
]

REPORT_VERSION = 1
#: Ledger stages of verifying one point (EXPLORE-PIPELINE §3: complete the card, novelty re-check
#: and reasoning verification, the judge panel, venue fit).
VERIFICATION_STAGES: frozenset[str] = frozenset({"complete_card", "verify", "score", "venue_assess"})
#: Stage key of calls without a stage.
NO_STAGE = "unattributed"


def percentile(values: Sequence[float], q: float) -> float | None:
    """The ``q``-quantile (0 ≤ q ≤ 1) by linear interpolation between closest ranks; ``None`` if empty."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * min(max(q, 0.0), 1.0)
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return float(ordered[low])
    return float(ordered[low] + (ordered[high] - ordered[low]) * (pos - low))


class Distribution(BaseModel):
    """Summary of one quantity over the units of a group."""

    n: int = 0
    p50: float | None = None
    p90: float | None = None
    mean: float | None = None
    max: float | None = None
    total: float = 0.0

    @classmethod
    def of(cls, values: Sequence[float], digits: int = 6) -> Distribution:
        if not values:
            return cls()

        def r(v: float | None) -> float | None:
            return None if v is None else round(v, digits)

        total = float(sum(values))
        return cls(
            n=len(values),
            p50=r(percentile(values, 0.5)),
            p90=r(percentile(values, 0.9)),
            mean=r(total / len(values)),
            max=r(float(max(values))),
            total=round(total, digits),
        )


class UnitMetrics(BaseModel):
    """Tokens, cost (display currency) and literature requests (per service and in all) per unit."""

    units: int = 0
    tokens: Distribution = Field(default_factory=Distribution)
    cost: Distribution = Field(default_factory=Distribution)
    calls: Distribution = Field(default_factory=Distribution)
    """LLM calls per unit."""
    literature: Distribution = Field(default_factory=Distribution)
    """Literature requests per unit, all services together."""
    literature_by_source: dict[str, Distribution] = Field(default_factory=dict)


class StageCost(BaseModel):
    stage: str
    """Ledger stage (``verify``, ``score`` …); ``unattributed`` for calls without one."""
    unit: Literal["point", "card", "job"]
    """What one unit of the row is: one point in one job, one card of an exploration round before it
    is a point, or one job (see the module docstring)."""
    verification: bool
    """Part of verifying a point (:data:`VERIFICATION_STAGES`, ``point`` rows only)."""
    metrics: UnitMetrics


class PointCost(BaseModel):
    point_id: str
    status: str | None = None
    created_by_job: str | None = None
    calls: int = 0
    tokens: int = 0
    cost: float = 0.0
    """Attributed to the point, in the display currency."""
    share: float = 0.0
    """Equal share of the creating job's unattributed spend (display currency)."""
    all_in: float = 0.0
    literature: dict[str, int] = Field(default_factory=dict)
    literature_share: float = 0.0
    """Equal share of the creating job's unattributed literature requests."""
    verifications: int = 0
    """Jobs in which the point was verified (or re-checked)."""


class TargetCheck(BaseModel):
    """Plan P1-4: the P50 cost of verifying one point at most ``target``."""

    target: float
    currency: str
    p50: float | None = None
    verifications: int = 0
    status: Literal["pass", "fail", "no_data"] = "no_data"


class ReportTotals(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost: float = 0.0
    cost_usd: float = 0.0
    estimated_cost: float = 0.0
    """Part of ``cost`` priced from the model catalog (the runtime reported no price)."""
    unknown_cost_calls: int = 0
    unshared_cost: float = 0.0
    """Unattributed spend of jobs that created no point (not part of any per-point figure)."""
    literature: dict[str, int] = Field(default_factory=dict)
    cache_hits: dict[str, int] = Field(default_factory=dict)
    jobs: int = 0
    points: int = 0


class BudgetReport(BaseModel):
    version: int = REPORT_VERSION
    generated_at: datetime
    currency: str
    usd_to_cny: float
    job: str | None = None
    since: date | None = None
    totals: ReportTotals
    per_point: UnitMetrics
    per_point_all_in: UnitMetrics
    per_verification: UnitMetrics
    stages: list[StageCost]
    points: list[PointCost]
    target: TargetCheck
    sources: list[str] = Field(default_factory=list)
    """Literature services that appear in the report (sorted)."""
    notes: list[str] = Field(default_factory=list)
    """Codes (``budget.report.note.<code>``): ``unknown_prices``, ``estimated_prices``,
    ``no_literature_counts``, ``no_data``."""


@dataclass
class _Unit:
    calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    literature: dict[str, float] = field(default_factory=dict)

    def add_charge(self, c: Charge) -> None:
        self.calls += 1
        self.tokens += c.input_tokens + c.output_tokens
        self.cost_usd += c.cost_usd or 0.0

    def add_use(self, u: LiteratureUse, factor: float = 1.0) -> None:
        for service, n in u.requests.items():
            self.literature[service] = self.literature.get(service, 0.0) + n * factor


def _day(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return date.fromisoformat(str(value)[:10]).isoformat()


def _metrics(units: Iterable[_Unit], sources: Sequence[str], to_money: Callable[[float], float]) -> UnitMetrics:
    rows = list(units)
    return UnitMetrics(
        units=len(rows),
        tokens=Distribution.of([float(u.tokens) for u in rows], digits=1),
        cost=Distribution.of([to_money(u.cost_usd) for u in rows]),
        calls=Distribution.of([float(u.calls) for u in rows], digits=1),
        literature=Distribution.of([float(sum(u.literature.values())) for u in rows], digits=2),
        literature_by_source={
            s: Distribution.of([float(u.literature.get(s, 0.0)) for u in rows], digits=2) for s in sources
        },
    )


def _add_counts(target: dict[str, int], counts: dict[str, int]) -> None:
    for key, n in counts.items():
        target[key] = target.get(key, 0) + n


def build_report(
    budget: BudgetService,
    *,
    job_id: str | None = None,
    since: date | datetime | str | None = None,
    now: datetime | None = None,
) -> BudgetReport:
    """The cost baseline of the workspace behind ``budget`` (see the module docstring)."""
    ws = budget.workspace
    since_day = _day(since)
    currency = budget.currency
    rate = budget.usd_to_cny

    def to_money(usd: float) -> float:
        return round(budget.to_currency(usd), 6)

    def keep(day: str, job: str | None) -> bool:
        return (job_id is None or job == job_id) and (since_day is None or day >= since_day)

    charges = [c for c in budget.charges() if keep(c.day, c.job_id)]
    uses = [u for u in budget.literature_uses() if keep(u.day, u.job_id)]
    point_jobs = budget.point_jobs()
    statuses = {pid: p.status.value for pid, p in list(ws.state.points.points.items())}

    totals = ReportTotals()
    sources: set[str] = set()
    jobs: set[str] = set()
    for c in charges:
        totals.calls += 1
        totals.input_tokens += c.input_tokens
        totals.output_tokens += c.output_tokens
        totals.cache_read_tokens += c.cache_read_tokens
        totals.cache_write_tokens += c.cache_write_tokens
        totals.cost_usd += c.cost_usd or 0.0
        if c.cost_usd is None:
            totals.unknown_cost_calls += 1
        elif c.estimated:
            totals.estimated_cost += c.cost_usd
        if c.job_id:
            jobs.add(c.job_id)
    for u in uses:
        _add_counts(totals.literature, u.requests)
        _add_counts(totals.cache_hits, u.cache_hits)
        sources.update(u.requests)
        if u.job_id:
            jobs.add(u.job_id)
    source_list = sorted(sources)

    # --- per point (attributed) and the creating jobs' shares
    points: dict[str, _Unit] = defaultdict(_Unit)
    for c in charges:
        if c.point_id:
            points[c.point_id].add_charge(c)
    for u in uses:
        if u.point_id:
            points[u.point_id].add_use(u)
    created: dict[str, list[str]] = defaultdict(list)
    for pid, job in sorted(point_jobs.items()):
        if job in jobs:
            created[job].append(pid)
            points.setdefault(pid, _Unit())
    overhead: dict[str, _Unit] = defaultdict(_Unit)
    for c in charges:
        if not c.point_id and c.job_id:
            overhead[c.job_id].add_charge(c)
    for u in uses:
        if not u.point_id and u.job_id:
            overhead[u.job_id].add_use(u)
    shares: dict[str, _Unit] = {}
    unshared_usd = 0.0
    for job, unit in overhead.items():
        members = created.get(job, [])
        if not members:
            unshared_usd += unit.cost_usd
            continue
        k = len(members)
        for pid in members:
            shares[pid] = _Unit(
                calls=0,
                tokens=0,
                cost_usd=unit.cost_usd / k,
                literature={s: n / k for s, n in unit.literature.items()},
            )
    unattributed_without_job = sum(c.cost_usd or 0.0 for c in charges if not c.point_id and not c.job_id)
    totals.unshared_cost = to_money(unshared_usd + unattributed_without_job)

    all_in: dict[str, _Unit] = {}
    for pid, unit in points.items():
        share = shares.get(pid, _Unit())
        all_in[pid] = _Unit(
            calls=unit.calls,
            tokens=unit.tokens + round(_share_tokens(overhead, point_jobs.get(pid), created)),
            cost_usd=unit.cost_usd + share.cost_usd,
            literature={
                s: unit.literature.get(s, 0.0) + share.literature.get(s, 0.0)
                for s in set(unit.literature) | set(share.literature)
            },
        )

    # --- verifications: one unit per (point, job)
    verifications: dict[tuple[str, str], _Unit] = defaultdict(_Unit)
    for c in charges:
        if c.point_id and (c.stage or "") in VERIFICATION_STAGES:
            verifications[(c.point_id, c.job_id or "")].add_charge(c)
    for u in uses:
        if u.point_id and (u.stage or "") in VERIFICATION_STAGES:
            verifications[(u.point_id, u.job_id or "")].add_use(u)
    verify_count: dict[str, int] = defaultdict(int)
    for pid, _job in verifications:
        verify_count[pid] += 1

    # --- stages: one row per (stage, kind of unit); units are (point, job), (job, card) or job
    stage_units: dict[tuple[str, str], dict[tuple[str, str], _Unit]] = defaultdict(lambda: defaultdict(_Unit))
    for c in charges:
        kind, key = _stage_unit(c.point_id, c.card, c.job_id)
        stage_units[(c.stage or NO_STAGE, kind)][key].add_charge(c)
    for u in uses:
        kind, key = _stage_unit(u.point_id, u.card, u.job_id)
        stage_units[(u.stage or NO_STAGE, kind)][key].add_use(u)
    stages = [
        StageCost(
            stage=stage,
            unit=kind,  # type: ignore[arg-type]
            verification=stage in VERIFICATION_STAGES and kind == "point",
            metrics=_metrics(units.values(), source_list, to_money),
        )
        for (stage, kind), units in stage_units.items()
    ]
    stages.sort(key=lambda row: (-(row.metrics.cost.total), row.stage, _UNIT_ORDER[row.unit]))

    point_rows = []
    for pid in sorted(points):
        unit = points[pid]
        share = shares.get(pid, _Unit())
        point_rows.append(
            PointCost(
                point_id=pid,
                status=statuses.get(pid),
                created_by_job=point_jobs.get(pid),
                calls=unit.calls,
                tokens=unit.tokens,
                cost=to_money(unit.cost_usd),
                share=to_money(share.cost_usd),
                all_in=to_money(unit.cost_usd + share.cost_usd),
                literature={s: round(n) for s, n in sorted(unit.literature.items()) if n},
                literature_share=round(sum(share.literature.values()), 2),
                verifications=verify_count.get(pid, 0),
            )
        )

    per_verification = _metrics(verifications.values(), source_list, to_money)
    target_value = float(ws.config.budget.verify_cost_target)
    p50 = per_verification.cost.p50
    target = TargetCheck(
        target=target_value,
        currency=currency,
        p50=p50,
        verifications=per_verification.units,
        status="no_data" if p50 is None else ("pass" if p50 <= target_value + 1e-9 else "fail"),
    )

    totals.cost = to_money(totals.cost_usd)
    totals.cost_usd = round(totals.cost_usd, 8)
    totals.estimated_cost = to_money(totals.estimated_cost)
    totals.jobs = len(jobs)
    totals.points = len(points)
    totals.literature = dict(sorted(totals.literature.items()))
    totals.cache_hits = dict(sorted(totals.cache_hits.items()))

    notes: list[str] = []
    if not charges and not uses:
        notes.append("no_data")
    if totals.unknown_cost_calls:
        notes.append("unknown_prices")
    if totals.estimated_cost:
        notes.append("estimated_prices")
    if charges and not uses:
        notes.append("no_literature_counts")

    return BudgetReport(
        generated_at=now or utcnow(),
        currency=currency,
        usd_to_cny=rate,
        job=job_id,
        since=date.fromisoformat(since_day) if since_day else None,
        totals=totals,
        per_point=_metrics(points.values(), source_list, to_money),
        per_point_all_in=_metrics(all_in.values(), source_list, to_money),
        per_verification=per_verification,
        stages=stages,
        points=point_rows,
        target=target,
        sources=source_list,
        notes=notes,
    )


_UNIT_ORDER = {"point": 0, "card": 1, "job": 2}


def _stage_unit(point_id: str | None, card: str | None, job_id: str | None) -> tuple[str, tuple[str, str]]:
    """Kind and key of the stage unit of one call or lookup (module docstring, "per stage")."""
    if point_id:
        return "point", (point_id, job_id or "")
    if card:
        return "card", (job_id or "", card)
    return "job", (job_id or "", "")


def _share_tokens(overhead: dict[str, _Unit], job: str | None, created: dict[str, list[str]]) -> float:
    if not job or job not in overhead or not created.get(job):
        return 0.0
    return overhead[job].tokens / len(created[job])
