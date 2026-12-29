"""Job contracts: acceptance criteria per job kind and verification receipts (plan D1′, DeerFlow 2.x
``batch_task`` ``acceptance_criteria`` + verification receipt; a reference rebuild, no code copied).

* :func:`contract_for` — the contract recorded in the ``job.created`` event (``contract: {version,
  acceptance_criteria: [{id, description_key}]}``). Orange defines the criteria in code, per job kind;
  each is deterministic and checkable from the workspace state after the run.
* :func:`evaluate_receipt` — checks the criteria of a finished job against the workspace state (pure
  apart from reading it) and returns the receipt the job host appends as ``job.receipt_recorded``
  (``<job_id>:receipt``) once the job ended ``completed`` / ``failed`` (or ``cancelled``: a partial receipt, where
  unmet criteria are ``not_applicable``). A criterion whose check raises is ``error``; the receipt
  never fails the job.

Statuses: ``passed`` | ``failed`` | ``not_applicable`` | ``error``. ``passed`` of the receipt is true
when the job did not fail and no criterion failed or errored.

``build_attempted``: a build recorded by *this* job (a ``paper.built`` event whose idempotency key
starts with the job id, as write-job idems are ``<job_id>:a<attempt>:…``) → ``passed``, with evidence
from its data; ``not_applicable`` when no such build exists and ``job.progress.no_tex`` is True (the
receipt still passes — TeX is an optional component, plan D10); otherwise ``failed`` (a build from
before the job does not count).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.jobs import JobKind

__all__ = [
    "CONTRACT_VERSION",
    "CRITERIA",
    "AcceptanceCriterion",
    "CriterionResult",
    "Receipt",
    "contract_for",
    "evaluate_receipt",
    "requested_points",
]

log = logging.getLogger(__name__)

CONTRACT_VERSION = 1
CriterionStatus = Literal["passed", "failed", "not_applicable", "error"]

#: Point states a verification may end a point in (with ``needs_input`` / ``paused`` flags handled apart).
SETTLED_STATES = frozenset(
    {"verified", "inconclusive", "below_bar", "rejected", "archived", "selected", "in_progress", "completed"}
)
#: A job may overspend its cap by at most this (display currency): the last call is charged after it ran.
BUDGET_TOLERANCE = 0.01


class AcceptanceCriterion(BaseModel):
    """One acceptance criterion of a job kind (label: ``jobs.criterion.<id>``)."""

    id: str
    description_key: str


class CriterionResult(BaseModel):
    id: str
    status: CriterionStatus
    evidence: dict[str, Any] = Field(default_factory=dict)


class Receipt(BaseModel):
    """The verification receipt of one finished job (``job.receipt_recorded``)."""

    contract_version: int = CONTRACT_VERSION
    state: str
    """The job's final state (``completed``, ``failed`` or ``cancelled``)."""
    criteria: list[CriterionResult] = Field(default_factory=list)
    passed: bool = False
    checked_at: datetime
    status: Literal["ok", "error"] = "ok"
    """``error``: the evaluation itself failed (the job is not affected)."""


def _c(cid: str) -> AcceptanceCriterion:
    return AcceptanceCriterion(id=cid, description_key=f"jobs.criterion.{cid}")


CRITERIA: dict[JobKind, tuple[AcceptanceCriterion, ...]] = {
    JobKind.EXPLORE: (_c("report_written"), _c("needs_input_asked"), _c("within_budget")),
    JobKind.VERIFY: (
        _c("points_settled"),
        _c("scores_have_evidence"),
        _c("needs_input_asked"),
        _c("within_budget"),
    ),
    JobKind.RESCORE: (_c("points_settled"), _c("current_rubric"), _c("within_budget")),
    JobKind.SCAN: (_c("scan_written"), _c("scope_question_asked")),
    JobKind.ANALYZE: (_c("direction_analyzed"),),
    JobKind.WRITE: (
        _c("outline_confirmed"),
        _c("sections_written"),
        _c("build_attempted"),
        _c("within_budget"),
    ),
    JobKind.REVIEW: (_c("review_round_recorded"), _c("within_budget")),
    JobKind.CITE_SUPPORT: (_c("cite_support_recorded"), _c("within_budget")),
    JobKind.DRAFT: (_c("drafts_completed"), _c("within_budget")),
    JobKind.ASSESS: (_c("venues_assessed"), _c("within_budget")),
}


def contract_for(kind: JobKind | str) -> dict[str, Any]:
    """``{version, acceptance_criteria}`` of a job kind (empty criteria for an unknown kind)."""
    try:
        criteria = CRITERIA.get(JobKind(kind), ())
    except ValueError:
        criteria = ()
    return {"version": CONTRACT_VERSION, "acceptance_criteria": [c.model_dump() for c in criteria]}


def requested_points(params: dict[str, Any]) -> list[str]:
    """Point ids a verify / rescore job was asked for (``point_ids`` or ``ids``)."""
    raw = params.get("point_ids") or params.get("ids") or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(p).strip() for p in raw if str(p).strip()] if isinstance(raw, Iterable) else []


# --- checks ------------------------------------------------------------------------------------------
Check = Callable[[Any, Any], tuple[CriterionStatus, dict[str, Any]]]


def _points(s: Any, job: Any) -> tuple[list[Any], list[str]]:
    found, missing = [], []
    for pid in requested_points(dict(job.params or {})):
        if s.points.exists(pid):
            found.append(s.points.get(pid))
        else:
            missing.append(pid)
    return found, missing


def _has_open_question(s: Any, pid: str) -> bool:
    return any(q.is_open for q in s.questions.list(point_id=pid))


def _report_written(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    path = getattr(job, "report_path", None)
    if not path:
        return "failed", {"report_path": None}
    exists = (s.workspace.root / path).exists()
    return ("passed" if exists else "failed"), {"report_path": path}


def _needs_input_asked(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    waiting = [p.id for p in s.points.all() if p.flags.needs_input]
    unasked = [pid for pid in waiting if not _has_open_question(s, pid)]
    return ("failed" if unasked else "passed"), {"needs_input": waiting, "without_question": unasked}


def _within_budget(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    budget = getattr(s, "budget", None)
    if budget is None:
        return "not_applicable", {}
    status = budget.status("job", job.id)
    limit = getattr(status, "limit", None)
    spent = float(getattr(status, "spent", 0.0) or 0.0)
    evidence = {"spent": round(spent, 4), "limit": limit, "currency": getattr(status, "currency", None)}
    if limit is None:
        return "not_applicable", evidence
    return ("passed" if spent <= float(limit) + BUDGET_TOLERANCE else "failed"), evidence


def _points_settled(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    points, missing = _points(s, job)
    if not points and not missing:
        return "not_applicable", {}
    unsettled: list[str] = []
    for p in points:
        if p.status.value in SETTLED_STATES:
            continue
        if p.flags.needs_input and _has_open_question(s, p.id):
            continue  # waiting for the user's answer
        if p.flags.paused:
            continue  # paused by its budget (or by the user)
        if job.kind.value == "rescore" and p.scores:
            continue  # a rescore never changes the status
        unsettled.append(p.id)
    return ("failed" if unsettled else "passed"), {
        "points": [p.id for p in points],
        "unsettled": unsettled,
        "missing": missing,
    }


def _scores_have_evidence(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    points, _ = _points(s, job)
    scored = [p for p in points if p.scores]
    if not scored:
        return "not_applicable", {}
    bare = sorted({p.id for p in scored for score in p.scores.values() if not score.evidence})
    return ("failed" if bare else "passed"), {"scored": [p.id for p in scored], "without_evidence": bare}


def _current_rubric(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    from orange_core.points.scoring import RUBRIC_VERSION

    points, _ = _points(s, job)
    scored = [p for p in points if p.scores and not p.flags.paused]
    if not scored:
        return "not_applicable", {}
    old = [p.id for p in scored if p.rubric_version != RUBRIC_VERSION]
    return ("failed" if old else "passed"), {"rubric": RUBRIC_VERSION, "older": old}


def _scan_written(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    path = s.workspace.paths.direction / "scan.md"
    return ("passed" if path.exists() else "failed"), {"path": "direction/scan.md"}


def _scope_question_asked(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    view = s.direction.get()
    qid = view.scope_question_id
    if not qid:
        return "failed", {"question_id": None}
    return "passed", {"question_id": qid}


def _direction_analyzed(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    view = s.direction.get()
    return ("passed" if view.analyzed else "failed"), {
        "kind": view.kind,
        "analysis_job_id": view.analysis_job_id,
    }


def _paper(s: Any, job: Any) -> tuple[Any, str]:
    """``(PaperService, paper id)`` of a write / review job (id ``""`` when the params name none)."""
    from orange_core.papers.service import PaperService

    return PaperService(s.workspace), str((job.params or {}).get("paper_id") or "")


def _outline_confirmed(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    papers, pid = _paper(s, job)
    if not pid:
        return "not_applicable", {}
    view = papers.outline_view(pid)
    return ("passed" if view.get("confirmed") else "failed"), {"paper_id": pid, "status": view.get("status")}


def _sections_written(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    papers, pid = _paper(s, job)
    if not pid:
        return "not_applicable", {}
    sections = papers.sections(pid)
    requested = [str(x) for x in (job.params or {}).get("sections") or []]
    wanted = [sec for sec in sections if not requested or sec["name"] in requested]
    missing = [sec["name"] for sec in wanted if not sec.get("exists")]
    return ("failed" if missing or not wanted else "passed"), {
        "paper_id": pid,
        "sections": [sec["name"] for sec in wanted],
        "missing": missing,
    }


def _build_attempted(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    from orange_core.papers import events as pevents

    _ps, pid = _paper(s, job)
    if not pid:
        return "not_applicable", {}
    prefix = f"{job.id}:"
    for event in s.workspace.events.effective_events():
        if event.subject != pid:
            continue
        if event.type == pevents.PAPER_BUILT and (event.idem or "").startswith(prefix):
            data = event.data or {}
            return "passed", {
                "paper_id": pid,
                "stage": data.get("stage"),
                "ok": data.get("ok"),
            }
    progress = getattr(job, "progress", None) or {}
    if progress.get("no_tex") is True:
        return "not_applicable", {"paper_id": pid, "build": None, "reason": "no_tex"}
    return "failed", {"paper_id": pid, "build": None}


def _review_round_recorded(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    papers, pid = _paper(s, job)
    if not pid:
        return "not_applicable", {}
    rounds = [r["round"] for r in papers.review_rounds(pid) if r.get("job_id") == job.id]
    return ("passed" if rounds else "failed"), {"paper_id": pid, "rounds": sorted(rounds)}


def _cite_support_recorded(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    papers, pid = _paper(s, job)
    if not pid:
        return "not_applicable", {}
    last = papers.get(pid).last_cite_support or {}
    ok = last.get("job_id") == job.id
    return ("passed" if ok else "failed"), {"paper_id": pid, "job_id": last.get("job_id")}


def _point_budget_out(s: Any, pid: str) -> bool:
    """The point's own budget is used up (it stopped that point only: not a failure of the job)."""
    budget = getattr(s, "budget", None)
    return bool(budget is not None and budget.status("point", pid).exhausted)


def _drafts_completed(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    """Every point of a ``draft`` job (the requested ones and those its import created) had its card
    drafted, waits for the user's answer, stopped at its own budget, or is no longer a draft (the user
    confirmed it meanwhile)."""
    created = (job.progress or {}).get("created") or []
    ids = list(dict.fromkeys([*requested_points(dict(job.params or {})), *(str(p) for p in created)]))
    if not ids:
        return "not_applicable", {}
    unfinished: list[str] = []
    missing: list[str] = []
    for pid in ids:
        if not s.points.exists(pid):
            missing.append(pid)
            continue
        p = s.points.get(pid)
        if p.status.value != "draft":
            continue  # confirmed (or deleted from the drafts) while or after the job ran
        draft = getattr(p, "draft", None)
        if draft is not None and draft.completed:
            continue
        if _has_open_question(s, pid):
            continue  # waiting for the user's answer (a new draft job starts after it)
        if (draft is not None and draft.error == "budget") or _point_budget_out(s, pid):
            continue
        unfinished.append(pid)
    return ("failed" if unfinished else "passed"), {
        "points": ids,
        "unfinished": unfinished,
        "missing": missing,
    }


def _venues_assessed(s: Any, job: Any) -> tuple[CriterionStatus, dict[str, Any]]:
    """Every target of every requested point that can be assessed has a verdict recorded since the job
    started (the targets the job named, else each point's default targets); points that cannot be
    assessed (not verified, not scored, legacy scores …) and points whose own budget ran out are left
    out."""
    from orange_core.explore.assess_job import assess_skip_reason, default_targets, resolve_targets
    from orange_core.venues.save_rule import same_target

    points, missing = _points(s, job)
    if not points and not missing:
        return "not_applicable", {}
    params = dict(job.params or {})
    named = [str(t) for t in params.get("targets") or []]
    since = getattr(job, "created_at", None)
    skipped: dict[str, str] = {}
    unassessed: dict[str, list[str]] = {}
    for p in points:
        reason = assess_skip_reason(p)
        if reason is not None:
            skipped[p.id] = reason
            continue
        targets = (
            resolve_targets(s.venues, named)[0] if named else default_targets(p, s.workspace.config, s.venues)
        )
        fresh = [
            v.target_id
            for v in p.venue_fit
            if since is None or (v.assessed_at is not None and v.assessed_at >= since)
        ]
        left = [t for t in targets if not any(same_target(f, t) for f in fresh)]
        if left and not _point_budget_out(s, p.id):
            unassessed[p.id] = left
    if not unassessed and len(skipped) == len(points):
        return "not_applicable", {"skipped": skipped, "missing": missing}
    return ("failed" if unassessed else "passed"), {
        "points": [p.id for p in points],
        "unassessed": unassessed,
        "skipped": skipped,
        "missing": missing,
    }


CHECKS: dict[str, Check] = {
    "report_written": _report_written,
    "needs_input_asked": _needs_input_asked,
    "within_budget": _within_budget,
    "points_settled": _points_settled,
    "scores_have_evidence": _scores_have_evidence,
    "current_rubric": _current_rubric,
    "scan_written": _scan_written,
    "scope_question_asked": _scope_question_asked,
    "direction_analyzed": _direction_analyzed,
    "outline_confirmed": _outline_confirmed,
    "sections_written": _sections_written,
    "build_attempted": _build_attempted,
    "review_round_recorded": _review_round_recorded,
    "cite_support_recorded": _cite_support_recorded,
    "drafts_completed": _drafts_completed,
    "venues_assessed": _venues_assessed,
}


def evaluate_receipt(services: Any, job: Any, *, now: datetime | None = None) -> Receipt:
    """Check ``job``'s criteria against the workspace state (``services``: an ``ExploreServices``-like
    bundle with ``workspace``, ``points``, ``questions``, ``direction`` and optionally ``budget``)."""
    state = job.state.value if hasattr(job.state, "value") else str(job.state)
    results: list[CriterionResult] = []
    for criterion in CRITERIA.get(job.kind, ()):
        check = CHECKS[criterion.id]
        try:
            status, evidence = check(services, job)
        except Exception as exc:
            log.warning(
                "job %s: criterion %s could not be checked (%s)", job.id, criterion.id, type(exc).__name__
            )
            status, evidence = "error", {"error": type(exc).__name__}
        if state == "cancelled" and status == "failed":
            status = "not_applicable"  # a cancelled job had no obligation to finish its work
        results.append(CriterionResult(id=criterion.id, status=status, evidence=evidence))
    passed = state != "failed" and all(r.status in ("passed", "not_applicable") for r in results)
    return Receipt(state=state, criteria=results, passed=passed, checked_at=now or utcnow())
