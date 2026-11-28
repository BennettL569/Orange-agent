"""Error codes of the durable-jobs area (messages: ``content/locales/<locale>/errors.jobs.json``).

Job errors owned by the exploration engine are reused as they are: ``job.not_found``,
``job.already_running``, ``job.invalid_transition`` and ``report.not_found``
(:mod:`orange_core.explore.jobs`)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "BudgetStillExhausted",
    "InvalidJobKind",
    "InvalidJobParams",
    "JobStepError",
    "JobsUnavailable",
    "OrphanNotFound",
    "WorkspaceUnreachable",
]


class BudgetStillExhausted(ConflictError):
    """``resume`` of a job paused because its budget ran out, while that budget (the job's or the
    project's, ``details.scope``) is still used up: the job would pause again at once."""

    code = "jobs.budget_exhausted"


class JobsUnavailable(OrangeError):
    """The durable-job engine (DBOS) is not running in this server process."""

    code = "jobs.unavailable"
    http_status = 503


class InvalidJobKind(ValidationFailed):
    code = "jobs.invalid_kind"


class InvalidJobParams(ValidationFailed):
    code = "jobs.invalid_params"


class OrphanNotFound(NotFoundError):
    code = "jobs.orphan_not_found"


class WorkspaceUnreachable(ConflictError):
    """The workspace folder of an orphaned job is still not reachable (drive not mounted ...)."""

    code = "jobs.workspace_unreachable"


class JobStepError(OrangeError):
    """Stand-in for a step exception that cannot be stored by DBOS (not picklable).

    ``details`` keeps the original ``code`` (for Orange errors) and exception type name.
    """

    code = "jobs.step_failed"
    http_status = 500
