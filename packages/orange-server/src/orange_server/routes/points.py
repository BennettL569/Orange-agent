"""Research points: list / detail / add / edit / actions / view sync (plan §5.2, §5.3).

* ``GET …/points?status=&origin=&archived=&sort=`` → ``{items: [PointSummary + needs_human_review]}``
* ``GET …/points/{pid}`` → the core ``ResearchPoint`` plus computed ``composite``, ``composites``,
  ``primary_target``, ``legacy_scores``, ``passes_gates``, ``needs_human_review``, ``highest_target``
* ``POST …/points`` ``{idea, title?, hypothesis?, method?, dataset?, papers?, venue?}`` → 201 point
* ``PATCH …/points/{pid}`` ``{revision, patch: {...}}`` (or the fields flat next to ``revision``)
* ``POST …/points/{pid}/{verify|select|archive|restore|pin|unpin|pause|resume}``
  ``{revision?, reason?, direction_confirmed?, primary_venue?, negative_memory?}``. A stale
  ``revision`` is 409 ``conflict``; refusals are 409 ``point.invalid_transition`` with
  ``details.reason``. ``verify`` is ``enqueue`` (candidate) / ``request_verify`` (unverified) /
  ``retry`` (inconclusive) / ``recheck`` (verified, below_bar, rejected - only while flagged
  ``stale``, else ``details.reason = not_stale``); a point already queued or verifying is returned
  unchanged. The action only queues the point: ``POST …/points:verify`` starts a verification job.
  ``select`` also answers ``fine_assessment: {target, planned, reason}`` (plan D11a option C): ``planned``
  → the job host starts an ``assess`` job against the primary venue's profile in the background; else
  ``reason`` = ``disabled`` / ``no_primary_venue`` / ``venue_not_found`` / ``tier_target`` (a tier primary
  target: no automatic fine pass) / ``legacy_scores`` / ``not_scored`` (the job would skip the point) /
  ``up_to_date`` / ``already_running`` / ``unavailable`` (no job host).
* ``POST …/points/{pid}/{start_work|advance_stage|complete}`` — the work stages after ``selected``
  (plan §5.2): ``advance_stage`` takes ``stage`` (``planning … reviewing``); going back to an earlier
  stage needs a ``reason`` (409 ``point.invalid_transition``, ``details.reason =
  stage_backward_needs_reason``).
* ``POST …/points/{pid}/purge`` ``{confirm: true, revision?}`` → 204: deletes an archived point for good
  (its events stay in the log). Without ``confirm`` 422 ``point.purge_not_confirmed``.
* ``POST …/points/{pid}/resume`` of a point paused because its own budget ran out (``flags.paused_reason
  = "budget"``) is refused with 409 ``budget.point_exhausted`` while that budget is still used up:
  raise it first (``POST …/budget/raise {scope: "point"}`` resumes the point).
* ``POST …/points/{pid}/scores/{dimension}/review`` ``{revision?, value?, note}`` — the user's review of
  a score the judges disagreed on (``needs_human_review``): keeps the mean, or sets ``value`` (0–5);
  the note is required. Refusals: 409 ``point.score_review_refused`` (``details.reason`` =
  ``not_scored`` / ``legacy_scores`` / ``not_flagged``).
* ``POST …/points/{pid}/sync`` — import hand edits of ``points/<id>-<slug>/point.md``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query, Response
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.points import Action, InvalidTransition, PointStatus, PurgeNotConfirmed, ResearchPoint
from orange_core.points.scoring import is_legacy, passes_ranking_gates
from orange_core.points.service import VERIFY_ACTIONS
from orange_core.points.states import Stage
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import ActorDep, WorkspaceDep, items
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["points"])
log = logging.getLogger(__name__)

POINT_ACTIONS = (
    "verify",
    "select",
    "start_work",
    "advance_stage",
    "complete",
    "archive",
    "restore",
    "purge",
    "pin",
    "unpin",
    "pause",
    "resume",
)


class PointBudgetExhausted(ConflictError):
    """``resume`` of a point paused because its own budget ran out, while that budget is still used up."""

    code = "budget.point_exhausted"


class AddPointRequest(BaseModel):
    idea: str = Field(min_length=1, max_length=20_000, description="A single sentence is enough")
    title: str | None = Field(default=None, max_length=500)
    hypothesis: str | None = Field(default=None, max_length=20_000)
    method: str | None = Field(default=None, max_length=20_000)
    dataset: str | None = Field(default=None, max_length=2_000)
    papers: list[str] = Field(default_factory=list, max_length=100)
    venue: str | None = Field(default=None, max_length=200)


class PointActionRequest(BaseModel):
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    reason: str | None = Field(default=None, max_length=2_000)
    direction_confirmed: bool = False
    primary_venue: str | None = Field(default=None, max_length=200)
    negative_memory: bool = False
    stage: Stage | None = Field(default=None, description="advance_stage: the stage to move to")
    confirm: bool = Field(default=False, description="purge: must be true (deleting cannot be undone)")


class ScoreReviewRequest(BaseModel):
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    value: float | None = Field(
        default=None, ge=0, le=5, allow_inf_nan=False, description="The score you settle on; omitted: keep the mean"
    )
    note: str = Field(min_length=1, max_length=2_000, description="Why (shown with the score)")


class PatchPointRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    revision: int = Field(ge=0)
    patch: dict[str, Any] | None = None


# --- serialisation ----------------------------------------------------------------------------
def _needs_review(point: ResearchPoint) -> bool:
    return any(score.needs_human_review for score in point.scores.values())


def point_detail(ow: OpenWorkspace, point: ResearchPoint) -> dict[str, Any]:
    svc = ow.points
    data = point.as_json()
    target = svc.primary_target(point)
    summary = svc.summary(point)
    data["primary_target"] = target
    data["composite"] = svc.composite_for(point, target)
    data["composites"] = svc.composites(point)
    data["legacy_scores"] = is_legacy(point)
    data["passes_gates"] = passes_ranking_gates(point)
    data["needs_human_review"] = _needs_review(point)
    data["highest_target"] = (
        {"target_id": summary.best_target, "level": summary.best_level.value if summary.best_level else None}
        if summary.best_target
        else None
    )
    return data


def _statuses(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    out = [s.strip() for v in values for s in v.split(",") if s.strip()]
    return out or None


# --- routes -----------------------------------------------------------------------------------
@router.get("/workspaces/{ws}/points")
def list_points(
    ow: WorkspaceDep,
    status: Annotated[list[str] | None, Query(description="Status filter (repeat or comma-separate)")] = None,
    origin: Annotated[Literal["agent", "user"] | None, Query()] = None,
    archived: Annotated[bool, Query(description="Include archived points")] = False,
    sort: Annotated[Literal["primary_score", "created", "updated"], Query()] = "primary_score",
) -> dict[str, Any]:
    svc = ow.points
    rows = svc.list(status=_statuses(status), origin=origin, include_archived=archived, sort=sort)
    state = ow.workspace.state.points
    out = []
    for row in rows:
        data = row.model_dump(mode="json")
        point = state.get(row.id)
        data["needs_human_review"] = _needs_review(point) if point is not None else False
        out.append(data)
    return items(out, total=len(out))


@router.post("/workspaces/{ws}/points", status_code=201)
def add_point(ow: WorkspaceDep, actor: ActorDep, body: Annotated[AddPointRequest, Body()]) -> dict[str, Any]:
    """Add a user point (``unverified``; queued right away with ``[points] verify_mode = "auto"``)."""
    point = ow.points.add_user_point(
        body.idea,
        title=body.title,
        hypothesis=body.hypothesis,
        method=body.method,
        dataset=body.dataset,
        papers=body.papers,
        venue=body.venue,
        actor=actor,
    )
    return point_detail(ow, point)


@router.get("/workspaces/{ws}/points/{pid}")
def get_point(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return point_detail(ow, ow.points.get(pid))


@router.patch("/workspaces/{ws}/points/{pid}")
def edit_point(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[PatchPointRequest, Body()]
) -> dict[str, Any]:
    """Edit card fields (``revision`` required; stale → 409 ``conflict``)."""
    patch = dict(body.patch) if body.patch is not None else dict(body.model_extra or {})
    if not patch:
        raise ValidationFailed("nothing to change: send the fields to edit", details={"fields": []})
    point = ow.points.edit(pid, patch, expected_revision=body.revision, actor=actor)
    return point_detail(ow, point)


@router.post("/workspaces/{ws}/points/{pid}/sync")
def sync_point_view(ow: WorkspaceDep, actor: ActorDep, pid: str) -> dict[str, Any]:
    """Import edited sections of the point's Markdown view (nothing is written on conflicts)."""
    result = ow.points.sync_view(pid, actor=actor)
    return {"result": result.model_dump(mode="json"), "point": point_detail(ow, ow.points.get(pid))}


def _guarded(
    ow: OpenWorkspace, pid: str, revision: int | None, fn: Callable[[], ResearchPoint]
) -> ResearchPoint:
    """Run ``fn`` under the workspace lock after checking ``revision`` (for commands without one)."""
    with ow.workspace.transaction():
        point = ow.points.get(pid)
        if revision is not None and revision != point.revision:
            raise ConflictError(
                f"research point {pid} changed (revision {point.revision}, expected {revision})",
                details={"point_id": pid, "revision": point.revision, "expected_revision": revision},
            )
        return fn()


def _verify(ow: OpenWorkspace, pid: str, body: PointActionRequest, actor: Any) -> ResearchPoint:
    with ow.workspace.transaction():
        point = ow.points.get(pid)
        if body.revision is not None and body.revision != point.revision:
            raise ConflictError(
                f"research point {pid} changed (revision {point.revision}, expected {body.revision})",
                details={"point_id": pid, "revision": point.revision, "expected_revision": body.revision},
            )
        action = VERIFY_ACTIONS.get(point.status)
        if action is None:
            if point.status in (PointStatus.QUEUED, PointStatus.VERIFYING):
                return point
            raise InvalidTransition(point.status, Action.REQUEST_VERIFY)
        result = ow.points.transition(
            pid, action, expected_revision=body.revision, actor=actor, reason=body.reason
        )
        assert result is not None
        return result


@router.post("/workspaces/{ws}/points/{pid}/scores/{dimension}/review")
def review_score(
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    dimension: str,
    body: Annotated[ScoreReviewRequest, Body()],
) -> dict[str, Any]:
    """Settle a score the judges disagreed on (see module docstring)."""
    point = ow.points.review_score(
        pid, dimension, note=body.note, value=body.value, expected_revision=body.revision, actor=actor
    )
    return point_detail(ow, point)


def _resume(ow: OpenWorkspace, pid: str, rev: int | None, actor: Any) -> ResearchPoint:
    def run() -> ResearchPoint:
        point = ow.points.get(pid)
        if point.flags.paused and point.flags.paused_reason == "budget":
            status = ow.budget.status("point", pid)
            if status.exhausted:
                raise PointBudgetExhausted(
                    f"the budget of research point {pid} is used up: raise it to continue",
                    details={
                        "point_id": pid,
                        "spent": round(status.spent, 6),
                        "limit": status.limit,
                        "currency": status.currency,
                    },
                )
        return ow.points.resume(pid, actor=actor)

    return _guarded(ow, pid, rev, run)


def _fine_assessment(ow: Any, pid: str) -> dict[str, Any]:
    """What happens after the select (the ``AutoAssessor`` decides the same way when the event arrives)."""
    from orange_server.jobs.auto_assess import fine_assessment_for
    from orange_server.jobs.host import get_host

    try:
        plan = fine_assessment_for(ow, pid)
    except Exception as exc:  # the select happened; the answer must not fail because of this
        log.warning("cannot plan the fine assessment of %s: %s", pid, exc)
        return {"target": None, "planned": False, "reason": "unavailable"}
    if plan.planned and (get_host() is None or getattr(ow, "jobs", None) is None):
        return {"target": plan.target, "planned": False, "reason": "unavailable"}
    return plan.as_json()


@router.post("/workspaces/{ws}/points/{pid}/{action}", response_model=None)
def point_action(
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    action: str,
    body: Annotated[PointActionRequest | None, Body()] = None,
) -> dict[str, Any] | Response:
    """``verify, select, start_work, advance_stage, complete, archive, restore, purge, pin, unpin,
    pause, resume`` (see module docstring)."""
    body = body or PointActionRequest()
    svc = ow.points
    rev = body.revision
    if action == "verify":
        point = _verify(ow, pid, body, actor)
    elif action == "select":
        selected = svc.transition(
            pid,
            Action.SELECT,
            expected_revision=rev,
            actor=actor,
            reason=body.reason,
            direction_confirmed=body.direction_confirmed,
            primary_venue=body.primary_venue,
        )
        assert selected is not None
        return {**point_detail(ow, selected), "fine_assessment": _fine_assessment(ow, pid)}
    elif action in ("start_work", "advance_stage", "complete"):
        moved = svc.transition(
            pid, Action(action), expected_revision=rev, actor=actor, reason=body.reason, stage=body.stage
        )
        assert moved is not None
        point = moved
    elif action == "purge":
        if not body.confirm:
            raise PurgeNotConfirmed(
                "deleting a research point cannot be undone: send confirm = true", details={"point_id": pid}
            )
        svc.purge(pid, expected_revision=rev, actor=actor)
        return Response(status_code=204)
    elif action == "archive":
        point = svc.archive(
            pid, body.reason, negative_memory=body.negative_memory, expected_revision=rev, actor=actor
        )
    elif action == "restore":
        point = svc.restore(pid, reason=body.reason, expected_revision=rev, actor=actor)
    elif action == "pin":
        point = _guarded(ow, pid, rev, lambda: svc.pin(pid, actor=actor))
    elif action == "unpin":
        point = _guarded(ow, pid, rev, lambda: svc.unpin(pid, actor=actor))
    elif action == "pause":
        point = _guarded(ow, pid, rev, lambda: svc.pause(pid, body.reason, actor=actor))
    elif action == "resume":
        point = _resume(ow, pid, rev, actor)
    else:
        raise ValidationFailed(
            f"unknown point action {action!r}", details={"action": action, "allowed": list(POINT_ACTIONS)}
        )
    return point_detail(ow, point)
