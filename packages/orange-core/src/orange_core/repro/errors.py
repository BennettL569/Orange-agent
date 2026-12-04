"""Reproduction-package errors (messages in ``errors.repro.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "ReproDestinationExists",
    "ReproDestinationInvalid",
    "ReproNotFound",
    "ReproNothingToExport",
    "ReproWriteFailed",
]


class ReproNothingToExport(ValidationFailed):
    """Neither the paper nor the given runs name a run whose results can be cited."""

    code = "repro.nothing_to_export"


class ReproDestinationInvalid(ValidationFailed):
    """The destination cannot be used (``details.reason``: ``not_absolute``, ``internal``, ``parent_missing``)."""

    code = "repro.destination_invalid"


class ReproDestinationExists(ConflictError):
    """Something already exists at the destination (Orange never overwrites it)."""

    code = "repro.destination_exists"


class ReproWriteFailed(OrangeError):
    """Writing the package failed (``details.reason``: ``no_space`` or ``write_failed``); nothing partial is
    left behind."""

    code = "repro.write_failed"
    http_status = 507


class ReproNotFound(NotFoundError):
    """No reproduction package of that name in ``results/repro/``."""

    code = "repro.not_found"
