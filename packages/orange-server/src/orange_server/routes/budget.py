"""``GET /workspaces/{ws}/budget`` (+ ``POST …/budget/raise``, ``GET …/budget/report``).

``GET …/budget/report?job=&since=`` is the cost baseline of plan M0 P1-4
(:func:`orange_core.budget.report.build_report`): P50 / P90 of tokens, cost and literature requests
per point, per verification and per stage, and the check of the median verification cost against
``[budget] verify_cost_target``. ``since`` is a UTC date (``YYYY-MM-DD``).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.budget.report import build_report
from orange_core.errors import ConflictError
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, WorkspaceDep
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["budget"])

UNATTRIBUTED = "unattributed"
_FINISHED_JOB_STATES = frozenset({"completed", "failed", "cancelled"})


class BudgetNoLimit(ConflictError):
    """A raise of a scope without a limit (it would change nothing: there is nothing to run out)."""

    code = "budget.no_limit"


class BudgetJobFinished(ConflictError):
    """A raise for a job that has ended (no run can use it)."""

    code = "budget.job_finished"


def _money(value: float | None) -> float | None:
    """Display amount (USD ↔ CNY conversions leave float noise such as 14.999999999999998)."""
    return None if value is None else round(value, 6)


def _rows(ow: OpenWorkspace, by: str) -> dict[str, float]:
    summary = ow.budget.summary(by)
    return {(row.key if row.key is not None else UNATTRIBUTED): round(row.cost, 6) for row in summary.rows}


def budget_summary(ow: OpenWorkspace) -> dict[str, Any]:
    """Project budget in the display currency: ``{currency, limit, spent, remaining, exhausted, by_role,
    by_stage, by_point, by_job, by_model, by_day, spent_usd, unknown_cost_calls}`` (``limit=None`` = no
    limit; ``by_day`` keys are UTC dates ``YYYY-MM-DD``)."""
    status = ow.budget.status("project")
    total = ow.budget.summary("role").total
    return {
        "currency": status.currency,
        "limit": _money(status.limit),
        "spent": _money(status.spent),
        "remaining": _money(status.remaining),
        "exhausted": status.exhausted,
        "spent_usd": round(status.spent_usd, 6),
        "usd_to_cny": ow.budget.usd_to_cny,
        "calls": total.calls,
        "unknown_cost_calls": total.unknown_cost_calls,
        "by_role": _rows(ow, "role"),
        "by_stage": _rows(ow, "stage"),
        "by_point": _rows(ow, "point"),
        "by_job": _rows(ow, "job"),
        "by_model": _rows(ow, "model"),
        "by_day": _rows(ow, "day"),
    }


class RaiseRequest(BaseModel):
    amount: float = Field(
        gt=0,
        allow_inf_nan=False,
        description="Amount to add, in `currency` (default: the project currency)",
    )
    currency: Literal["CNY", "USD"] | None = None
    scope: Literal["project", "job", "point"] = "project"
    scope_id: str | None = Field(default=None, description="Job / point id for scope job / point")


@router.get("/workspaces/{ws}/budget")
def get_budget(ow: WorkspaceDep) -> dict[str, Any]:
    return budget_summary(ow)


@router.get("/workspaces/{ws}/budget/report")
def get_budget_report(
    ow: WorkspaceDep,
    job: Annotated[str | None, Query(max_length=16, description="Only this job (J0001)")] = None,
    since: Annotated[date | None, Query(description="Only calls on or after this UTC date")] = None,
) -> dict[str, Any]:
    """Cost baseline (plan P1-4): per point / verification / stage P50 and P90, target check."""
    return build_report(ow.budget, job_id=job or None, since=since).model_dump(mode="json")


def _job_or_none(ow: OpenWorkspace, job_id: str) -> Any:
    jobs = ow.jobs
    if jobs is None:
        return None
    try:
        return jobs.get(job_id)
    except Exception:  # unknown job: its budget is a plain scope
        return None


@router.post("/workspaces/{ws}/budget/raise")
def raise_budget(ow: WorkspaceDep, actor: ActorDep, body: Annotated[RaiseRequest, Body()]) -> dict[str, Any]:
    """ "Add budget and continue" (``budget.raised``); paused jobs may be resumed afterwards. A point
    paused because its own budget ran out (``flags.paused_reason = "budget"``) is resumed by a point
    raise that leaves budget (``resumed_points``).

    Refused (409) when it would change nothing: ``budget.job_finished`` for a job that has ended,
    ``budget.no_limit`` for a scope without a limit (``details.scope``)."""
    if body.scope == "job" and body.scope_id:
        job = _job_or_none(ow, body.scope_id)
        if job is not None:
            state = getattr(job.state, "value", job.state)
            if state in _FINISHED_JOB_STATES:
                raise BudgetJobFinished(
                    f"job {job.id} has ended ({state}): its budget cannot be used any more",
                    details={"job_id": job.id, "state": state},
                )
    status = ow.budget.status(body.scope, body.scope_id)
    if status.limit is None:
        raise BudgetNoLimit(
            f"the {body.scope} budget has no limit: there is nothing to raise",
            details={"scope": body.scope, "scope_id": body.scope_id or ""},
        )
    ow.budget.raise_limit(body.scope, body.scope_id, body.amount, body.currency, actor=actor)
    out = budget_summary(ow)
    if body.scope != "project":
        out["scope_status"] = ow.budget.status(body.scope, body.scope_id).model_dump(mode="json")
    if body.scope == "point" and body.scope_id:
        out["resumed_points"] = _resume_budget_paused(ow, body.scope_id, actor)
    return out


def _resume_budget_paused(ow: OpenWorkspace, pid: str, actor: Any) -> list[str]:
    """A point paused because its own budget ran out continues once that budget is no longer exhausted
    (it is still queued: the next verification takes it). Returns ``[pid]`` when it was resumed."""
    if not ow.points.exists(pid):
        return []
    point = ow.points.get(pid)
    if not point.flags.paused or point.flags.paused_reason != "budget":
        return []
    if ow.budget.status("point", pid).exhausted:
        return []
    ow.points.resume(pid, actor=actor)
    return [pid]
