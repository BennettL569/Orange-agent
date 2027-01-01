"""The experiment plan of a research point (``orange_core.plans``): a document that a person carries out. Orange
runs nothing of it, and nothing here starts a job.

* ``GET …/points/{pid}/plan?version=&locale=`` → the view (:class:`PlanPage`): draft, what the card says already
  (``prefill``), what locking still needs (``missing``), the versions, ``current`` (the one in force, or ``version``),
  and ``comparison``, the plan beside the imported results. ``evidence_since``: runs of the recorded evidence of which
  the user has said something else since. Writes nothing, so it works in a read-only project.
  ``target``: what the point's target venue expects of evidence, null when it expects none.
* ``PUT …/points/{pid}/plan`` ``{plan | null, draft_seq}`` → the view. The whole draft, complete or not; ``null``
  discards it.
* ``POST …/points/{pid}/plan/lock`` ``{plan?, reason?, count_earlier_runs?, draft_seq, plan_seq}`` → the view. Locks
  ``plan``, without one the draft. From version 2 ``reason`` is needed. Runs from before the first lock are left out of
  the plan unless ``count_earlier_runs``.
* ``POST …/points/{pid}/plan/match`` ``{runs?, values?, plan_seq}`` → the view. ``runs``: ``{R0004: {kind, name?,
  datasets?, why?} | null}``, what a run is in the plan; ``values``: ``{accuracy: [{name, split?, dataset?}] |
  "not_measured" | null}``, which values of the results are a planned metric. Only the named keys change, each as a
  whole; ``null`` forgets what was said.
* ``POST …/points/{pid}/plan/verdict`` ``{verdict | null, note?}`` → the view. The user's own word on what counts as
  success.
* ``GET …/points/{pid}/plan/export?version=&draft=&locale=`` → the sheet as a Markdown attachment: the version in force
  (or ``version``); with ``draft``, or while nothing is locked, what a lock would lock now: the draft, or the version
  in force or what the card says, with the card's hypothesis and method as they are now.

``archived`` in the view: the point is archived and takes no changes (409 ``plan.point_archived``).
``draft_seq`` and ``plan_seq`` are the numbers of the view that the request was made from; another number is a 409
``conflict``. Refusals: 422 ``plan.invalid`` (``details.errors``: ``[{field, code, limit?}]``), ``plan.incomplete``
(``details.missing``), ``plan.reason_required``, ``plan.unchanged``, ``plan.run_unknown``, ``plan.metric_unknown``;
409 ``plan.not_locked``, ``plan.point_archived``; 404 ``plan.version_not_found``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from orange_core.explore.assess_job import resolve_profile_ref
from orange_core.plans import PlanView
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, WorkspaceDep
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["plans"])

LocaleQuery = Annotated[str | None, Query(max_length=32, description="Language of texts; default: the project's")]
VersionQuery = Annotated[int | None, Query(ge=1, description="Show this version; default: the one in force")]
DraftSeq = Annotated[int, Field(ge=0, description="draft_seq of the view (another one by now → 409)")]
PlanSeq = Annotated[int, Field(ge=0, description="plan_seq of the view (another one by now → 409)")]


class PlanTarget(BaseModel):
    """What the target venue of the point expects of experiment evidence, as a plan has to provide for it."""

    id: str
    name: str
    E_min: float
    min_seeds: int
    """Seeds per side: what the venue names, and at least the 3 that evidence above 2 needs."""
    ablation: bool
    """Evidence above 3 needs an ablation."""


class PlanPage(PlanView):
    target: PlanTarget | None


class SavePlanRequest(BaseModel):
    plan: dict[str, Any] | None = Field(description="The whole draft (as draft in the view); null discards it")
    draft_seq: DraftSeq


class LockPlanRequest(BaseModel):
    plan: dict[str, Any] | None = Field(default=None, description="Without it the draft is locked")
    reason: str = Field(default="", description="Why the plan changes (needed from version 2)")
    count_earlier_runs: bool = Field(default=False, strict=True, description="First lock: runs from before count")
    draft_seq: DraftSeq
    plan_seq: PlanSeq


class MatchPlanRequest(BaseModel):
    runs: dict[str, Any] = Field(default_factory=dict, max_length=2000, description="What a run is in the plan")
    values: dict[str, Any] = Field(default_factory=dict, max_length=100, description="Which values a metric is")
    plan_seq: PlanSeq


class PlanVerdictRequest(BaseModel):
    verdict: Literal["reached", "not_reached", "unclear"] | None
    note: str = ""


def _target(ow: OpenWorkspace, pid: str, locale: str) -> PlanTarget | None:
    found = resolve_profile_ref(ow.venues, ow.points.primary_target(ow.points.get(pid)))
    if found is None:
        return None
    profile = ow.venues.get(found)
    bar = profile.evidence_bar
    if not bar.E_min:
        return None
    return PlanTarget(
        id=found,
        name=profile.name.get(locale),
        E_min=bar.E_min,
        min_seeds=max(bar.min_seeds or 1, 3 if bar.E_min > 2 else 1),
        ablation=bar.E_min > 3,
    )


def _page(ow: OpenWorkspace, pid: str, locale: str | None, version: int | None = None) -> PlanPage:
    view = ow.plans.view(pid, version)
    locale = locale or ow.workspace.config.locale.ui_locale
    fields = {name: getattr(view, name) for name in PlanView.model_fields}
    return PlanPage(**fields, target=_target(ow, pid, locale))


@router.get("/workspaces/{ws}/points/{pid}/plan")
def get_plan(ow: WorkspaceDep, pid: str, version: VersionQuery = None, locale: LocaleQuery = None) -> PlanPage:
    return _page(ow, pid, locale, version)


@router.put("/workspaces/{ws}/points/{pid}/plan")
def save_plan(
    ow: WorkspaceDep, pid: str, body: SavePlanRequest, actor: ActorDep, locale: LocaleQuery = None
) -> PlanPage:
    ow.plans.save_draft(pid, body.plan, draft_seq=body.draft_seq, actor=actor)
    return _page(ow, pid, locale)


@router.post("/workspaces/{ws}/points/{pid}/plan/lock")
def lock_plan(
    ow: WorkspaceDep, pid: str, body: LockPlanRequest, actor: ActorDep, locale: LocaleQuery = None
) -> PlanPage:
    ow.plans.lock(
        pid,
        plan=body.plan,
        reason=body.reason,
        count_earlier_runs=body.count_earlier_runs,
        draft_seq=body.draft_seq,
        plan_seq=body.plan_seq,
        actor=actor,
    )
    return _page(ow, pid, locale)


@router.post("/workspaces/{ws}/points/{pid}/plan/match")
def match_plan(
    ow: WorkspaceDep, pid: str, body: MatchPlanRequest, actor: ActorDep, locale: LocaleQuery = None
) -> PlanPage:
    ow.plans.match(pid, runs=body.runs, values=body.values, plan_seq=body.plan_seq, actor=actor)
    return _page(ow, pid, locale)


@router.post("/workspaces/{ws}/points/{pid}/plan/verdict")
def judge_plan(
    ow: WorkspaceDep, pid: str, body: PlanVerdictRequest, actor: ActorDep, locale: LocaleQuery = None
) -> PlanPage:
    ow.plans.judge(pid, body.verdict, note=body.note, actor=actor)
    return _page(ow, pid, locale)


@router.get("/workspaces/{ws}/points/{pid}/plan/export", response_class=Response)
def export_plan(
    ow: WorkspaceDep,
    pid: str,
    version: VersionQuery = None,
    draft: Annotated[bool, Query(description="The draft, although a version is locked")] = False,
    locale: LocaleQuery = None,
) -> Response:
    name, text = ow.plans.export(pid, version=version, draft=draft, locale=locale)
    return Response(
        content=text,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"},
    )
