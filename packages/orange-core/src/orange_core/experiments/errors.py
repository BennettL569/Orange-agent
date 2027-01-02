"""Experiment / run errors (stable codes; messages in ``content/locales/<loc>/errors.compute.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "ExperimentNotFound",
    "ExperimentPointMismatch",
    "ExperimentPointNotFound",
    "InvalidRunMark",
    "LedgerUnreadable",
    "RunAlreadyImported",
    "RunImportInvalid",
    "RunImportPathInvalid",
    "RunImportStorageFailed",
    "RunImportSymlinkEscape",
    "RunImportTooLarge",
    "RunNotCitable",
    "RunNotFound",
    "RunVoidFinal",
    "RunVoidReasonRequired",
]


class ExperimentNotFound(NotFoundError):
    code = "experiment.not_found"


class ExperimentPointNotFound(NotFoundError):
    """The research point named for an experiment or run does not exist."""

    code = "experiment.point_not_found"


class ExperimentPointMismatch(ValidationFailed):
    """The run names another research point than its experiment."""

    code = "experiment.point_mismatch"


class RunNotFound(NotFoundError):
    code = "run.not_found"


class RunImportPathInvalid(ValidationFailed):
    """The folder to import cannot be used (``details.reason``: ``not_found``, ``not_directory``,
    ``not_absolute``, ``inside_workspace_state``, ``contains_workspace``; for one file or folder
    in it, with ``details.path``: ``unreadable``, ``changed`` (replaced or still being written
    while it was imported), ``name_collision``, ``name_too_long``)."""

    code = "run.import_path_invalid"


class RunImportStorageFailed(OrangeError):
    """Copying into the workspace failed (``details.reason``: ``no_space`` or ``write_failed``);
    nothing was imported."""

    code = "run.import_storage_failed"
    http_status = 507


class LedgerUnreadable(OrangeError):
    """``results/ledger.jsonl`` is there, but cannot be read."""

    code = "run.ledger_unreadable"
    http_status = 500


class RunAlreadyImported(ConflictError):
    """The same files (same relative paths and SHA-256) were already imported as ``details.run``;
    importing them again would duplicate the evidence. ``allow_duplicate`` overrides it. Void runs
    do not count (their results may be imported again)."""

    code = "run.already_imported"


class RunImportSymlinkEscape(ValidationFailed):
    """A symbolic link in the folder points outside it (``details.path``): nothing is imported."""

    code = "run.import_symlink_escape"


class RunImportTooLarge(ValidationFailed):
    """The folder exceeds an import limit (``details``: ``what``, ``limit``, ``value``)."""

    code = "run.import_too_large"
    http_status = 413


class RunImportInvalid(ValidationFailed):
    """The folder holds nothing Orange can import (no run.json, metrics or log)."""

    code = "run.import_invalid"


class InvalidRunMark(ValidationFailed):
    code = "run.invalid_mark"


class RunVoidReasonRequired(ValidationFailed):
    """Marking a run void needs a reason (it is kept with the run)."""

    code = "run.void_reason_required"


class RunVoidFinal(ConflictError):
    """A void run stays void: it can never be cited (plan §5.10)."""

    code = "run.void_final"


class RunNotCitable(ConflictError):
    """The run is void; its numbers cannot be cited."""

    code = "run.not_citable"
