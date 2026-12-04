"""Dataset registry errors (stable codes; messages in ``content/locales/<loc>/errors.data.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "DataImportSymlinkEscape",
    "DataImportTooLarge",
    "DataInvalid",
    "DataPathInvalid",
    "DataStorageFailed",
    "DatasetAlreadyRegistered",
    "DatasetNotFound",
]


class DatasetNotFound(NotFoundError):
    code = "data.not_found"


class DataInvalid(ValidationFailed):
    """A field of the request cannot be used (``details.field``: ``name``, ``kind`` …)."""

    code = "data.invalid"


class DataPathInvalid(ValidationFailed):
    """The file or folder cannot be used (``details.reason``: ``not_absolute``, ``not_found``,
    ``not_directory``, ``contains_workspace``, ``inside_workspace_state``, ``not_inside_data``, ``link``,
    ``hidden``, ``empty``; for one file in it, with ``details.path``: ``unreadable``, ``changed`` (replaced
    or still being written while it was copied), ``unsafe_name``)."""

    code = "data.path_invalid"


class DataImportSymlinkEscape(ValidationFailed):
    """A symbolic link in the folder points outside it (``details.path``): nothing is imported."""

    code = "data.import_symlink_escape"


class DataImportTooLarge(ValidationFailed):
    """The data exceed an import limit or the free space (``details``: ``what`` = ``files`` / ``total`` /
    ``free_space``, ``limit``, ``value``)."""

    code = "data.import_too_large"
    http_status = 413


class DataStorageFailed(OrangeError):
    """Writing into the workspace's ``data/`` folder failed (``details.reason``: ``no_space`` or
    ``write_failed``); nothing was registered."""

    code = "data.storage_failed"
    http_status = 507


class DatasetAlreadyRegistered(ConflictError):
    """The path is a registered dataset, lies inside one or contains one (``details.dataset``)."""

    code = "data.already_registered"
