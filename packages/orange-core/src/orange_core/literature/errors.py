"""Errors raised by the literature package (stable codes ``literature.*``; messages ``errors.literature.*``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError

__all__ = [
    "CreditsExhausted",
    "InvalidIdentifier",
    "InvalidQuery",
    "LibraryConflict",
    "LibraryEntryNotFound",
    "LibraryInvalid",
    "LiteratureError",
    "LookupUnsupported",
    "OfflineCacheMiss",
    "PrivacyRestricted",
    "SourceAuthFailed",
    "SourceBlocked",
    "SourceRateLimited",
    "SourceUnavailable",
    "VerificationMismatch",
]


class LiteratureError(OrangeError):
    """Base class of every literature error. ``details["source"]`` names the service when known."""

    code = "literature.error"
    http_status = 502


class SourceUnavailable(LiteratureError):
    """A literature service could not be reached or kept failing (network error, 5xx after retries)."""

    code = "literature.source_unavailable"
    http_status = 502


class SourceRateLimited(LiteratureError):
    """The service kept answering 429/503, or asked us to wait longer than we are willing to."""

    code = "literature.rate_limited"
    http_status = 503


class CreditsExhausted(SourceRateLimited):
    """The OpenAlex daily credit budget is used up (resets at 00:00 UTC)."""

    code = "literature.credits_exhausted"


class SourceAuthFailed(LiteratureError):
    """The configured API key was rejected (OpenAlex 401). A wrong key never falls back to keyless."""

    code = "literature.auth_failed"


class SourceBlocked(LiteratureError):
    """The service refused us (Crossref 403 manual block, dblp Anubis bot wall). Not retried."""

    code = "literature.blocked"


class OfflineCacheMiss(LiteratureError):
    """Offline (cache-only) mode and the response is not in the HTTP cache."""

    code = "literature.offline_miss"
    http_status = 503


class InvalidIdentifier(LiteratureError):
    """A DOI / arXiv id / OpenAlex id / dblp key / work key is malformed."""

    code = "literature.invalid_identifier"
    http_status = 422


class LookupUnsupported(LiteratureError):
    """No enabled service can look this kind of identifier up. ``details.reason``:
    ``no_anonymous_lookup`` — an OpenReview id (OpenReview answers id lookups of anonymous clients with a
    bot wall; it is checked through the paper's title instead); ``disabled`` — the services that could
    are not among the project's literature sources (a PubMed id without Europe PMC); ``details.source``
    names the service to add."""

    code = "literature.lookup_unsupported"
    http_status = 422


class InvalidQuery(LiteratureError):
    """The query is empty after privacy reduction, or a service rejected its parameters (HTTP 400)."""

    code = "literature.invalid_query"
    http_status = 422


class PrivacyRestricted(LiteratureError):
    """The project's ``literature.external_search`` setting forbids this request (e.g. semantic search)."""

    code = "literature.privacy_restricted"
    http_status = 403


class LibraryInvalid(LiteratureError):
    """``references/library.json`` is not a valid CSL-JSON array."""

    code = "literature.library_invalid"
    http_status = 500


class VerificationMismatch(LiteratureError):
    """A verification record was attached to a library entry of a different work (its ``work_key`` is
    not one of the entry's identifiers)."""

    code = "literature.verification_mismatch"
    http_status = 422


class LibraryEntryNotFound(NotFoundError):
    code = "literature.entry_not_found"


class LibraryConflict(ConflictError):
    """Citekey already taken, or the entry's revision changed since it was read."""

    code = "literature.library_conflict"
