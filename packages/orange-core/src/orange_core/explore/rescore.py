"""Re-scoring points of an older rubric (plan §5.20).

A rubric change makes earlier scores *legacy*: they are shown, but never ranked, compared or used to
skip a judge panel. :func:`rescore_plan` picks the points a re-score judges again; :func:`estimate_rescore`
says what it would cost before the user starts it (the ``rescore`` job, ``rescore_pipeline`` in
:mod:`orange_core.explore.pipelines`).

The estimate is per point: one novelty screen (``novelty_critic``) plus one score per judge of the
panel. Each part is the median of the last ledger charges of that role at the stages that make the
same call (at least :data:`MIN_SAMPLES` of them); with fewer, the catalog price of the routed model
for typical token counts; when neither is known, the estimate is unknown (``None``), never a guess.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from orange_core.points.model import PointStatus, ResearchPoint
from orange_core.points.scoring import is_legacy

__all__ = [
    "JUDGE_STAGES",
    "MIN_SAMPLES",
    "RESCORE_STAGE",
    "SCREEN_STAGES",
    "TYPICAL_TOKENS",
    "RescoreEstimate",
    "RescorePlan",
    "estimate_rescore",
    "median_charge",
    "rescore_plan",
]

#: Ledger stage of the calls a re-score makes.
RESCORE_STAGE = "rescore"
#: Stages whose judge charges are a judge score of a card (exploration, verification, re-score).
JUDGE_STAGES = frozenset({"score", RESCORE_STAGE})
#: Stages whose ``novelty_critic`` charges are a novelty screen of a card.
SCREEN_STAGES = frozenset({"screen", "verify", RESCORE_STAGE})
#: Charges needed before the ledger median replaces the catalog price.
MIN_SAMPLES = 3
#: Recent charges the median reads (prices and prompts change).
RECENT = 50
#: Typical tokens of one call (input, output) when the ledger has too few samples.
TYPICAL_TOKENS: dict[str, tuple[int, int]] = {"judge": (6000, 1200), "novelty_critic": (6000, 800)}

#: Statuses whose points are never re-scored: being verified now (the verification scores them), or
#: archived (restore first).
_UNTOUCHED = {PointStatus.VERIFYING: "verifying", PointStatus.ARCHIVED: "archived"}


@dataclass(slots=True)
class RescorePlan:
    """Points a re-score judges again (in the order given / board order) and those it skips with the
    reason (``not_found`` / ``archived`` / ``verifying`` / ``not_scored`` / ``current_rubric``)."""

    point_ids: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)


def _skip_reason(point: ResearchPoint | None) -> str | None:
    if point is None:
        return "not_found"
    if point.status in _UNTOUCHED:
        return _UNTOUCHED[point.status]
    if not point.scores:
        return "not_scored"
    if not is_legacy(point):
        return "current_rubric"
    return None


def rescore_plan(points: Iterable[ResearchPoint], ids: Sequence[str] | None = None) -> RescorePlan:
    """Which of ``points`` a re-score would judge: with ``ids`` those of them that are scored under an
    older rubric and neither archived nor being verified (the others are listed in ``skipped``);
    without, every such point."""
    by_id = {p.id: p for p in points}
    plan = RescorePlan()
    if ids is None:
        plan.point_ids = [pid for pid, p in by_id.items() if _skip_reason(p) is None]
        return plan
    for pid in dict.fromkeys(ids):
        reason = _skip_reason(by_id.get(pid))
        if reason is None:
            plan.point_ids.append(pid)
        else:
            plan.skipped[pid] = reason
    return plan


def median_charge(charges: Iterable[Any], role: str, stages: Iterable[str]) -> tuple[float | None, int]:
    """Median USD cost of the last :data:`RECENT` charges of ``role`` at ``stages`` (only charges with
    a known cost, and not answers from the LLM request cache — ``cached``, cost 0 — which no real call
    would get) and how many were read; ``None`` below :data:`MIN_SAMPLES`."""
    wanted = set(stages)
    costs = [
        float(c.cost_usd)
        for c in charges
        if c.role == role
        and (c.stage or "") in wanted
        and c.cost_usd is not None
        and not getattr(c, "cached", False)
    ][-RECENT:]
    if len(costs) < MIN_SAMPLES:
        return None, len(costs)
    return statistics.median(costs), len(costs)


@dataclass(slots=True)
class RescoreEstimate:
    """Estimated cost of a re-score (USD; ``None``: unknown) with its basis per role (``ledger`` /
    ``catalog`` / ``unknown``)."""

    points: int
    judges: int
    usd: float | None
    per_point_usd: float | None
    basis: dict[str, str] = field(default_factory=dict)

    def as_json(self, *, to_currency: Callable[[float], float] | None = None, currency: str = "USD") -> dict[str, Any]:
        convert = to_currency or (lambda usd: usd)
        return {
            "points": self.points,
            "judges": self.judges,
            "amount": None if self.usd is None else round(convert(self.usd), 4),
            "per_point": None if self.per_point_usd is None else round(convert(self.per_point_usd), 4),
            "currency": currency,
            "basis": dict(self.basis),
        }


def estimate_rescore(
    charges: Sequence[Any],
    points: int,
    *,
    judges: int,
    catalog_price: Callable[[str, int, int], float | None] | None = None,
) -> RescoreEstimate:
    """Cost estimate of re-scoring ``points`` points with a panel of ``judges`` (see the module
    docstring). ``catalog_price(role, input_tokens, output_tokens)`` prices one call of the model
    routed to ``role`` (``None`` when unknown)."""
    parts: dict[str, float | None] = {}
    basis: dict[str, str] = {}
    for role, stages in (("judge", JUDGE_STAGES), ("novelty_critic", SCREEN_STAGES)):
        median, _ = median_charge(charges, role, stages)
        if median is not None:
            parts[role], basis[role] = median, "ledger"
            continue
        price = catalog_price(role, *TYPICAL_TOKENS[role]) if catalog_price is not None else None
        parts[role], basis[role] = price, "catalog" if price is not None else "unknown"
    judge, critic = parts["judge"], parts["novelty_critic"]
    per_point = None if judge is None or critic is None else judge * judges + critic
    total = None if per_point is None else per_point * points
    return RescoreEstimate(points=points, judges=judges, usd=total, per_point_usd=per_point, basis=basis)
