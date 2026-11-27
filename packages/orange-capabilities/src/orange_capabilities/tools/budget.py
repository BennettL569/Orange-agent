"""Budget tool: project spend and limit, spend by role / stage / point, active job budgets."""

from __future__ import annotations

from typing import Any

from orange_core.runtime_api import ToolContext

from orange_capabilities._common import optional, prune, require, rnd, services_of
from orange_capabilities.tools.jobs import ACTIVE_JOB_STATES, as_job_info

__all__ = ["budget_summary"]

TOP_ROWS = 10


def _rows(summary: Any) -> list[dict[str, Any]]:
    return [
        prune(
            {
                "key": row.key if row.key is not None else "(none)",
                "cost": rnd(row.cost, 4),
                "calls": row.calls,
                "unknown_cost_calls": row.unknown_cost_calls or None,
            }
        )
        for row in summary.rows[:TOP_ROWS]
    ]


def _scope(status: Any) -> dict[str, Any]:
    return {
        "spent": rnd(status.spent, 4),
        "limit": rnd(status.limit, 4),
        "remaining": rnd(status.remaining, 4),
        "exhausted": status.exhausted,
    }


def budget_summary(ctx: ToolContext) -> dict[str, Any]:
    """Money spent on model calls in this project (display currency): total and limit, top spend by
    agent role, by stage and by research point, and the budgets of active jobs."""
    services = services_of(ctx)
    budget = require(services, "budget")
    project = budget.status("project")
    by_role = budget.summary("role")
    out: dict[str, Any] = {
        "currency": project.currency,
        **_scope(project),
        "limit_source": project.limit_source,
        "calls": by_role.total.calls,
        "unknown_cost_calls": by_role.total.unknown_cost_calls,
        "by_role": _rows(by_role),
        "by_stage": _rows(budget.summary("stage")),
        "by_point": _rows(budget.summary("point")),
    }
    jobs = optional(services, "jobs")
    if jobs is not None:
        active = [as_job_info(j) for j in jobs.list()]
        out["active_jobs"] = [
            {"job_id": j.id, "kind": j.kind.value, **_scope(budget.status("job", j.id))}
            for j in active
            if j.state in ACTIVE_JOB_STATES
        ][:TOP_ROWS]
    return out
