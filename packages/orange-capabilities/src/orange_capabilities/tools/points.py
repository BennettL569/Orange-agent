"""Research-point tools: list, read, add (for the user), edit (approval) and queue for verification.

Write rules:

* ``add_point`` creates a *user* point (origin ``user``) through ``PointService.add_user_point``;
  the event actor is the calling agent (``agent:<role>``), the point belongs to the user.
* ``update_point`` is approval-gated (the runtime only runs it after the user approved the call in
  the foreground chat), so the change is recorded as the user's (``user:chat``). Only card text is
  editable; ``closest_work`` entries are given as work keys and are re-verified here through the
  literature services before they are stored as verified references — the model can never mark a
  reference verified by itself.
* ``request_verification`` only queues the point (``enqueue`` / ``request_verify`` / ``retry``);
  verifying costs money and is done by an exploration or verification job.
* Experiment evidence is read-only here (``experiment_evidence`` of the card): recording it is the
  user's action (CLI or web), so no tool writes it. Its rigor answers are the user's own statement, except
  for those that come from a locked experiment plan (``rigor_from``).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from orange_core.errors import ValidationFailed
from orange_core.i18n import t
from orange_core.literature.errors import LookupUnsupported
from orange_core.literature.identifiers import KeyScheme, parse_key
from orange_core.points import PointService, PointStatus, PointSummary, ResearchPoint
from orange_core.points.model import (
    ValidationKind,
    check_outdated,
    earlier_review_rule,
    open_fixes,
    revision_pending,
)
from orange_core.points.views import status_text
from orange_core.runtime_api import ToolContext
from orange_core.shared_types import Origin, RigorItem, WorkRef
from pydantic import BaseModel, ConfigDict, Field

from orange_capabilities._common import (
    APPROVED_ACTOR,
    SHORT_CHARS,
    TEXT_CHARS,
    TITLE_CHARS,
    PathScrubber,
    agent_actor,
    clip,
    enum_value,
    iso,
    optional,
    prune,
    require,
    rnd,
    services_of,
)
from orange_capabilities.errors import ReferenceNotVerified

__all__ = [
    "ClosestWorkInput",
    "Differences",
    "PointPatch",
    "ResourcesPatch",
    "ValidationPatch",
    "add_point",
    "get_point",
    "list_points",
    "point_card",
    "request_verification",
    "summary_row",
    "update_point",
]

MAX_LIST = 50
MAX_CLOSEST_WORK = 10
MAX_CHECK_ITEMS = 20
_CARD_LOCALE = "en"  # tool results are read by the model; it answers in the agent language itself


# --- views --------------------------------------------------------------------------------------


def _verified_text(point: PointSummary | ResearchPoint) -> str | None:
    """What "verified" stands for on this point, in the words the user sees: a reasoning check proves nothing."""
    return status_text(point, _CARD_LOCALE) if point.status is PointStatus.VERIFIED else None


def summary_row(row: PointSummary) -> dict[str, Any]:
    """Compact list row of a point."""
    return prune(
        {
            "id": row.id,
            "title": clip(row.title, TITLE_CHARS),
            "origin": enum_value(row.origin),
            "status": enum_value(row.status),
            "status_text": _verified_text(row),
            "stage": enum_value(row.stage),
            "conclusion": enum_value(row.conclusion),
            "primary_target": row.primary_target,
            "primary_score": rnd(row.primary_score, 1),
            "passes_gates": row.passes_gates,
            "best_target": row.best_target,
            "best_level": enum_value(row.best_level),
            "evidence_type": enum_value(row.evidence_type),
            "open_fixes": row.open_fixes,
            "earlier_review_rule": row.earlier_review_rule or None,
            "revision_pending": row.revision_pending or None,
            "check_outdated": row.check_outdated or None,
            "pinned": row.pinned or None,
            "needs_input": row.needs_input or None,
            "paused": row.paused or None,
            "failed": row.failed or None,
            "stale": row.stale or None,
            "legacy_scores": row.legacy_scores or None,
            "cost_usd": rnd(row.cost_usd, 4) or None,
            "revision": row.revision,
        }
    )


def _work_ref(ref: WorkRef | None, *, with_differences: bool = True) -> dict[str, Any] | None:
    if ref is None:
        return None
    return prune(
        {
            "key": ref.key,
            "title": clip(ref.title, TITLE_CHARS),
            "year": ref.year,
            "venue": clip(ref.venue, 120),
            "verified": ref.verified,
            "differences": {k: clip(v, SHORT_CHARS) for k, v in ref.differences.items()}
            if with_differences
            else None,
        }
    )


def _conclusion(point: ResearchPoint) -> dict[str, Any] | None:
    c = point.conclusion
    if c is None:
        return None
    args = dict(c.args)
    return prune(
        {
            "value": c.value.value,
            "reason": t(c.reason_key, _CARD_LOCALE, **args),
            "next_step": t(c.next_step_key, _CARD_LOCALE, **args),
            "note": clip(c.note, SHORT_CHARS),
        }
    )


def _reasoning_check(point: ResearchPoint) -> dict[str, Any] | None:
    check = point.reasoning_check
    if check is None:
        return None
    return {
        "outcome": check.outcome,
        "open_fixes": len(open_fixes(check)),
        "items": [
            prune(
                {
                    "id": d.id,
                    "state": d.state,
                    "kind": d.kind,
                    "statement": clip(d.statement, SHORT_CHARS),
                    "repair": clip(d.repair or (d.check.repair if d.check else ""), SHORT_CHARS),
                    "done": d.done or None,
                }
            )
            for d in check.defects[:MAX_CHECK_ITEMS]
        ],
        "items_total": len(check.defects),
    }


def _experiment_evidence(point: ResearchPoint) -> dict[str, Any] | None:
    evidence = point.experiment_evidence
    if evidence is None:
        return None
    return {
        "metric": clip(evidence.metric, SHORT_CHARS),
        "better": evidence.better,
        "e_score": evidence.e_score,
        "reason": evidence.reason,
        "seeds": evidence.seeds,
        "p_value": evidence.p_value,
        "runs": [{"run": r.run_id, "arm": r.arm, "used": r.used} for r in evidence.runs[:30]],
        "rigor": {enum_value(k): v for k, v in evidence.rigor.items()},
        "valid": evidence.valid,
        "card_changed_since": evidence.card_changed or None,
        "rigor_from": {item.value: evidence.answered_by(item) for item in RigorItem},
    }


def point_card(
    point: ResearchPoint,
    points: PointService,
    questions: Any | None = None,
    scrub: PathScrubber | None = None,
) -> dict[str, Any]:
    """Compact card of a point (long texts clipped, judges summarised, no provenance details; with
    ``scrub``, workspace / home paths in the text are made relative and paper file paths shortened)."""
    scrub = scrub or PathScrubber(None)
    scores: dict[str, Any] = {}
    for dim, score in point.scores.items():
        scores[enum_value(dim)] = prune(
            {
                "value": rnd(score.value, 2),
                "disagreement": rnd(score.disagreement, 2) or None,
                "needs_human_review": score.needs_human_review or None,
                "judges": len(score.judges) or None,
                "evidence": [clip(e, 120) for e in score.evidence[:5]],
            }
        )
    primary = points.primary_target(point)
    open_questions: list[dict[str, Any]] = []
    if questions is not None:
        for q in questions.list("open", point_id=point.id)[:10]:
            open_questions.append({"id": q.id, "text": clip(q.text, SHORT_CHARS), "blocking": q.blocking})
    validation = point.validation
    resources = point.resources
    inputs = point.user_inputs
    card = {
        "id": point.id,
        "title": clip(point.title, TITLE_CHARS),
        "origin": enum_value(point.origin),
        "status": enum_value(point.status),
        "status_text": _verified_text(point),
        "stage": enum_value(point.stage),
        "evidence_type": enum_value(point.evidence_type),
        "revision_pending": revision_pending(point) or None,
        "check_outdated": check_outdated(point) or None,
        "earlier_review_rule": earlier_review_rule(point) or None,
        "reasoning_check": _reasoning_check(point),
        "problem": clip(point.problem, TEXT_CHARS),
        "hypothesis": clip(point.hypothesis, TEXT_CHARS),
        "motivation": clip(point.motivation, TEXT_CHARS),
        "claimed_delta": clip(point.claimed_delta, TEXT_CHARS),
        "method": clip(point.method, TEXT_CHARS),
        "validation": prune(
            {
                "kind": enum_value(validation.kind),
                "mve_plan": clip(validation.mve_plan, TEXT_CHARS),
                "success_threshold": clip(validation.success_threshold, SHORT_CHARS),
                "kill_criteria": clip(validation.kill_criteria, SHORT_CHARS),
                "upgrade_experiment": clip(validation.upgrade_experiment, SHORT_CHARS),
            }
        ),
        "resources": prune(
            {
                "datasets": [clip(d, 120) for d in resources.datasets[:10]],
                "compute": clip(resources.compute, SHORT_CHARS),
                "est_cost_cny": rnd(resources.est_cost_cny, 2),
            }
        ),
        "risks": [clip(r, SHORT_CHARS) for r in point.risks[:10]],
        "closest_work": [_work_ref(w) for w in point.closest_work[:MAX_CLOSEST_WORK]],
        "scores": scores,
        "experiment_evidence": _experiment_evidence(point),
        "needs_human_review": any(s.needs_human_review for s in point.scores.values()) or None,
        "rigor": {enum_value(k): v for k, v in point.rigor.items()},
        "venue_fit": [
            prune(
                {
                    "target_id": v.target_id,
                    "level": enum_value(v.level),
                    "confidence": enum_value(v.confidence),
                    "gaps": [clip(g, SHORT_CHARS) for g in v.gaps[:5]],
                    "rationale": clip(v.rationale, SHORT_CHARS),
                    "made_before_current_evidence": v.target_id in point.outdated_verdicts or None,
                }
            )
            for v in point.venue_fit[:10]
        ],
        "primary_target": primary,
        "composite": rnd(points.composite_for(point, primary), 1),
        "conclusion": _conclusion(point),
        "refuted_by": _work_ref(point.refuted_by, with_differences=False),
        "ethics_block": clip(point.ethics_block, SHORT_CHARS),
        "flags": prune(
            {
                "needs_input": point.flags.needs_input or None,
                "paused": point.flags.paused or None,
                "failed": point.flags.failed or None,
                "stale": point.flags.stale or None,
                "stale_reasons": [clip(r, 120) for r in point.flags.stale_reasons[:5]],
            }
        ),
        "pinned": point.pinned or None,
        "cost_usd": rnd(point.cost_usd, 4) or None,
        "user_inputs": prune(
            {
                "idea": clip(inputs.idea, TEXT_CHARS),
                "papers": [clip(scrub.display(p), 200) for p in inputs.papers[:10]],
                "venue": inputs.venue,
            }
        )
        if inputs is not None
        else None,
        "open_questions": open_questions,
        "recent_history": [
            prune(
                {
                    "from": enum_value(h.from_),
                    "to": enum_value(h.to),
                    "action": h.action,
                    "by": f"{h.actor.kind}:{h.actor.id}",
                    "reason": clip(h.reason, 120),
                    "at": iso(h.ts),
                }
            )
            for h in point.history[-5:]
        ],
        "revision": point.revision,
        "created_at": iso(point.created_at),
        "updated_at": iso(point.updated_at),
    }
    return scrub.tree(prune(card))


# --- read tools ------------------------------------------------------------------------------------


def list_points(
    ctx: ToolContext,
    status: PointStatus | None = None,
    origin: Origin | None = None,
    limit: Annotated[int, Field(ge=1, le=MAX_LIST)] = 20,
) -> dict[str, Any]:
    """List research points, best first (pinned, then passing the hard gates, then composite score).

    Args:
        status: Only points in this status. Archived points are listed only with status "archived".
        origin: Only points proposed by an agent ("agent") or added by the user ("user").
        limit: Maximum number of points to return.
    """
    services = services_of(ctx)
    points: PointService = require(services, "points")
    rows = points.list(status=status, origin=origin)
    limit = max(1, min(limit, MAX_LIST))
    scrub = PathScrubber.for_services(services)
    return {
        "items": [scrub.tree(summary_row(r)) for r in rows[:limit]],
        "total": len(rows),
        "truncated": len(rows) > limit,
    }


def get_point(ctx: ToolContext, point_id: str) -> dict[str, Any]:
    """The full card of one research point (scores, venue fit, conclusion, open questions).

    Args:
        point_id: Point id such as "P0007".
    """
    services = services_of(ctx)
    points: PointService = require(services, "points")
    point = points.get(point_id.strip())
    return point_card(point, points, optional(services, "questions"), PathScrubber.for_services(services))


# --- write tools --------------------------------------------------------------------------------


def add_point(
    ctx: ToolContext,
    idea: Annotated[str, Field(min_length=1, max_length=8000)],
    title: Annotated[str, Field(max_length=300)] | None = None,
    hypothesis: Annotated[str, Field(max_length=4000)] | None = None,
    method: Annotated[str, Field(max_length=4000)] | None = None,
    dataset: Annotated[str, Field(max_length=500)] | None = None,
    papers: Annotated[list[Annotated[str, Field(max_length=500)]], Field(max_length=20)] | None = None,
    venue: Annotated[str, Field(max_length=200)] | None = None,
) -> dict[str, Any]:
    """Add a research point on behalf of the user (origin "user", status "unverified"; queued for
    verification right away when the project verifies automatically).

    Args:
        idea: The user's idea in their own words.
        title: Short one-line title; derived from the idea when omitted.
        hypothesis: Falsifiable hypothesis, if the user stated one.
        method: Intended method, if the user stated one.
        dataset: Dataset the user wants to use.
        papers: DOIs, arXiv ids, PubMed ids or paper titles the user gave with the idea.
        venue: Target venue or tier id the user named (e.g. "venue/iclr", "tier/ccf-a-ai-ml-conf").
    """
    services = services_of(ctx)
    points: PointService = require(services, "points")
    venue_id = venue.strip() if venue and venue.strip() else None
    registry = optional(services, "venues")
    if venue_id and registry is not None and registry.has(venue_id):
        venue_id = registry.resolve_id(venue_id)
    point = points.add_user_point(
        idea,
        title=title,
        hypothesis=hypothesis,
        method=method,
        dataset=dataset,
        papers=papers or [],
        venue=venue_id,
        actor=agent_actor(ctx),
    )
    return {
        "point": point_card(
            point, points, optional(services, "questions"), PathScrubber.for_services(services)
        ),
        "queued": point.status is PointStatus.QUEUED,
    }


class ValidationPatch(BaseModel):
    """Verification plan fields to change (omitted fields keep their value)."""

    model_config = ConfigDict(extra="forbid")

    kind: ValidationKind | None = None
    mve_plan: str | None = Field(default=None, max_length=4000)
    success_threshold: str | None = Field(default=None, max_length=1000)
    kill_criteria: str | None = Field(default=None, max_length=1000)
    upgrade_experiment: str | None = Field(default=None, max_length=1000)


class ResourcesPatch(BaseModel):
    """Resource fields to change (omitted fields keep their value)."""

    model_config = ConfigDict(extra="forbid")

    datasets: list[Annotated[str, Field(max_length=300)]] | None = Field(default=None, max_length=20)
    compute: str | None = Field(default=None, max_length=500)
    est_cost_cny: float | None = Field(default=None, ge=0)


class Differences(BaseModel):
    """How the point differs from a work, per dimension (leave out dimensions without a difference)."""

    model_config = ConfigDict(extra="forbid")

    problem: str | None = Field(default=None, max_length=600)
    method: str | None = Field(default=None, max_length=600)
    data: str | None = Field(default=None, max_length=600)
    finding: str | None = Field(default=None, max_length=600)


class ClosestWorkInput(BaseModel):
    """A closest existing work, by key; it is verified against the literature services before saving."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        max_length=300,
        description='Work key from search_literature / get_work, e.g. "doi:10.1109/cvpr.2016.90" or "arxiv:1706.03762". '
        'An "openreview:" key needs the title too.',
    )
    title: str | None = Field(
        default=None,
        max_length=1000,
        description='The work\'s title as search_literature returned it. Required for an "openreview:" key '
        "(OpenReview ids can only be checked together with the title); ignored for other keys.",
    )
    differences: Differences = Field(default_factory=Differences)


class PointPatch(BaseModel):
    """Card fields to change. Omitted (or null) fields stay as they are; "" clears a text field.
    ``closest_work`` replaces the whole list (each work once)."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=300)
    problem: str | None = Field(default=None, max_length=8000)
    hypothesis: str | None = Field(default=None, max_length=4000)
    motivation: str | None = Field(default=None, max_length=4000)
    claimed_delta: str | None = Field(default=None, max_length=4000)
    method: str | None = Field(default=None, max_length=8000)
    validation: ValidationPatch | None = None
    resources: ResourcesPatch | None = None
    risks: list[Annotated[str, Field(max_length=600)]] | None = Field(default=None, max_length=20)
    closest_work: list[ClosestWorkInput] | None = Field(default=None, max_length=MAX_CLOSEST_WORK)


def _reject_repeated_keys(items: list[ClosestWorkInput]) -> None:
    """Refuse a closest-work list naming one key twice (compared normalised: ``doi:10.1/X`` equals
    ``doi:10.1/x``) before anything is looked up; malformed keys raise ``InvalidIdentifier``."""
    seen: set[str] = set()
    repeated: list[str] = []
    for item in items:
        scheme, value = parse_key(item.key)
        key = f"{scheme.value}:{value}"
        if key in seen and key not in repeated:
            repeated.append(key)
        seen.add(key)
    if repeated:
        raise ValidationFailed(
            f"closest_work lists the same work more than once: {', '.join(repeated)}",
            details={"keys": repeated},
        )


async def _verified_ref(literature: Any, item: ClosestWorkInput) -> WorkRef:
    """Re-verify a cited work (citation gate) and return it as a verified ``WorkRef``."""
    scheme, value = parse_key(item.key)  # InvalidIdentifier for malformed keys
    if scheme is KeyScheme.OPENALEX:
        try:
            work = await literature.get(f"openalex:{value}")
        except LookupUnsupported as exc:  # OpenAlex is not among the project's literature sources
            raise ReferenceNotVerified(
                f"work {item.key} cannot be checked: OpenAlex is not among the project's literature "
                "sources; cite the work's DOI or arXiv id instead (search_literature finds them)",
                details={"key": item.key, "issues": ["identifier_uncheckable"]},
            ) from exc
        if work is None:
            raise ReferenceNotVerified(
                f"work {item.key} was not found", details={"key": item.key, "issues": ["not_found"]}
            )
        if work.ids.doi:
            scheme, value = KeyScheme.DOI, work.ids.doi
        elif work.ids.arxiv:
            scheme, value = KeyScheme.ARXIV, work.ids.arxiv
        elif work.ids.dblp:
            scheme, value = KeyScheme.DBLP, work.ids.dblp
        elif work.ids.pmid:
            scheme, value = KeyScheme.PMID, work.ids.pmid
        else:
            raise ReferenceNotVerified(
                f"work {item.key} has no DOI, arXiv id, dblp key or PubMed id to verify it by",
                details={"key": item.key, "issues": ["unverifiable"]},
            )
    claims = {KeyScheme.DOI: "doi", KeyScheme.ARXIV: "arxiv", KeyScheme.DBLP: "dblp", KeyScheme.PMID: "pmid"}
    claim = claims.get(scheme)
    if claim is None:  # an OpenReview id: OpenReview has no anonymous lookup by id, only by title
        title = (item.title or "").strip()
        if not title:
            raise ReferenceNotVerified(
                f"work {item.key} can only be verified together with its title: pass the title as "
                "search_literature returned it, or cite the published version's DOI or the arXiv id",
                details={"key": item.key, "issues": ["identifier_uncheckable"]},
            )
        result = await literature.verify_reference(openreview=value, title=title)
    else:
        result = await literature.verify_reference(**{claim: value})
    if not result.verified or result.work is None:
        issues = [i.code.value for i in result.blocking_issues] or ["not_found"]
        raise ReferenceNotVerified(
            f"work {item.key} could not be verified ({', '.join(issues)}); cite only verified works",
            details={"key": item.key, "issues": issues},
        )
    differences = {k: v for k, v in item.differences.model_dump().items() if v}
    return result.work.to_work_ref(verified=True, differences=differences)


async def update_point(
    ctx: ToolContext, point_id: str, patch: PointPatch, expected_revision: int
) -> dict[str, Any]:
    """Edit card fields of a research point. Requires the user's approval. Editing the problem,
    hypothesis, method or verification plan of a point that already has a verification result
    marks it stale.

    Args:
        point_id: Point id such as "P0007".
        patch: The fields to change.
        expected_revision: The point's "revision" from get_point; the edit is refused if the point
            changed since (re-read it and try again).
    """
    services = services_of(ctx)
    points: PointService = require(services, "points")
    pid = point_id.strip()
    raw = patch.model_dump(exclude_unset=True, exclude_none=True, mode="json")
    if not raw:
        raise ValidationFailed("the patch is empty", details={"point_id": pid})
    current = await asyncio.to_thread(points.get, pid)
    changes: dict[str, Any] = {
        k: v for k, v in raw.items() if k not in ("validation", "resources", "closest_work")
    }
    if "validation" in raw:
        changes["validation"] = {**current.validation.model_dump(mode="json"), **raw["validation"]}
    if "resources" in raw:
        changes["resources"] = {**current.resources.model_dump(mode="json"), **raw["resources"]}
    merged: list[str] = []
    if patch.closest_work is not None:
        literature = require(services, "literature")
        _reject_repeated_keys(patch.closest_work)
        refs: dict[str, WorkRef] = {}
        for item in patch.closest_work:
            ref = await _verified_ref(literature, item)
            first = refs.get(ref.key)
            if first is None:
                refs[ref.key] = ref
            else:  # two identifiers of one work (e.g. openalex: and doi:): keep one, merge the notes
                merged.append(item.key)
                refs[ref.key] = first.model_copy(
                    update={"differences": {**ref.differences, **first.differences}}
                )
        changes["closest_work"] = [r.model_dump(mode="json") for r in refs.values()]
    updated = await asyncio.to_thread(
        points.edit, pid, changes, expected_revision=expected_revision, actor=APPROVED_ACTOR
    )
    before = current.model_dump(mode="json", include=set(changes))
    after = updated.model_dump(mode="json", include=set(changes))
    out: dict[str, Any] = {
        "point": point_card(
            updated, points, optional(services, "questions"), PathScrubber.for_services(services)
        ),
        "changed": sorted(k for k in changes if before.get(k) != after.get(k)),
    }
    if merged:
        out["merged_duplicates"] = merged
    return out


def request_verification(ctx: ToolContext, point_id: str) -> dict[str, Any]:
    """Queue a research point for verification (candidate, unverified or inconclusive points). The
    next exploration or verification job verifies it; a point already queued is left as it is.

    Args:
        point_id: Point id such as "P0007".
    """
    points: PointService = require(services_of(ctx), "points")
    pid = point_id.strip()
    before = points.get(pid)
    after = points.request_verification(pid, actor=agent_actor(ctx))
    return {
        "point_id": pid,
        "previous_status": before.status.value,
        "status": after.status.value,
        "queued": after.status in (PointStatus.QUEUED, PointStatus.VERIFYING),
        "changed": after.revision != before.revision,
        "revision": after.revision,
    }
