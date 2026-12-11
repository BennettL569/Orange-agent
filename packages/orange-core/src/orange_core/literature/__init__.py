"""Literature connectors and citation verification (plan §2, §5.8, §5.11, §5.18).

Entry points:

* :class:`LiteratureService` — ``search`` (merged, de-duplicated, privacy-reduced), ``get(key)``,
  ``verify_reference(...)`` (citation gate rules), ``check_retraction(doi)``. Build it with
  :meth:`LiteratureService.create` (``workspace=`` for the workspace cache).
* :class:`Library` — ``references/library.json`` (CSL-JSON, authoritative) + generated
  ``references/library.bib``; ``Library.for_workspace(ws)``.
* :func:`build_queries` / :func:`cheap_novelty_candidates` — helpers for the explore pipeline.
* :class:`Work` — the normalised record; ``Work.to_work_ref()`` gives the shared
  :class:`~orange_core.shared_types.WorkRef`.
* :func:`keywords_only` — the privacy reduction applied to free-text queries.
"""

from __future__ import annotations

from orange_core.literature.errors import (
    CreditsExhausted,
    InvalidIdentifier,
    InvalidQuery,
    LibraryConflict,
    LibraryEntryNotFound,
    LibraryInvalid,
    LiteratureError,
    OfflineCacheMiss,
    PrivacyRestricted,
    SourceAuthFailed,
    SourceBlocked,
    SourceRateLimited,
    SourceUnavailable,
    VerificationMismatch,
)
from orange_core.literature.http import (
    LiteratureCalls,
    LiteratureHttp,
    OpenAlexDayUsage,
    RateLimiterRegistry,
    count_literature_calls,
    offline_scope,
)
from orange_core.literature.identifiers import (
    KeyScheme,
    canonical_key,
    make_key,
    normalize_arxiv_id,
    normalize_dblp_key,
    normalize_doi,
    normalize_openalex_id,
    parse_identifier,
    parse_key,
)
from orange_core.literature.keywords import extract_keywords, keywords_only, normalize_query
from orange_core.literature.language import (
    SOURCE_LANGUAGES,
    primary_retrieval_language,
    retrieval_languages,
    source_search_languages,
)
from orange_core.literature.library import Library, LibraryEntry, citekey_base, make_citekey, render_bibtex
from orange_core.literature.matching import check_candidate, title_similarity
from orange_core.literature.model import (
    Author,
    RetractionNotice,
    RetractionStatus,
    Work,
    WorkIds,
    WorkType,
    merge_works,
    reconstruct_abstract,
)
from orange_core.literature.queries import (
    NoveltyCandidates,
    QuerySet,
    build_queries,
    cheap_novelty_candidates,
    query_signature,
)
from orange_core.literature.service import (
    IssueCode,
    LiteratureConfig,
    LiteratureService,
    LiteratureSettings,
    SearchResults,
    SourceQuery,
    VerificationIssue,
    VerificationMethod,
    VerificationRecord,
    VerificationResult,
)

__all__ = [
    "SOURCE_LANGUAGES",
    "Author",
    "CreditsExhausted",
    "InvalidIdentifier",
    "InvalidQuery",
    "IssueCode",
    "KeyScheme",
    "Library",
    "LibraryConflict",
    "LibraryEntry",
    "LibraryEntryNotFound",
    "LibraryInvalid",
    "LiteratureCalls",
    "LiteratureConfig",
    "LiteratureError",
    "LiteratureHttp",
    "LiteratureService",
    "LiteratureSettings",
    "NoveltyCandidates",
    "OfflineCacheMiss",
    "OpenAlexDayUsage",
    "PrivacyRestricted",
    "QuerySet",
    "RateLimiterRegistry",
    "RetractionNotice",
    "RetractionStatus",
    "SearchResults",
    "SourceAuthFailed",
    "SourceBlocked",
    "SourceQuery",
    "SourceRateLimited",
    "SourceUnavailable",
    "VerificationIssue",
    "VerificationMethod",
    "VerificationMismatch",
    "VerificationRecord",
    "VerificationResult",
    "Work",
    "WorkIds",
    "WorkType",
    "build_queries",
    "canonical_key",
    "cheap_novelty_candidates",
    "check_candidate",
    "citekey_base",
    "count_literature_calls",
    "extract_keywords",
    "keywords_only",
    "make_citekey",
    "make_key",
    "merge_works",
    "normalize_arxiv_id",
    "normalize_dblp_key",
    "normalize_doi",
    "normalize_openalex_id",
    "normalize_query",
    "offline_scope",
    "parse_identifier",
    "parse_key",
    "primary_retrieval_language",
    "query_signature",
    "reconstruct_abstract",
    "render_bibtex",
    "retrieval_languages",
    "source_search_languages",
    "title_similarity",
]
