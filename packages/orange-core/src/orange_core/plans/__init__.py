"""Experiment plans: what a person is going to run for a research point, written down and dated before.

Orange runs no experiment: no script, no job. See :mod:`~orange_core.plans.service`.

* :mod:`~orange_core.plans.model` — what a plan says, what is missing, what changed
* :mod:`~orange_core.plans.events` — slice ``plans`` (``plan.saved``, ``plan.locked``, ``plan.matched``, ``plan.judged``)
* :mod:`~orange_core.plans.service` — :class:`PlanService`, the only writer of ``plan.*`` events
* :mod:`~orange_core.plans.rules` — the results beside the plan, and two rigor items of experiment evidence
* :mod:`~orange_core.plans.comparison` — what a client shows of that
* :mod:`~orange_core.plans.files` — ``contract.yaml`` in the folder of the experiment
* :mod:`~orange_core.plans.sheet` — the sheet to read, print or hand on
"""

from __future__ import annotations

from orange_core.plans.errors import (
    PlanIncomplete,
    PlanInvalid,
    PlanMetricUnknown,
    PlanNotLocked,
    PlanPointArchived,
    PlanReasonRequired,
    PlanRunUnknown,
    PlanUnchanged,
    PlanVersionNotFound,
)
from orange_core.plans.events import PlanVersion, PointPlan
from orange_core.plans.model import PlanContent, missing, norm, parse_plan
from orange_core.plans.service import PlanService, PlanView

__all__ = [
    "PlanContent",
    "PlanIncomplete",
    "PlanInvalid",
    "PlanMetricUnknown",
    "PlanNotLocked",
    "PlanPointArchived",
    "PlanReasonRequired",
    "PlanRunUnknown",
    "PlanService",
    "PlanUnchanged",
    "PlanVersion",
    "PlanVersionNotFound",
    "PlanView",
    "PointPlan",
    "missing",
    "norm",
    "parse_plan",
]
