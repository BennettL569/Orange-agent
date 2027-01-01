"""Experiment-plan errors (stable codes; messages in ``content/locales/<loc>/errors.plans.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, ValidationFailed

__all__ = [
    "PlanIncomplete",
    "PlanInvalid",
    "PlanMetricUnknown",
    "PlanNotLocked",
    "PlanPointArchived",
    "PlanReasonRequired",
    "PlanRunUnknown",
    "PlanUnchanged",
    "PlanVersionNotFound",
]


class PlanInvalid(ValidationFailed):
    """Fields that cannot be used (``details.errors``: ``[{field: "metrics.1.name", code, limit?}]``; the texts
    of the codes are ``plans.problem.<code>``)."""

    code = "plan.invalid"


class PlanIncomplete(ValidationFailed):
    """Fields that locking needs are empty (``details.missing``, as :func:`orange_core.plans.model.missing`)."""

    code = "plan.incomplete"


class PlanReasonRequired(ValidationFailed):
    """From version 2 a lock says why the plan changes."""

    code = "plan.reason_required"


class PlanUnchanged(ValidationFailed):
    """The plan to lock says the same as the version in force."""

    code = "plan.unchanged"


class PlanNotLocked(ConflictError):
    """Runs, values and the verdict belong to a locked plan."""

    code = "plan.not_locked"


class PlanVersionNotFound(NotFoundError):
    code = "plan.version_not_found"


class PlanRunUnknown(ValidationFailed):
    """The run does not exist or belongs to another point (``details.runs``)."""

    code = "plan.run_unknown"


class PlanMetricUnknown(ValidationFailed):
    """No version of the plan names this metric (``details.metrics``)."""

    code = "plan.metric_unknown"


class PlanPointArchived(ConflictError):
    code = "plan.point_archived"
