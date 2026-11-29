"""Errors of the writing package export (codes ``papers.*``, messages ``errors.papers.*``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "PackDestinationExists",
    "PackDestinationInvalid",
    "PackNoPoints",
    "PackNotFound",
    "PackTooManyPoints",
    "PackWriteFailed",
]


class PackNoPoints(ValidationFailed):
    """A writing package needs at least one research point."""

    code = "papers.no_points"


class PackTooManyPoints(ValidationFailed):
    """More points than one package takes (``details.max``)."""

    code = "papers.too_many_points"


class PackDestinationInvalid(ValidationFailed):
    """The destination cannot be used. ``details.reason``: ``not_absolute``, ``internal`` (inside the
    workspace's ``.orange``, ``.orange-cache`` or ``.git``), ``parent_missing``, ``not_a_directory``."""

    code = "papers.destination_invalid"


class PackDestinationExists(ConflictError):
    """Something already exists at the destination (Orange never overwrites it)."""

    code = "papers.destination_exists"


class PackWriteFailed(OrangeError):
    """Writing the package failed (disk full, permissions …); nothing partial is left behind."""

    code = "papers.write_failed"
    http_status = 507


class PackNotFound(NotFoundError):
    """No writing package of that name in ``papers/packs/``."""

    code = "papers.pack_not_found"
