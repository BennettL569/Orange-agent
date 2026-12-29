"""Errors of the reference library operations (stable codes ``references.*``; messages
``errors.references.*`` in ``content/locales/<locale>/errors.references.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "FulltextDownloadFailed",
    "FulltextExists",
    "FulltextFileLink",
    "FulltextNotFound",
    "FulltextNotPdf",
    "FulltextRetracted",
    "FulltextTooLarge",
    "FulltextUnreadable",
    "HostRefused",
    "ImportChanged",
    "ImportTooLarge",
    "ImportTooMany",
    "ImportUnreadable",
    "NoOpenAccess",
    "ReferenceAlreadyVerified",
    "ReferenceInputInvalid",
    "ReferenceNotVerified",
    "ReferenceRetracted",
    "ReferenceTitleRequired",
    "ReferencesError",
    "ReferencesOffline",
    "TooManyReferences",
]


class ReferencesError(OrangeError):
    """Base class of the reference library errors."""

    code = "references.error"
    http_status = 400


class ReferenceInputInvalid(ValidationFailed):
    """Neither an identifier nor a title was given (``details.field``)."""

    code = "references.invalid_input"


class ReferenceTitleRequired(ValidationFailed):
    """A work no service could find is kept unverified only with the title the user gives."""

    code = "references.title_required"


class ReferenceNotVerified(ValidationFailed):
    """The work could not be verified (``details``: ``exists``, ``issues`` — codes, ``issue_details`` —
    ``{code, blocking, details}``, ``candidates`` — near misses ``{key, title, year, authors}``). Nothing
    was written; add it with ``allow_unverified`` to keep it uncitable until it is confirmed by hand."""

    code = "references.not_verified"


class TooManyReferences(ValidationFailed):
    """Too many points or keys in one request (``details.limit``)."""

    code = "references.too_many"


class ReferenceAlreadyVerified(ConflictError):
    code = "references.already_verified"


class ReferenceRetracted(ConflictError):
    """A retracted work cannot be confirmed by hand."""

    code = "references.retracted"


class FulltextRetracted(ConflictError):
    """The work is retracted: Orange does not fetch its full text."""

    code = "references.fulltext_retracted"


class ReferencesOffline(ConflictError):
    """Nothing may be downloaded: ``details.reason`` is ``external_search_off`` (the project's literature
    access is off) or ``demo`` (demo mode never connects)."""

    code = "references.offline"


class FulltextExists(ConflictError):
    """The entry has full text already; ask again with ``refresh``."""

    code = "references.fulltext_exists"


class NoOpenAccess(NotFoundError):
    """Neither an arXiv id nor an open-access PDF is known for the work."""

    code = "references.no_open_access"


class FulltextNotFound(NotFoundError):
    code = "references.fulltext_not_found"


class HostRefused(ReferencesError):
    """A download (or one of its redirects) would go to a host that is not a public internet address,
    or not over http(s) (``details``: ``host``, ``reason``)."""

    code = "references.host_refused"
    http_status = 422


class FulltextTooLarge(ReferencesError):
    code = "references.fulltext_too_large"
    http_status = 422


class FulltextNotPdf(ReferencesError):
    """The open-access link answered with something that is not a PDF (often a publisher's web page)."""

    code = "references.fulltext_not_pdf"
    http_status = 422


class FulltextUnreadable(ReferencesError):
    """The downloaded file could not be read (``details.reason``)."""

    code = "references.fulltext_unreadable"
    http_status = 422


class FulltextFileLink(ReferencesError):
    """A file Orange would write or read is a symbolic link (``details.file``): never followed."""

    code = "references.file_link"
    http_status = 422


class FulltextDownloadFailed(ReferencesError):
    """Network or HTTP failure (``details``: ``host``, ``status``, ``error``)."""

    code = "references.download_failed"
    http_status = 502


class ImportUnreadable(ValidationFailed):
    """The imported file could not be read (``details.reason``: ``empty``, ``binary``,
    ``unrecognised``, ``formatted_list``, ``unsafe_xml``, ``no_entries``, ``invalid_base64``)."""

    code = "references.import_unreadable"


class ImportTooLarge(ValidationFailed):
    """The imported file exceeds the size limit (``details.limit_mb``)."""

    code = "references.import_too_large"


class ImportTooMany(ValidationFailed):
    """The imported file has more entries than allowed (``details.limit``, ``details.count``)."""

    code = "references.import_too_many"


class ImportChanged(ConflictError):
    """The file content changed between preview and import."""

    code = "references.import_changed"
