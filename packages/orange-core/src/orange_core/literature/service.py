"""LiteratureService: merged search, lookups, reference verification and retraction checks.

Privacy (plan §5.8 保密模式, §5.18) follows ``[literature] external_search`` of the project:

* ``keywords_only`` (default): free-text search queries are reduced by
  :func:`~orange_core.literature.keywords.keywords_only` **before** anything is sent; semantic search
  is refused (:class:`~orange_core.literature.errors.PrivacyRestricted`).
* ``full``: queries are sent as typed (tidied); OpenAlex semantic search is allowed.
* ``off``: nothing leaves the machine — every request is served from the HTTP cache only.

Reference verification sends identifiers (DOI, arXiv id, dblp key) as they are. A claimed *title* is
free text — a citation the writing agent hallucinated is often a paraphrase of the user's unpublished
idea — so it is sent verbatim only in ``full`` mode. In ``keywords_only`` mode the title lookups use
:func:`~orange_core.literature.keywords.extract_keywords` of the title instead (Crossref
``query.bibliographic`` = keywords + claimed surnames + year, OpenAlex ``search.title`` = keywords,
arXiv ``ti:"k1" AND ti:"k2" …``, dblp: titles containing the longest keywords); the candidates that
come back are still checked locally against the full claimed title (the title rule of
:mod:`~orange_core.literature.matching`: length-dependent similarity and the same content words).

Keyword exposure of a novelty lookup (the explore pipeline's quick verification,
:func:`~orange_core.literature.queries.build_queries`): up to six short queries of the idea's most
specific terms — title, problem, method **and claimed delta** — plus the explorer's own queries (or the
literature scout's keyword queries for a point without any), broadened retries (subsets of queries
already sent) and one any-term query of terms those queries contain, i.e. some 20 distinct keywords per
idea, each service receiving the same keywords; then the identifiers of the first hits for the citation
graph (:meth:`LiteratureService.citation_neighbours`). A DOI that neither Crossref nor OpenAlex knows is
also sent to ``doi.org`` (registration agency lookup, generic user agent, no contact address).

The exact outgoing query is part of every :class:`SearchResults` (``outgoing_query`` and the per-source
``requests``) and every :class:`VerificationResult` (``lookups``) for the provenance log — including
requests that failed after they were sent.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.config import AppConfig, LiteratureSection, load_app_config
from orange_core.errors import OrangeError
from orange_core.i18n import t
from orange_core.literature.errors import (
    CreditsExhausted,
    InvalidIdentifier,
    InvalidQuery,
    LiteratureError,
    OfflineCacheMiss,
    PrivacyRestricted,
    SourceUnavailable,
)
from orange_core.literature.http import (
    SERVICES,
    LiteratureHttp,
    RateLimiterRegistry,
    Sleep,
    offline_scope,
    user_agent,
)
from orange_core.literature.identifiers import (
    KeyScheme,
    is_arxiv_doi,
    make_key,
    normalize_arxiv_id,
    normalize_dblp_key,
    normalize_doi,
    parse_identifier,
)
from orange_core.literature.keywords import extract_keywords, keywords_only, normalize_query
from orange_core.literature.matching import (
    CandidateCheck,
    check_candidate,
    group_duplicates,
    is_spelling_variant,
    same_work,
)
from orange_core.literature.model import Author, RetractionNotice, RetractionStatus, Work, merge_works
from orange_core.literature.sources.arxiv import ArxivSource, title_search_query, title_terms_query
from orange_core.literature.sources.base import LiteratureSource, SourceSearch
from orange_core.literature.sources.crossref import CrossrefSource
from orange_core.literature.sources.dblp import DblpSource, title_needle, title_terms
from orange_core.literature.sources.openalex import OpenAlexSource

if TYPE_CHECKING:
    from orange_core.secrets import SecretStore
    from orange_core.workspace import Workspace

__all__ = [
    "CitationNeighbours",
    "IssueCode",
    "LiteratureConfig",
    "LiteratureService",
    "LiteratureSettings",
    "NeighbourList",
    "SearchResults",
    "SourceQuery",
    "VerificationIssue",
    "VerificationMethod",
    "VerificationRecord",
    "VerificationResult",
]

log = logging.getLogger(__name__)

#: The project-config section the service reads (``[literature]`` in ``orange.toml``).
LiteratureConfig = LiteratureSection
ExternalSearch = Literal["off", "keywords_only", "full"]
_TITLE_LOOKUP_ORDER = ("dblp", "crossref", "openalex", "arxiv")
_RESOLVERS: dict[KeyScheme, tuple[str, ...]] = {
    KeyScheme.DOI: ("openalex", "crossref"),
    KeyScheme.ARXIV: ("arxiv", "openalex"),
    KeyScheme.OPENALEX: ("openalex",),
    KeyScheme.DBLP: ("dblp",),
}
#: A "not found" from this source ends the lookup chain (it is the registry of that identifier).
_AUTHORITATIVE: dict[KeyScheme, str] = {
    KeyScheme.DOI: "crossref",
    KeyScheme.ARXIV: "arxiv",
    KeyScheme.OPENALEX: "openalex",
    KeyScheme.DBLP: "dblp",
}


#: The DOI Foundation's registration-agency lookup (``GET <url>/<doi>`` → ``[{"DOI", "RA"}]``).
DOI_RA_URL = "https://doi.org/ra"

# ============================================================================================
# settings
# ============================================================================================


class LiteratureSettings(BaseModel):
    """Effective literature settings: project ``[literature]`` merged with app-level ``[apis.*]``."""

    sources: list[str] = Field(default_factory=lambda: list(SERVICES))
    """Enabled connectors in preference order (unknown names such as ``openreview`` are dropped)."""
    external_search: ExternalSearch = "keywords_only"
    mailto: str | None = None
    """User's contact e-mail for polite pools (never invented)."""
    openalex_key_ref: str | None = None
    """Secret-store id of the OpenAlex API key (from an ``[apis.<id>]`` entry with ``kind = "openalex"``)."""
    dblp_keyword_search: bool = False
    """Include dblp in keyword searches that name no sources (``[literature] dblp_keyword_search``).
    Off by default: dblp's SPARQL endpoint times out on multi-term title scans (see
    :mod:`~orange_core.literature.sources.dblp`); title and key lookups use dblp regardless."""

    @classmethod
    def resolve(
        cls, project: LiteratureSection | None = None, app: AppConfig | None = None
    ) -> LiteratureSettings:
        section = project or LiteratureSection()
        sources = [s for s in dict.fromkeys(section.sources) if s in SERVICES]
        mailto = section.mailto
        key_ref: str | None = None
        disabled: set[str] = set()
        for api in app.apis.values() if app else ():
            kind = api.kind.lower()
            if not api.enabled:
                if kind in SERVICES:
                    disabled.add(kind)
                continue
            if kind == "openalex" and api.key_ref and key_ref is None:
                key_ref = api.key_ref
            if mailto is None and api.mailto and kind in ("crossref", "openalex", "unpaywall"):
                mailto = api.mailto
        extra = section.model_extra or {}
        return cls(
            sources=[s for s in sources if s not in disabled],
            external_search=section.external_search,
            mailto=mailto,
            openalex_key_ref=key_ref,
            dblp_keyword_search=_setting_flag(
                getattr(section, "dblp_keyword_search", None)
                if "dblp_keyword_search" not in extra
                else extra.get("dblp_keyword_search"),
                "dblp_keyword_search",
            ),
        )


_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0", ""})


def _setting_flag(value: Any, name: str) -> bool:
    """A boolean ``[literature]`` setting that may arrive as a string (``orange config set``, PATCH JSON);
    an unreadable value counts as ``False`` and is logged."""
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in _TRUE | _FALSE:
        return value.strip().lower() in _TRUE
    if isinstance(value, int):
        return value != 0
    log.warning("[literature] %s = %r is not a boolean; using false", name, value)
    return False


# ============================================================================================
# results
# ============================================================================================


class SourceQuery(BaseModel):
    """What was sent to one service (provenance)."""

    source: str
    query: str | None = None
    """Exact query as sent. Identifier lookups are written ``<scheme>:<value>`` (e.g.
    ``doi:10.1000/x``). For a failed search source: the privacy-reduced text handed to the connector
    (it may have been sent before the failure)."""
    count: int = 0
    """Works returned (0 or 1 for identifier lookups)."""
    from_cache: bool = False
    """Answered from the HTTP cache (tracked for searches only; ``False`` for lookups)."""
    error: str | None = None
    """Error code (``literature.*``) when this source failed."""


class SearchResults(BaseModel):
    """Merged, de-duplicated search results. Iterates / indexes / ``len()`` like ``list[Work]``."""

    query: str
    """The caller's query (stays local)."""
    outgoing_query: str
    """The text actually sent to the services after privacy reduction."""
    privacy_mode: ExternalSearch
    semantic: bool = False
    match: Literal["all", "any"] = "all"
    """``all``: every keyword required (the services' default); ``any``: works with any of them, the
    service's relevance order first."""
    works: list[Work] = Field(default_factory=list)
    requests: list[SourceQuery] = Field(default_factory=list)
    ranks: dict[str, dict[str, int]] = Field(default_factory=dict)
    """Work key → source → 0-based rank of the work in that source's answer (for rank fusion)."""
    searched_at: datetime = Field(default_factory=utcnow)

    def __len__(self) -> int:
        return len(self.works)

    def __iter__(self) -> Iterator[Work]:  # type: ignore[override]
        return iter(self.works)

    def __getitem__(self, index: int) -> Work:
        return self.works[index]

    @property
    def source_errors(self) -> dict[str, str]:
        return {r.source: r.error for r in self.requests if r.error}

    def provenance(self) -> dict[str, Any]:
        """Compact record for the provenance log (no abstracts)."""
        return {
            "outgoing_query": self.outgoing_query,
            "privacy_mode": self.privacy_mode,
            "semantic": self.semantic,
            "match": self.match,
            "requests": [r.model_dump(mode="json") for r in self.requests],
            "results": [w.key for w in self.works],
            "searched_at": self.searched_at.isoformat(),
        }


class VerificationMethod(StrEnum):
    DOI = "doi"
    ARXIV = "arxiv"
    DBLP = "dblp"
    CROSSREF = "crossref"
    OPENALEX = "openalex"
    ARXIV_TITLE = "arxiv_title"
    MANUAL = "manual"
    NONE = "none"


class IssueCode(StrEnum):
    INSUFFICIENT_INPUT = "insufficient_input"
    INVALID_IDENTIFIER = "invalid_identifier"
    NOT_FOUND = "not_found"
    IDENTIFIER_CONFLICT = "identifier_conflict"
    TITLE_MISMATCH = "title_mismatch"
    """The claimed title is not the found work's (similarity below the threshold, or a content word
    differs). Always blocking. ``details``: ``score``, ``found``, ``missing``, ``extra``."""
    TITLE_VARIANT = "title_variant"
    """The claimed title differs from the found work's only in spelling — a typo of a long word, or, for
    a resolved identifier whose authors and year match, a differently inflected or misspelled word
    (:func:`~orange_core.literature.matching.is_spelling_variant`): a warning; cite the record's title.
    ``details``: ``found``, ``missing``, ``extra``."""
    AUTHOR_MISMATCH = "author_mismatch"
    """``details``: ``overlap`` (percent of the claimed surnames found), ``first`` (``no`` when the
    claimed first author is not among the record's first authors)."""
    YEAR_MISMATCH = "year_mismatch"
    YEAR_DISCREPANCY = "year_discrepancy"
    """The services disagree on the year and the claimed year matches one of them (not the preferred
    record's): a warning. ``details``: ``claimed``, ``found`` (preferred year), ``years``."""
    AUTHORS_UNCHECKED = "authors_unchecked"
    YEAR_UNCHECKED = "year_unchecked"
    RETRACTED = "retracted"
    RETRACTION_UNCHECKED = "retraction_unchecked"
    """The work has a DOI but no service could tell whether it was retracted. ``details.reason``:
    ``error`` / ``no_source`` (blocking), ``unknown`` (no service knows the DOI; a warning)."""
    EXPRESSION_OF_CONCERN = "expression_of_concern"
    SOURCE_ERROR = "source_error"
    OFFLINE = "offline"
    UNVERIFIABLE_REGISTRY = "unverifiable_registry"
    """The DOI exists but is registered with an agency whose metadata Orange cannot read (CNKI, ISTIC,
    JaLC, KISTI, mEDRA, DataCite …: neither Crossref nor OpenAlex holds it). Blocking — the reference is
    not verified — but not evidence of a fabrication: confirm it by hand (``manual``).
    ``details``: ``identifier``, ``agency``."""


class VerificationIssue(BaseModel):
    """One finding of :meth:`LiteratureService.verify_reference`. Blocking issues fail the citation gate."""

    code: IssueCode
    blocking: bool = True
    details: dict[str, Any] = Field(default_factory=dict)

    @property
    def message_key(self) -> str:
        return f"literature.issue.{self.code.value}"

    def message(self, locale: str | None = None) -> str:
        """Localized explanation (catalog namespace ``literature``)."""
        return t(self.message_key, locale, **self.details)


class VerificationRecord(BaseModel):
    """Compact verification record stored with a library entry."""

    verified: bool
    exists: bool
    method: VerificationMethod
    score: float | None = None
    work_key: str | None = None
    issues: list[VerificationIssue] = Field(default_factory=list)
    note: str | None = None
    """Free-text note (e.g. what the user checked for a ``manual`` confirmation)."""
    checked_at: datetime = Field(default_factory=utcnow)


class VerificationResult(BaseModel):
    """Outcome of checking one claimed reference (citation gate, plan §5.11).

    ``exists``: a real work was found for the reference (by identifier, or by title with matching
    metadata). ``verified``: ``exists`` and no blocking issue — only verified entries may be cited.
    """

    exists: bool
    verified: bool
    work: Work | None = None
    method: VerificationMethod = VerificationMethod.NONE
    score: float | None = None
    """Title similarity (0..1) between the claimed and the found title; ``None`` if no title was claimed."""
    issues: list[VerificationIssue] = Field(default_factory=list)
    candidates: list[Work] = Field(default_factory=list)
    """Near misses when nothing matched (to help the user fix the reference)."""
    reference: dict[str, Any] = Field(default_factory=dict)
    """The reference as claimed."""
    lookups: list[SourceQuery] = Field(default_factory=list)
    """Every request made during the check, in order (provenance log): identifier lookups, title
    lookups and retraction checks."""
    checked_at: datetime = Field(default_factory=utcnow)

    @property
    def blocking_issues(self) -> list[VerificationIssue]:
        return [i for i in self.issues if i.blocking]

    def record(self) -> VerificationRecord:
        return VerificationRecord(
            verified=self.verified,
            exists=self.exists,
            method=self.method,
            score=self.score,
            work_key=self.work.key if self.work else None,
            issues=list(self.issues),
            checked_at=self.checked_at,
        )


def _issue(issue_code: IssueCode, /, *, blocking: bool = True, **details: Any) -> VerificationIssue:
    return VerificationIssue(code=issue_code, blocking=blocking, details=details)


def _error_issue(exc: LiteratureError, source: str | None = None) -> VerificationIssue:
    src = source or str(exc.details.get("source") or "")
    if isinstance(exc, OfflineCacheMiss):
        return _issue(IssueCode.OFFLINE, source=src)
    return _issue(IssueCode.SOURCE_ERROR, source=src, code=exc.code)


def _words(words: Sequence[str]) -> str:
    return ", ".join(words)


def _title_issue(check: CandidateCheck, work: Work) -> VerificationIssue:
    return _issue(
        IssueCode.TITLE_MISMATCH,
        score=round((check.title_score or 0) * 100),
        found=work.title,
        missing=_words(check.title_missing),
        extra=_words(check.title_extra),
    )


def _check_issues(
    check: CandidateCheck, work: Work, *, year: int | None, title_accepted: bool = False
) -> list[VerificationIssue]:
    """Issues of a candidate check. ``title_accepted``: the title differs only in spelling and the
    identifier evidence is overwhelming (:func:`_identifier_vouches_for_title`) — a ``title_variant``
    warning instead of a blocking ``title_mismatch``."""
    out: list[VerificationIssue] = []
    if "title" in check.failures:
        if title_accepted:
            out.append(
                _issue(
                    IssueCode.TITLE_VARIANT,
                    blocking=False,
                    found=work.title,
                    missing=_words(check.title_missing),
                    extra=_words(check.title_extra),
                )
            )
        else:
            out.append(_title_issue(check, work))
    elif check.title_typos:
        out.append(
            _issue(
                IssueCode.TITLE_VARIANT,
                blocking=False,
                found=work.title,
                missing=_words([a for a, _ in check.title_typos]),
                extra=_words([b for _, b in check.title_typos]),
            )
        )
    if "authors" in check.failures:
        out.append(
            _issue(
                IssueCode.AUTHOR_MISMATCH,
                overlap=round((check.author_overlap or 0) * 100),
                first="no" if check.first_author is False else "yes",
            )
        )
    # the year the rule compared with: the record's own, or — when that is a digitisation year — the
    # earliest dated one (matching.publication_years)
    found_year = year + check.year_delta if year is not None and check.year_delta is not None else work.year
    if "year" in check.failures:
        out.append(_issue(IssueCode.YEAR_MISMATCH, claimed=year, found=found_year))
    elif check.year_discrepancy:
        out.append(
            _issue(
                IssueCode.YEAR_DISCREPANCY,
                blocking=False,
                claimed=year,
                found=work.year,
                years=", ".join(str(y) for y in check.years),
            )
        )
    if "authors" in check.unchecked:
        out.append(_issue(IssueCode.AUTHORS_UNCHECKED, blocking=False))
    if "year" in check.unchecked:
        out.append(_issue(IssueCode.YEAR_UNCHECKED, blocking=False))
    return out


def _identifier_vouches_for_title(
    check: CandidateCheck, *, authors: Sequence[str | Author] | None, year: int | None
) -> bool:
    """Overwhelming evidence for a resolved identifier whose record's title differs from the claimed
    one *only in spelling*: the identifier was given by the user and resolved, the authors were claimed
    and checked (overlap and first author), the year was claimed and is the record's year (±1, no
    discrepancy), the titles are similar enough for their length, and every differing word pairs up
    with a spelling variant (:func:`~orange_core.literature.matching.is_spelling_variant`: another
    inflection, one dropped / added / swapped letter). A substituted word — ``Image`` / ``Video``,
    ``Selective`` / ``Structured`` — or a negation (``entscheidbare`` / ``unentscheidbare``) is never
    vouched for: a real identifier with a slightly changed title is a common shape of a fabricated
    citation. Never used for title lookups."""
    if check.failures != ["title"] or not authors or year is None:
        return False
    if check.author_overlap is None or check.year_delta is None or check.year_discrepancy:
        return False
    if check.title_score is None or check.title_threshold is None or check.title_score < check.title_threshold:
        return False
    missing, extra = list(check.title_missing), list(check.title_extra)
    if not missing or len(missing) != len(extra):
        return False
    for word in missing:
        match = next((other for other in extra if is_spelling_variant(word, other)), None)
        if match is None:
            return False
        extra.remove(match)
    return True


def _year_needs_sources(check: CandidateCheck, work: Work, year: int | None) -> bool:
    """Other services' records of the same work should be consulted for the year: the claimed year
    failed (or could not be checked) on one record while the authors did not fail (legacy proceedings,
    print vs. online, preprint vs. published) — or it passed on a record that no registry dated
    (OpenAlex's ``publication_year`` may be a digitisation year; Crossref or dblp would say)."""
    if year is None or "authors" in check.failures:
        return False
    if "year" in check.failures or "year" in check.unchecked:
        return True
    return not work.dated_years and _has_registry_id(work)


def _retraction_findings(
    status: RetractionStatus | None, retracted: bool | None, *, can_check: bool
) -> tuple[bool | None, list[VerificationIssue]]:
    """``(retracted, issues)`` of a retraction check (plan §5.11). ``status`` is ``None`` when the work
    has nothing to check (no DOI, an arXiv DOI); ``retracted`` is what was known before. Any service
    saying "retracted" wins. A status nobody could determine gets ``retraction_unchecked``: blocking when
    a service failed (``reason=error``) or both are disabled (``no_source``), a warning when both
    answered and neither knows the DOI (``unknown``: no Retraction Watch data exists for it)."""
    issues: list[VerificationIssue] = []
    if status is not None:
        if status.retracted is True:
            retracted = True
        elif status.retracted is False and retracted is None:
            retracted = False
        elif status.retracted is None and retracted is not True:
            if status.error:  # a service failed (or offline): check again later
                issues.append(_issue(IssueCode.RETRACTION_UNCHECKED, reason="error", code=status.error))
            elif not can_check:  # configuration: both services disabled
                issues.append(_issue(IssueCode.RETRACTION_UNCHECKED, reason="no_source", code=""))
            else:  # both answered and neither knows the DOI (not a Crossref DOI: no Retraction Watch data)
                issues.append(_issue(IssueCode.RETRACTION_UNCHECKED, blocking=False, reason="unknown", code=""))
    if retracted is True:
        notice = status.notices[0].notice_doi if status and status.notices else None
        issues.append(_issue(IssueCode.RETRACTED, notice=notice or ""))
    if status is not None:
        for concern in status.concerns:
            issues.append(_issue(IssueCode.EXPRESSION_OF_CONCERN, blocking=False, notice=concern.notice_doi or ""))
    return retracted, issues


def _has_registry_id(work: Work) -> bool:
    """The work has an identifier of a registry that dates publications (a DOI other than arXiv's, a
    dblp key)."""
    return bool((work.ids.doi and not is_arxiv_doi(work.ids.doi)) or work.ids.dblp)


# ============================================================================================
# service
# ============================================================================================


class LiteratureService:
    """Facade over the connectors. Construct with :meth:`create` (wires cache, mailto, API key) or
    directly with a :class:`LiteratureHttp` and the project's ``[literature]`` section."""

    def __init__(
        self,
        http: LiteratureHttp,
        config: LiteratureSection | LiteratureSettings | None = None,
        secrets: SecretStore | None = None,
        *,
        app_config: AppConfig | None = None,
        sources: Mapping[str, LiteratureSource] | None = None,
    ) -> None:
        self.http = http
        self.settings = (
            config
            if isinstance(config, LiteratureSettings)
            else LiteratureSettings.resolve(config, app_config)
        )
        if http.mailto is None and self.settings.mailto:
            http.mailto = self.settings.mailto
        api_key = None
        if secrets is not None and self.settings.openalex_key_ref:
            try:
                api_key = secrets.get(self.settings.openalex_key_ref)
            except OrangeError as exc:  # keyring locked / unavailable, invalid key id
                log.warning(
                    "OpenAlex key %r is not readable (%s); using the keyless budget",
                    self.settings.openalex_key_ref,
                    exc.code,
                )
        if sources is None:
            sources = {
                "openalex": OpenAlexSource(http, api_key=api_key),
                "crossref": CrossrefSource(http),
                "arxiv": ArxivSource(http),
                "dblp": DblpSource(http),
            }
        self._sources: dict[str, LiteratureSource] = dict(sources)

    @classmethod
    def create(
        cls,
        *,
        workspace: Workspace | None = None,
        config: LiteratureSection | None = None,
        app_config: AppConfig | None = None,
        secrets: SecretStore | None = None,
        client: httpx.AsyncClient | None = None,
        offline: bool = False,
        limiters: RateLimiterRegistry | None = None,
        sleep: Sleep | None = None,
    ) -> LiteratureService:
        """Service for a workspace (cache in ``<ws>/.orange-cache/http``) or for no workspace
        (``~/.orange/cache/http``). ``app_config`` defaults to ``~/.orange/config.toml``."""
        section = config or (workspace.config.literature if workspace is not None else None)
        app = app_config if app_config is not None else load_app_config()
        settings = LiteratureSettings.resolve(section, app)
        http = LiteratureHttp(
            client=client,
            mailto=settings.mailto,
            cache_dir=workspace.paths.http_cache if workspace is not None else None,
            offline=offline,
            limiters=limiters,
            sleep=sleep,
        )
        return cls(http, settings, secrets)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __aenter__(self) -> LiteratureService:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- configuration ------------------------------------------------------------------------
    @property
    def enabled_sources(self) -> list[str]:
        """Enabled connectors in preference order."""
        return [s for s in self.settings.sources if s in self._sources]

    @property
    def keyword_sources(self) -> list[str]:
        """Sources a keyword :meth:`search` uses when the caller names none: the enabled sources, minus
        dblp unless :attr:`LiteratureSettings.dblp_keyword_search` is on."""
        return [s for s in self.enabled_sources if s != "dblp" or self.settings.dblp_keyword_search]

    def source(self, name: str) -> LiteratureSource | None:
        return self._sources.get(name) if name in self.enabled_sources else None

    async def venue_source(self, query: str) -> tuple[dict[str, Any] | None, datetime | None]:
        """OpenAlex source record of a venue (by ISSN or name; see
        :meth:`~orange_core.literature.sources.openalex.OpenAlexSource.venue_source`) and when it was
        fetched. Only the venue name / ISSN leaves the machine; with ``external_search = "off"`` only the
        cache is read (a miss raises :class:`OfflineCacheMiss`). ``(None, None)`` when OpenAlex is not
        enabled."""
        openalex = self.source("openalex")
        if openalex is None or not hasattr(openalex, "venue_source"):
            return None, None
        with self._scope():
            data, resp = await openalex.venue_source(query)
        return data, (resp.fetched_at if resp is not None else None)

    def _scope(self) -> AbstractContextManager[None]:
        return offline_scope(True) if self.settings.external_search == "off" else nullcontext()

    def outgoing_query(self, text: str, *, semantic: bool = False) -> str:
        """The text that :meth:`search` would send for ``text`` under the current privacy mode."""
        if self.settings.external_search == "full":
            return normalize_query(text, max_chars=2000 if semantic else 500)
        return keywords_only(text)

    # --- search -------------------------------------------------------------------------------
    async def search(
        self,
        query: str,
        *,
        limit: int = 20,
        sources: Sequence[str] | None = None,
        year_from: int | None = None,
        semantic: bool = False,
        per_source_limit: int | Mapping[str, int] | None = None,
        match: Literal["all", "any"] = "all",
    ) -> SearchResults:
        """Search the :attr:`keyword_sources` (or the named ``sources``) concurrently and merge
        duplicates (DOI, arXiv id, then normalised title + year).

        ``match="any"``: works containing any of the (privacy-reduced) keywords, by each service's
        relevance order — sent only to the connectors that offer ``search_any`` (OpenAlex, arXiv,
        Crossref; not dblp). The same keywords leave the machine as for ``match="all"``.

        A failing source is recorded in ``requests[].error``; if every source fails (other than
        offline cache misses) :class:`SourceUnavailable` is raised. ``semantic=True`` uses OpenAlex
        semantic search and requires ``external_search = "full"``. Each source is asked for
        ``per_source_limit`` works (a number, or per source name; default ``limit``); the merged list
        keeps at most ``limit``.
        """
        if not query or not query.strip():
            raise InvalidQuery("empty literature query")
        mode = self.settings.external_search
        if semantic and mode != "full":
            raise PrivacyRestricted(
                "semantic search sends abstract-level text; it needs literature.external_search = 'full'",
                details={"external_search": mode},
            )
        outgoing = self.outgoing_query(query, semantic=semantic)
        if not outgoing:
            raise InvalidQuery(
                "no searchable keywords left after privacy reduction", details={"external_search": mode}
            )
        wanted = list(sources) if sources is not None else self.keyword_sources
        names = [n for n in dict.fromkeys(wanted) if n in self.enabled_sources]
        if semantic:
            names = [n for n in names if n == "openalex"]
        elif match == "any":
            names = [n for n in names if callable(getattr(self._sources[n], "search_any", None))]
        if not names:
            raise InvalidQuery("no enabled literature source for this search", details={"sources": wanted})

        with self._scope():
            outcomes = await asyncio.gather(
                *(
                    self._search_one(
                        n,
                        outgoing,
                        limit=_source_limit(per_source_limit, n, limit),
                        year_from=year_from,
                        semantic=semantic,
                        match=match,
                    )
                    for n in names
                ),
                return_exceptions=True,
            )
        requests: list[SourceQuery] = []
        results: list[SourceSearch] = []
        hard_errors: list[LiteratureError] = []
        for name, outcome in zip(names, outcomes, strict=True):
            if isinstance(outcome, LiteratureError):
                log.warning("literature search on %s failed: %s", name, outcome.code)
                # the (privacy-reduced) text handed to the connector — it may have left the machine
                requests.append(SourceQuery(source=name, query=outgoing, error=outcome.code))
                if not isinstance(outcome, OfflineCacheMiss):
                    hard_errors.append(outcome)
            elif isinstance(outcome, BaseException):
                raise outcome
            else:
                results.append(outcome)
                requests.append(
                    SourceQuery(
                        source=name,
                        query=outcome.query,
                        count=len(outcome.works),
                        from_cache=outcome.from_cache,
                    )
                )
        if not results and hard_errors and len(hard_errors) == len(names):
            raise SourceUnavailable(
                "every literature source failed",
                details={
                    "errors": {r.source: r.error for r in requests if r.error},
                    "outgoing_query": outgoing,
                },
            )
        works, ranks = self._merge_ranked(results)
        if year_from is not None:
            works = [w for w in works if w.year is None or w.year >= year_from]
        works = works[: max(0, limit)]
        return SearchResults(
            query=query,
            outgoing_query=outgoing,
            privacy_mode=mode,
            semantic=semantic,
            match="all" if semantic else match,
            works=works,
            requests=requests,
            ranks={w.key: ranks[w.key] for w in works if w.key in ranks},
        )

    async def _search_one(
        self,
        name: str,
        text: str,
        *,
        limit: int,
        year_from: int | None,
        semantic: bool,
        match: Literal["all", "any"] = "all",
    ) -> SourceSearch:
        src = self._sources[name]
        if semantic:
            semantic_search = getattr(src, "semantic_search", None)
            if not callable(semantic_search):  # only OpenAlex (and the test corpus) has one
                raise InvalidQuery("no semantic search on this source", details={"source": name})
            found: SourceSearch = await semantic_search(text, limit=limit, year_from=year_from)
            return found
        if match == "any":
            result: SourceSearch = await src.search_any(text.split(), limit=limit, year_from=year_from)  # type: ignore[attr-defined]
            return result
        return await src.search(text, limit=limit, year_from=year_from)

    @staticmethod
    def _merge_ranked(results: Sequence[SourceSearch]) -> tuple[list[Work], dict[str, dict[str, int]]]:
        """Merged works (best relative rank first, then found by more sources) and, per merged work
        key, each source's 0-based rank."""
        works: list[Work] = []
        ranks: list[float] = []
        origin: list[tuple[str, int]] = []
        for res in results:
            n = max(len(res.works), 1)
            for i, w in enumerate(res.works):
                works.append(w)
                ranks.append(i / n)
                origin.append((res.source, i))
        merged: list[tuple[float, int, int, Work, dict[str, int]]] = []
        for order, group in enumerate(group_duplicates(works)):
            work = merge_works([works[i] for i in group])
            per_source: dict[str, int] = {}
            for i in group:
                source, rank = origin[i]
                per_source[source] = min(rank, per_source.get(source, rank))
            merged.append((min(ranks[i] for i in group), -len(work.sources_seen), order, work, per_source))
        merged.sort(key=lambda x: (x[0], x[1], x[2]))
        return [m[3] for m in merged], {m[3].key: m[4] for m in merged}

    # --- citation graph ---------------------------------------------------------------------
    async def citation_neighbours(
        self,
        seeds: Sequence[Work],
        *,
        max_seeds: int = 5,
        min_shared: int = 2,
        max_referenced: int = 50,
        co_citing_pairs: int = 2,
        per_list: int = 25,
    ) -> CitationNeighbours:
        """Works next to ``seeds`` in OpenAlex's citation graph — only public identifiers are sent.

        * the references of the first ``max_seeds`` seeds (free singleton lookups by ``W`` id, DOI or
          arXiv id), and the records of the works at least ``min_shared`` of them cite (one list call,
          1 credit; at most ``max_referenced``, most shared first): earlier work the seeds build on;
        * for the first ``co_citing_pairs`` pairs of the first three seeds, the works that cite both
          (``cites:A,cites:B``, one list call each, most cited first): later work on the same topic.

        Nothing is sent when OpenAlex is not enabled; in ``external_search = "off"`` mode only the
        cache answers. A failing lookup is recorded in ``requests`` and skipped (a credit shortage stops
        the list calls)."""
        out = CitationNeighbours()
        src = self.source("openalex")
        if not isinstance(src, OpenAlexSource) or not seeds:
            return out
        with self._scope():
            resolved: list[tuple[Work, str, list[str]]] = []
            for work in list(seeds)[: max(0, max_seeds)]:
                lookup = _graph_id(work)
                if lookup is None:
                    continue
                scheme, value = lookup
                sent = f"references:{scheme.value}:{value}"
                try:
                    own, refs = await src.references(scheme, value)
                except LiteratureError as exc:
                    _trace(out.requests, "openalex", sent, error=exc.code)
                    continue
                _trace(out.requests, "openalex", sent, count=len(refs))
                if own:
                    resolved.append((work, own, refs))
            seed_ids = {own for _, own, _ in resolved}
            shared: Counter[str] = Counter()
            for _, _, refs in resolved:
                # in reference order, never a set's: ties keep their first appearance, so the list call
                # is the same request in every process (cacheable, replayable)
                shared.update(r for r in dict.fromkeys(refs) if r not in seed_ids)
            common = [w for w, n in shared.most_common() if n >= max(1, min_shared)][: max(0, max_referenced)]
            exhausted = False
            if common:
                listed = await self._neighbour_list(
                    out, "co_referenced", [w.key for w, _, _ in resolved], src.works_by_ids(common)
                )
                exhausted = listed is False
            firsts = resolved[:3]
            pairs = [(a, b) for i, a in enumerate(firsts) for b in firsts[i + 1 :]][: max(0, co_citing_pairs)]
            for a, b in pairs:
                if exhausted:
                    break
                listed = await self._neighbour_list(
                    out, "co_citing", [a[0].key, b[0].key], src.citing_all([a[1], b[1]], limit=per_list)
                )
                exhausted = listed is False
        return out

    @staticmethod
    async def _neighbour_list(out: CitationNeighbours, kind: str, seeds: list[str], request: Any) -> bool | None:
        """Await one list request into ``out``; ``False`` when OpenAlex credits ran out (stop)."""
        try:
            res: SourceSearch = await request
        except CreditsExhausted as exc:
            _trace(out.requests, "openalex", kind, error=exc.code)
            return False
        except LiteratureError as exc:
            _trace(out.requests, "openalex", kind, error=exc.code)
            return None
        _trace(out.requests, "openalex", res.query, count=len(res.works))
        out.lists.append(NeighbourList(kind=kind, seeds=seeds, works=res.works))  # type: ignore[arg-type]
        return True

    # --- lookups ------------------------------------------------------------------------------
    async def get(self, key: str, *, enrich: bool = False) -> Work | None:
        """Look a work up by key (``doi:``/``arxiv:``/``openalex:``/``dblp:``) or a bare identifier/URL.

        Raises :class:`InvalidIdentifier` for malformed input; returns ``None`` when the registry of
        that identifier does not know it. ``enrich=True`` merges in the other services' records.
        """
        parsed = parse_identifier(key)
        if parsed is None:
            raise InvalidIdentifier(f"not a recognised work identifier: {key!r}", details={"key": key})
        scheme, value = parsed
        with self._scope():
            work = await self._resolve(scheme, value)
            if work is not None and enrich:
                work = await self._enrich(work)
        return work

    async def _resolve(
        self, scheme: KeyScheme, value: str, trace: list[SourceQuery] | None = None
    ) -> Work | None:
        last_error: LiteratureError | None = None
        for name in _RESOLVERS[scheme]:
            src = self.source(name)
            if src is None or scheme not in src.schemes:
                continue
            sent = f"{scheme.value}:{value}"
            try:
                work = await src.get(scheme, value)
            except InvalidIdentifier as exc:
                _trace(trace, name, sent, error=exc.code)
                raise
            except LiteratureError as exc:
                log.info("lookup of %s:%s on %s failed: %s", scheme.value, value, name, exc.code)
                _trace(trace, name, sent, error=exc.code)
                last_error = exc
                continue
            _trace(trace, name, sent, count=0 if work is None else 1)
            if work is not None:
                return work
            if _AUTHORITATIVE[scheme] == name:
                if last_error is not None:
                    # e.g. a DataCite DOI (Zenodo): Crossref does not hold it and OpenAlex, which
                    # might, failed — "unknown", not "does not exist"
                    raise last_error
                return None
        if last_error is not None:
            raise last_error
        return None

    async def _registration_agency(self, doi: str, trace: list[SourceQuery] | None = None) -> str | None:
        """The registration agency holding ``doi`` when it is **not** Crossref (``https://doi.org/ra/``;
        sent only for a DOI that neither Crossref nor OpenAlex knows, with a generic user agent). ``None``
        when the DOI does not exist, Crossref holds it, or the lookup failed."""
        sent = f"ra:{doi}"
        try:
            resp = await self.http.request(
                "doi", f"{DOI_RA_URL}/{quote(doi, safe='/')}", headers={"User-Agent": user_agent()}
            )
        except LiteratureError as exc:
            _trace(trace, "doi", sent, error=exc.code)
            return None
        data = resp.json_or_none() if resp.ok else None
        entry = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
        agency = entry.get("RA") if isinstance(entry.get("RA"), str) else None
        _trace(trace, "doi", sent, count=1 if agency else 0)
        if not agency or agency.strip().lower() == "crossref":
            return None
        return agency.strip()

    async def _enrich(
        self, work: Work, trace: list[SourceQuery] | None = None, *, registries_only: bool = False
    ) -> Work:
        """``work`` merged with the other services' records of its identifiers. ``registries_only``: only
        the services that date a published version (Crossref for a DOI, dblp for a dblp key)."""
        records = [work]
        lookups: list[tuple[str, KeyScheme, str]] = []
        if work.ids.doi and not is_arxiv_doi(work.ids.doi):
            if not registries_only:
                lookups.append(("openalex", KeyScheme.DOI, work.ids.doi))
            lookups.append(("crossref", KeyScheme.DOI, work.ids.doi))
        if work.ids.arxiv and not registries_only:
            lookups += [
                ("arxiv", KeyScheme.ARXIV, work.ids.arxiv),
                ("openalex", KeyScheme.ARXIV, work.ids.arxiv),
            ]
        if work.ids.dblp:
            lookups.append(("dblp", KeyScheme.DBLP, work.ids.dblp))
        done: set[str] = set(work.sources_seen)
        for name, scheme, value in lookups:
            src = self.source(name)
            if src is None or name in done:
                continue
            sent = f"{scheme.value}:{value}"
            try:
                other = await src.get(scheme, value)
            except LiteratureError as exc:
                _trace(trace, name, sent, error=exc.code)
                continue
            _trace(trace, name, sent, count=0 if other is None else 1)
            if other is not None and same_work(work, other):
                records.append(other)
                done.add(name)
        return merge_works(records)

    # --- retractions --------------------------------------------------------------------------
    async def retraction_status(self, doi: str) -> RetractionStatus:
        """Retraction status of ``doi``: Crossref (Retraction Watch data, records ≤ 1 day old), then
        OpenAlex ``is_retracted``. ``retracted=None`` when no service could tell (``error`` says why)."""
        norm = normalize_doi(doi)
        if norm is None:
            raise InvalidIdentifier(f"not a DOI: {doi!r}", details={"value": doi})
        with self._scope():
            return await self._retraction_status(norm)

    def can_check_retractions(self) -> bool:
        """Crossref or OpenAlex is enabled (the services that know retractions)."""
        return self.source("crossref") is not None or self.source("openalex") is not None

    async def _retraction_status(
        self, norm: str, trace: list[SourceQuery] | None = None, *, max_age: timedelta | None = None
    ) -> RetractionStatus:
        """Crossref (Retraction Watch data), then OpenAlex ``is_retracted`` / ``is_pulled``. Any service
        saying "retracted" wins, so a Crossref "not retracted" is cross-checked with OpenAlex (a free
        singleton, usually cached). ``max_age``: cached answers older than this are not used (Crossref
        defaults to a day, OpenAlex to its cache lifetime; ``timedelta(0)`` asks both again — offline,
        the cache still answers). ``fetched_at`` of the result is the time of the oldest answer used."""
        error: str | None = None
        sent = f"doi:{norm}"
        crossref_status: RetractionStatus | None = None
        crossref = self.source("crossref")
        if isinstance(crossref, CrossrefSource) and not is_arxiv_doi(norm):
            try:
                status = await crossref.retraction_status(norm, max_age=max_age)
            except LiteratureError as exc:
                error = exc.code
                _trace(trace, "crossref", sent, error=exc.code)
            else:
                _trace(trace, "crossref", sent, count=0 if status is None else 1)
                if status is not None and status.retracted is not False:
                    return status
                crossref_status = status
        openalex = self.source("openalex")
        if openalex is not None:
            try:
                if isinstance(openalex, OpenAlexSource):
                    work = await openalex.get(KeyScheme.DOI, norm, max_age=max_age)
                else:
                    work = await openalex.get(KeyScheme.DOI, norm)
            except LiteratureError as exc:
                _trace(trace, "openalex", sent, error=exc.code)
                if crossref_status is not None:
                    return crossref_status
                error = exc.code
            else:
                _trace(trace, "openalex", sent, count=0 if work is None else 1)
                seen = _oldest(
                    crossref_status.fetched_at if crossref_status else None,
                    work.retrieved_at if work is not None else None,
                )
                if work is not None and work.retracted is True:
                    notices = [
                        *(crossref_status.notices if crossref_status else []),
                        RetractionNotice(type="retraction", source="openalex"),
                    ]
                    return RetractionStatus(
                        doi=norm,
                        retracted=True,
                        notices=notices,
                        concerns=list(crossref_status.concerns) if crossref_status else [],
                        checked_via="openalex",
                        fetched_at=seen,
                    )
                if crossref_status is not None:
                    return crossref_status.model_copy(update={"fetched_at": seen})
                if work is not None and work.retracted is False:
                    return RetractionStatus(
                        doi=norm, retracted=False, checked_via="openalex", fetched_at=seen
                    )
        if crossref_status is not None:
            return crossref_status
        return RetractionStatus(doi=norm, retracted=None, error=error)

    async def check_retraction(self, doi: str) -> bool | None:
        """``True`` retracted/withdrawn, ``False`` not retracted, ``None`` unknown."""
        return (await self.retraction_status(doi)).retracted

    async def recheck_retraction(
        self, doi: str, trace: list[SourceQuery] | None = None, *, max_age: timedelta | None = None
    ) -> tuple[RetractionStatus, list[VerificationIssue]]:
        """A fresh retraction check of a stored reference's DOI (``orange ref check-retractions``, the
        citation gate before submission): the status and the issues :meth:`verify_reference` would
        record for it — ``retracted`` (blocking), ``retraction_unchecked`` (blocking when a service
        failed or both are disabled, a warning when neither knows the DOI), ``expression_of_concern``.
        Only the DOI is sent; with ``external_search = "off"`` only the cache answers. An arXiv DOI has
        nothing to check (``retracted=None``, no issues). ``max_age``: the oldest cached answer to use
        (``timedelta(0)``: ask the services again; offline the cache still answers); the status's
        ``fetched_at`` says when the answer was given."""
        norm = normalize_doi(doi)
        if norm is None:
            raise InvalidIdentifier(f"not a DOI: {doi!r}", details={"value": doi})
        if is_arxiv_doi(norm):
            return RetractionStatus(doi=norm, retracted=None), []
        with self._scope():
            if self.can_check_retractions():
                status = await self._retraction_status(norm, trace, max_age=max_age)
            else:
                status = RetractionStatus(doi=norm, retracted=None)
        _, issues = _retraction_findings(status, None, can_check=self.can_check_retractions())
        return status, issues

    # --- verification -------------------------------------------------------------------------
    async def verify_reference(
        self,
        title: str | None = None,
        doi: str | None = None,
        arxiv: str | None = None,
        authors: Sequence[str | Author] | None = None,
        year: int | None = None,
        *,
        dblp: str | None = None,
        check_retraction: bool = True,
    ) -> VerificationResult:
        """Check that a claimed reference exists and matches (citation gate, plan §5.11).

        Rules (:func:`~orange_core.literature.matching.check_candidate`): the DOI / arXiv id / dblp key
        must resolve; a claimed title must reach the length-dependent similarity threshold **and** have
        the same content words; claimed author surnames must overlap ≥ 50 %; a claimed year must be
        within ±1 of a publication year of the work. Without a resolvable identifier the title is
        looked up (dblp → Crossref strict match → OpenAlex → arXiv). Retracted works fail (blocking
        issue ``retracted``).

        Years: when the claimed year does not match the record found first, the other services'
        records of the same work are consulted (best available year); a claimed year that matches one
        of them passes with a ``year_discrepancy`` warning. Titles: a resolved identifier whose record's
        title differs by one content word is accepted only when authors and year were claimed and both
        match — and even then with a non-blocking ``title_mismatch`` (``accepted_on``) — never on a
        title lookup.
        """
        reference = {
            k: v
            for k, v in {
                "title": title,
                "doi": doi,
                "arxiv": arxiv,
                "dblp": dblp,
                "authors": [a if isinstance(a, str) else a.display_name for a in authors or []] or None,
                "year": year,
            }.items()
            if v is not None
        }
        issues: list[VerificationIssue] = []
        lookups: list[SourceQuery] = []
        resolved: list[tuple[VerificationMethod, Work]] = []
        work: Work | None = None
        method = VerificationMethod.NONE
        score: float | None = None
        candidates: list[Work] = []
        with self._scope():
            for raw, scheme, how in (
                (doi, KeyScheme.DOI, VerificationMethod.DOI),
                (arxiv, KeyScheme.ARXIV, VerificationMethod.ARXIV),
                (dblp, KeyScheme.DBLP, VerificationMethod.DBLP),
            ):
                if not raw:
                    continue
                norm = {
                    KeyScheme.DOI: normalize_doi,
                    KeyScheme.ARXIV: normalize_arxiv_id,
                    KeyScheme.DBLP: normalize_dblp_key,
                }[scheme](raw)
                if norm is None:
                    issues.append(_issue(IssueCode.INVALID_IDENTIFIER, identifier=raw))
                    continue
                key = make_key(scheme, norm)
                try:
                    found = await self._resolve(*_split(key), lookups)
                except InvalidIdentifier:
                    issues.append(_issue(IssueCode.INVALID_IDENTIFIER, identifier=raw))
                    continue
                except LiteratureError as exc:
                    issues.append(_error_issue(exc))
                    continue
                if found is None:
                    agency = (
                        await self._registration_agency(norm, lookups) if scheme is KeyScheme.DOI else None
                    )
                    if agency is not None:
                        # a real DOI of another registration agency (CNKI, JaLC, mEDRA …): not a
                        # fabrication, but nothing Orange can check it against
                        issues.append(_issue(IssueCode.UNVERIFIABLE_REGISTRY, identifier=key, agency=agency))
                    else:
                        issues.append(_issue(IssueCode.NOT_FOUND, identifier=key))
                    continue
                resolved.append((how, found))

            if resolved:
                method, work = resolved[0]
                others = [w for _, w in resolved[1:]]
                if any(not same_work(work, o, title_threshold=0.9) for o in others):
                    issues.append(
                        _issue(IssueCode.IDENTIFIER_CONFLICT, keys=", ".join(w.key for _, w in resolved))
                    )
                else:
                    work = merge_works([work, *others])
                check = check_candidate(work, title=title, authors=authors, year=year)
                if _year_needs_sources(check, work, year):
                    # best available year: the other services' records of the same identifier (only
                    # the dating registries when the year passed on an undated record)
                    work = await self._enrich(work, lookups, registries_only=check.passed)
                    check = check_candidate(work, title=title, authors=authors, year=year)
                score = check.title_score
                issues.extend(
                    _check_issues(
                        check,
                        work,
                        year=year,
                        title_accepted=_identifier_vouches_for_title(check, authors=authors, year=year),
                    )
                )
            elif title:
                found_by_title, how, check, near, lookup_issues = await self._find_by_title(
                    title, authors, year, lookups
                )
                if found_by_title is not None:
                    work, method, score = found_by_title, how, check.title_score if check else None
                    issues.extend(_check_issues(check, work, year=year) if check else [])
                else:
                    candidates = near
                    issues.extend(lookup_issues)
                    if not any(i.code is IssueCode.UNVERIFIABLE_REGISTRY for i in issues):
                        # (a work whose DOI another agency holds is rarely indexed by the title
                        # services either: unverifiable, not missing)
                        issues.append(_issue(IssueCode.NOT_FOUND, identifier=title))
            elif not (doi or arxiv or dblp):
                issues.append(_issue(IssueCode.INSUFFICIENT_INPUT))

            if work is not None and check_retraction:
                work, retraction_issues = await self._retraction_issues(work, lookups)
                issues.extend(retraction_issues)

        exists = work is not None
        verified = exists and not any(i.blocking for i in issues)
        return VerificationResult(
            exists=exists,
            verified=verified,
            work=work,
            method=method,
            score=score,
            issues=issues,
            candidates=candidates,
            reference=reference,
            lookups=lookups,
        )

    async def _find_by_title(
        self,
        title: str,
        authors: Sequence[str | Author] | None,
        year: int | None,
        trace: list[SourceQuery] | None = None,
    ) -> tuple[Work | None, VerificationMethod, CandidateCheck | None, list[Work], list[VerificationIssue]]:
        """Look a claimed title up (dblp → Crossref → OpenAlex → arXiv) and return the first candidate
        passing every rule. Outside ``full`` mode only the title's keywords are sent (module
        docstring). A candidate whose service lists no authors is not accepted when authors were
        claimed: a title lookup alone is weak evidence, so the author check must be possible."""
        near: list[Work] = []
        errors: list[VerificationIssue] = []
        terms = extract_keywords(title) if self.settings.external_search != "full" else None
        query_title = " ".join(terms) if terms is not None else title
        for name in _TITLE_LOOKUP_ORDER:
            src = self.source(name)
            if src is None:
                continue
            sent: str | None = None
            try:
                if isinstance(src, CrossrefSource):
                    if not query_title.strip():
                        continue
                    sent = "query.bibliographic=" + src.bibliographic_text(
                        query_title, authors=authors, year=year
                    )
                    match = await src.match(
                        title,
                        authors=authors,
                        year=year,
                        query_title=query_title if terms is not None else None,
                    )
                    _trace(trace, name, match.query, count=len(match.accepted) + len(match.rejected))
                    if match.best is not None:
                        return match.best, VerificationMethod.CROSSREF, match.checks[0], [], []
                    dated_elsewhere = [r.work for r in match.rejected if r.reasons == ["year"]]
                    if dated_elsewhere:
                        enriched = await self._enrich(dated_elsewhere[0], trace)
                        check = check_candidate(enriched, title=title, authors=authors, year=year)
                        if check.passed and "authors" not in check.unchecked:
                            return enriched, VerificationMethod.CROSSREF, check, [], []
                    near.extend(r.work for r in match.rejected[:3])
                    continue
                if isinstance(src, DblpSource):
                    needles = title_terms(terms) if terms is not None else [title_needle(title)]
                    if not any(needles):
                        continue
                    sent = f"title contains: {', '.join(needles)}" + (
                        f"; year {year - 1}-{year + 1}" if year is not None else ""
                    )
                    works = await src.lookup_title(
                        title, year=year, limit=10 if terms is None else 50, terms=terms
                    )
                    how = VerificationMethod.DBLP
                elif isinstance(src, OpenAlexSource):
                    if not query_title.strip():
                        continue
                    sent = f"search.title={query_title}"
                    found = await src.search(query_title, limit=5, field="title")
                    sent, works, how = found.query, found.works, VerificationMethod.OPENALEX
                elif isinstance(src, ArxivSource):
                    query = title_terms_query(terms) if terms is not None else title_search_query(title)
                    if not query:
                        continue
                    sent = f"search_query={query}"
                    works = await src.search_title(title, limit=5, terms=terms)
                    how = VerificationMethod.ARXIV_TITLE
                else:
                    continue
            except InvalidQuery as exc:
                if sent is not None:
                    _trace(trace, name, sent, error=exc.code)
                continue
            except LiteratureError as exc:
                _trace(trace, name, sent, error=exc.code)
                errors.append(_error_issue(exc, name))
                continue
            _trace(trace, name, sent, count=len(works))
            best: tuple[Work, CandidateCheck] | None = None
            year_only: list[Work] = []
            for w in works:
                check = check_candidate(w, title=title, authors=authors, year=year)
                if check.failures == ["year"]:
                    year_only.append(w)
                if not check.passed:
                    continue
                if "authors" in check.unchecked:
                    near.append(w)  # right title, but the claimed authors cannot be checked
                    continue
                if best is None or (check.title_score or 0) > (best[1].title_score or 0):
                    best = (w, check)
            if best is None and year_only:
                # title and authors match; the year may be another service's (the best candidate only)
                enriched = await self._enrich(year_only[0], trace)
                check = check_candidate(enriched, title=title, authors=authors, year=year)
                if check.passed and "authors" not in check.unchecked:
                    best = (enriched, check)
            elif best is not None and _year_needs_sources(best[1], best[0], year):
                # the year passed on a record no registry dated: ask the registries before accepting
                enriched = await self._enrich(best[0], trace, registries_only=True)
                check = check_candidate(enriched, title=title, authors=authors, year=year)
                best = (enriched, check) if check.passed else None
                if best is None:
                    near.append(enriched)
                    continue
            if best is not None:
                return best[0], how, best[1], [], []
            near.extend(works[:3])
        unique: dict[str, Work] = {}
        for w in near:
            unique.setdefault(w.key, w)
        return None, VerificationMethod.NONE, None, list(unique.values())[:5], errors

    async def _retraction_issues(
        self, work: Work, trace: list[SourceQuery] | None = None
    ) -> tuple[Work, list[VerificationIssue]]:
        """Retraction check of a found work (plan §5.11). A work with a real DOI whose status could not
        be checked — a service failed, or Crossref and OpenAlex are both disabled — gets a blocking
        ``retraction_unchecked`` issue: it must not become citable unchecked. When both services
        answered but neither knows the DOI (no Retraction Watch data exists for it) the issue is a
        warning. Works without a DOI (preprints, dblp-only records) have nothing to check."""
        doi = work.ids.doi
        status: RetractionStatus | None = None
        if doi and not is_arxiv_doi(doi):
            if self.can_check_retractions():
                status = await self._retraction_status(doi, trace)
            else:
                status = RetractionStatus(doi=doi, retracted=None)
        retracted, issues = _retraction_findings(status, work.retracted, can_check=self.can_check_retractions())
        if retracted is not work.retracted:
            work = work.model_copy(update={"retracted": retracted})
        return work, issues


class NeighbourList(BaseModel):
    """Works next to some retrieved works in the citation graph (OpenAlex)."""

    kind: Literal["co_referenced", "co_citing"]
    """``co_referenced``: cited by several of the seeds (most shared first); ``co_citing``: citing
    every seed of the list (most cited first)."""
    seeds: list[str] = Field(default_factory=list)
    """Keys of the seed works."""
    works: list[Work] = Field(default_factory=list)


class CitationNeighbours(BaseModel):
    """Result of :meth:`LiteratureService.citation_neighbours`."""

    lists: list[NeighbourList] = Field(default_factory=list)
    requests: list[SourceQuery] = Field(default_factory=list)
    """Every lookup, as sent (identifiers only)."""


def _trace(
    trace: list[SourceQuery] | None,
    source: str,
    query: str | None,
    *,
    count: int = 0,
    error: str | None = None,
) -> None:
    if trace is not None:
        trace.append(SourceQuery(source=source, query=query, count=count, error=error))


def _oldest(*times: datetime | None) -> datetime | None:
    known = [t for t in times if t is not None]
    return min(known) if known else None


def _graph_id(work: Work) -> tuple[KeyScheme, str] | None:
    """The identifier a citation lookup of ``work`` sends: its OpenAlex id, else its DOI, else its arXiv
    id."""
    ids = work.ids
    if ids.openalex:
        return KeyScheme.OPENALEX, ids.openalex
    if ids.doi:
        return KeyScheme.DOI, ids.doi
    if ids.arxiv:
        return KeyScheme.ARXIV, ids.arxiv
    return None


def _source_limit(per_source: int | Mapping[str, int] | None, name: str, default: int) -> int:
    if isinstance(per_source, Mapping):
        return int(per_source.get(name, default))
    return int(per_source or default)


def _split(key: str) -> tuple[KeyScheme, str]:
    scheme, _, value = key.partition(":")
    return KeyScheme(scheme), value
