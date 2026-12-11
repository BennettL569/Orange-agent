"""venue-tier (plan §5.14 评测金标集: "OpenReview 上的录用/拒稿记录；CCF-A/B/C 的论文"; 先只记录基线).

Each gold item is a published paper rewritten as a research-point card, labelled with its real outcome
(an OpenReview accept/reject decision with the mean reviewer rating, or a CCF tier). The runner assesses
the card against the item's target profiles with the real venue-assessment flow
(:func:`orange_core.venues.assess.assess_point_detailed`) and measures the judges against the labels.

**It measures the judges, not the deterministic caps.** Gold items carry no Orange N/S/E scores, so the
threshold caps would cap every verdict at ``borderline``. The metrics therefore use the judges'
aggregated level *before* caps (:func:`aggregate_levels` over ``assessment.reviews``; an out-of-scope
point whose review was skipped is ``out_of_scope``). The capped verdict level is recorded per item too,
as information.

All metrics are **baseline only — no gate** (:data:`orange_evals.gates.BASELINE_ONLY_SETS`). An
assessment that raises :class:`VenueAssessmentFailed` counts in ``n_failed`` and is excluded from the
metrics. Under ``--runtime real`` an unrouted ``venue_assessor`` skips the set.
"""

from __future__ import annotations

from typing import Any

from orange_evals.datasets import Dataset, VenueTierItem
from orange_evals.metrics import spearman
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import new_workspace, services_for

SET = "venue-tier"
#: Ordinal scale of the judge levels (out_of_scope 0, below 1, borderline 2, meets 3).
LEVEL_ORDER = {"out_of_scope": 0, "below": 1, "borderline": 2, "meets": 3}
TIER_ORDER = {"A": 3, "B": 2, "C": 1, "below C": 0}


def _ordinal(level: str) -> int:
    return LEVEL_ORDER.get(level, 0)


async def _assess_one(s: Any, item: VenueTierItem, target: str) -> dict[str, Any]:
    from orange_core.venues.assess import PointSnapshot, aggregate_levels, assess_point_detailed
    from orange_core.venues.errors import VenueAssessmentFailed

    profile = s.venues.get(target)
    point = PointSnapshot(
        id=item.id,
        title=item.point.title,
        problem=item.point.problem,
        hypothesis=item.point.hypothesis,
        method=item.point.method,
        claimed_increment=item.point.claimed_increment,
    )
    attribution = s.attribution("venue_assessor", stage="eval", point_id=item.id)
    try:
        assessment = await assess_point_detailed(
            s.runtime, s.router_fn, point, profile, locale=item.lang, attribution=attribution
        )
    except VenueAssessmentFailed as exc:
        return {"target": target, "failed": True, "error": str(exc)[:200]}
    levels = [r.output.level.value for r in assessment.reviews if r.output is not None]
    if assessment.review_skipped or not levels:
        uncapped = "out_of_scope"
        mean_level = 0.0
    else:
        uncapped = aggregate_levels(levels)[0].value
        mean_level = sum(_ordinal(x) for x in levels) / len(levels)
    return {
        "target": target,
        "failed": False,
        "uncapped": uncapped,
        "capped": assessment.verdict.level.value,
        "mean_level": mean_level,
        "n_judges": len(levels),
    }


def _metrics(rows: list[dict[str, Any]], items: list[VenueTierItem]) -> dict[str, Any]:
    by_id: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_id.setdefault(r["id"], []).append(r)

    n_failed = sum(1 for r in rows if r["failed"])
    assessed = [r for r in rows if not r["failed"]]
    out_of_scope_rate = (
        sum(1 for r in assessed if r["uncapped"] == "out_of_scope") / len(assessed) if assessed else None
    )

    # OpenReview: predicted accept ⇔ uncapped level == meets
    or_correct = or_accept_tp = or_accept_n = or_reject_tp = or_reject_n = 0
    mean_levels: list[float] = []
    human_ratings: list[float] = []
    n_openreview = 0
    for it in items:
        if it.kind != "openreview":
            continue
        rs = [r for r in by_id.get(it.id, []) if not r["failed"]]
        if not rs:
            continue
        n_openreview += 1
        r = rs[0]
        predicted_accept = r["uncapped"] == "meets"
        gold_accept = it.decision == "accept"
        or_correct += int(predicted_accept == gold_accept)
        if gold_accept:
            or_accept_n += 1
            or_accept_tp += int(predicted_accept)
        else:
            or_reject_n += 1
            or_reject_tp += int(not predicted_accept)
        mean_levels.append(r["mean_level"])
        human_ratings.append(float(it.human_rating or 0.0))
    decision_accuracy = or_correct / n_openreview if n_openreview else None
    accept_recall = or_accept_tp / or_accept_n if or_accept_n else None
    reject_recall = or_reject_tp / or_reject_n if or_reject_n else None
    balanced = (
        (accept_recall + reject_recall) / 2
        if accept_recall is not None and reject_recall is not None
        else None
    )
    spearman_human = spearman(mean_levels, human_ratings)

    # CCF: predicted tier = A if meets on A, else B if meets on B, else C if meets on C, else below C
    tier_correct = tier_within_one = n_ccf = 0
    for it in items:
        if it.kind != "ccf":
            continue
        rs = {r["target"]: r for r in by_id.get(it.id, []) if not r["failed"]}
        if len(rs) != len(it.targets):
            continue  # an incomplete assessment cannot predict a tier
        n_ccf += 1
        predicted = "below C"
        for tier, target in (("A", "ccf-a-ai-ml-conf"), ("B", "ccf-b-ai-ml-conf"), ("C", "ccf-c-ai-ml-conf")):
            if rs.get(target, {}).get("uncapped") == "meets":
                predicted = tier
                break
        gold = it.ccf_tier or "below C"
        tier_correct += int(predicted == gold)
        tier_within_one += int(abs(TIER_ORDER[predicted] - TIER_ORDER[gold]) <= 1)

    return {
        "decision_accuracy": decision_accuracy,
        "decision_balanced_accuracy": balanced,
        "spearman_human": spearman_human,
        "tier_accuracy": tier_correct / n_ccf if n_ccf else None,
        "tier_within_one": tier_within_one / n_ccf if n_ccf else None,
        "out_of_scope_rate": out_of_scope_rate,
        "n_failed": n_failed,
        "n_items_excluded": len({r["id"] for r in rows if r["failed"]}),
        "n_openreview": n_openreview,
        "n_ccf": n_ccf,
    }


async def run(ds: Dataset[VenueTierItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items))
    env = ctx.env()
    env.require(["venue_assessor"])
    ws = new_workspace(ctx.scratch / SET / "ws")
    usage = LedgerUsage()
    rows: list[dict[str, Any]] = []
    try:
        s = services_for(ws, env)
        for n, item in enumerate(items, start=1):
            per_target = []
            for target in item.targets:
                r = await _assess_one(s, item, target)
                per_target.append(r)
                rows.append({"id": item.id, "kind": item.kind, **r})
            ctx.log(
                f"  [{n}/{len(items)}] {item.id} ({item.kind}): "
                + ", ".join(f"{r['target']}={r.get('uncapped', 'failed')}" for r in per_target)
            )
        # make the exclusion visible: an item with any failed assessment is dropped from the metrics
        for iid in sorted({r["id"] for r in rows if r["failed"]}):
            ctx.log(f"  excluded {iid}: at least one target assessment failed (dropped from the metrics)")
        usage.add(s)
    finally:
        ws.close()
    result.items = rows
    result.metrics = _metrics(rows, items)
    result.failures = [
        {"id": r["id"], "target": r["target"], "what": "assessment failed", "error": r.get("error")}
        for r in rows
        if r["failed"]
    ]
    result.run_errors = result.metrics["n_failed"]
    result.run_units = len(rows)
    result.run_unit = "assessments"
    result.config = {
        "flow": "assess_point_detailed (venue_assessor.scope_match + simulated_review)",
        "measures": "the judges' aggregated level before the deterministic caps (gold items carry no scores)",
        "baseline_only": True,
        "adapter_fallbacks": [],
    }
    result.notes.append(
        "baseline only — no gate (plan §5.14 先只记录基线); metrics use the uncapped judge levels"
    )
    usage.apply(result)
    return finish(result, ctx, watch)
