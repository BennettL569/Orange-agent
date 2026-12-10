"""Test helpers for code that uses the literature package (no network).

HTTP-level tests (connectors, the real service) pair :func:`make_test_http` with ``respx``::

    timer = FakeTimer()
    http = make_test_http(tmp_path, timer=timer)          # isolated limiters, instant sleeps
    with respx.mock:
        respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, json=...))
        service = LiteratureService(http, LiteratureSection(external_search="full"))

Domain tests of other modules (explore, points, writing) can use :class:`FakeLiteratureService`: the
real :class:`~orange_core.literature.service.LiteratureService` rules (privacy reduction, merging,
citation-gate issues) over an in-memory corpus of :class:`~orange_core.literature.model.Work`::

    svc = FakeLiteratureService([work_a, work_b])
    res = await svc.search("retrieval augmented generation")          # res.outgoing_query is reduced
    check = await svc.verify_reference(title="...", authors=["Lewis"], year=2020)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path

from orange_core.config import LiteratureSection
from orange_core.literature.errors import LiteratureError
from orange_core.literature.http import (
    CORE_SOURCES,
    LiteratureHttp,
    OpenAlexUsageStore,
    RateLimiterRegistry,
    record_literature_call,
)
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.matching import CandidateCheck, check_candidate, title_similarity
from orange_core.literature.model import Author, RetractionNotice, RetractionStatus, Work
from orange_core.literature.service import (
    DoiConfirmation,
    DoiRegistration,
    LiteratureService,
    LiteratureSettings,
    SourceQuery,
    VerificationIssue,
    VerificationMethod,
)
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.usage import LiteratureUsageStore

__all__ = ["CorpusSource", "FakeLiteratureService", "FakeTimer", "make_test_http"]


class FakeTimer:
    """A monotonic clock plus an async ``sleep`` that advances it instantly; records every sleep."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_test_http(
    tmp_path: Path,
    *,
    timer: FakeTimer | None = None,
    mailto: str | None = None,
    offline: bool = False,
    use_cache: bool = True,
    max_retries: int = 3,
    max_retry_after: float = 60.0,
) -> LiteratureHttp:
    """A :class:`LiteratureHttp` with its own limiter registry (driven by ``timer``), instant sleeps,
    a cache under ``tmp_path / "http"`` and usage files (OpenAlex credits, per-service usage) under
    ``tmp_path``."""
    timer = timer or FakeTimer()
    return LiteratureHttp(
        mailto=mailto,
        cache_dir=tmp_path / "http",
        use_cache=use_cache,
        offline=offline,
        limiters=RateLimiterRegistry(clock=timer),
        sleep=timer.sleep,
        max_retries=max_retries,
        max_retry_after=max_retry_after,
        usage_store=OpenAlexUsageStore(tmp_path / "openalex_usage.json"),
        service_usage=LiteratureUsageStore(tmp_path / "literature_usage.json"),
    )


# ============================================================================================
# in-memory service
# ============================================================================================

_TITLE_METHODS: dict[str, VerificationMethod] = {
    "dblp": VerificationMethod.DBLP,
    "crossref": VerificationMethod.CROSSREF,
    "openalex": VerificationMethod.OPENALEX,
    "arxiv": VerificationMethod.ARXIV_TITLE,
}


def _seen_by(work: Work) -> list[str]:
    return [s for s in work.sources_seen if s in CORE_SOURCES] or ["openalex"]


class CorpusSource:
    """A connector over a list of works: it knows the works whose ``sources_seen`` names it (works
    without a known source count as OpenAlex). Search keeps works whose title / abstract / topics
    contain at least half of the query words; ``error`` makes every call raise. Each lookup counts as
    one request of the source in :func:`~orange_core.literature.http.count_literature_calls` (it stands
    in for a network source)."""

    def __init__(self, name: str, works: list[Work], *, error: LiteratureError | None = None) -> None:
        self.name = name
        self.schemes = frozenset(KeyScheme)
        self._works = works
        self.error = error
        self.queries: list[str] = []

    def _visible(self) -> list[Work]:
        return [w for w in self._works if self.name in _seen_by(w)]

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        self.queries.append(query)
        record_literature_call(self.name)
        if self.error is not None:
            raise self.error
        terms = query.casefold().split()
        scored: list[tuple[float, int, Work]] = []
        for w in self._visible():
            text = " ".join([w.title, w.abstract or "", *w.topics]).casefold()
            score = sum(t in text for t in terms) / max(len(terms), 1)
            if score >= 0.5 and (year_from is None or w.year is None or w.year >= year_from):
                scored.append((score, w.cited_by or 0, w))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        works = [w for _, _, w in scored[:limit]]
        return SourceSearch(source=self.name, works=works, query=f"fake:{query}", total=len(scored))

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Works containing any of the terms, most shared terms first (an any-term search)."""
        self.queries.append("any:" + " ".join(terms))
        if self.error is not None:
            raise self.error
        wanted = [t.casefold() for t in terms if t.strip()]
        scored: list[tuple[int, int, Work]] = []
        for w in self._visible():
            text = " ".join([w.title, w.abstract or "", *w.topics]).casefold()
            score = sum(t in text for t in wanted)
            if score and (year_from is None or w.year is None or w.year >= year_from):
                scored.append((score, w.cited_by or 0, w))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        works = [w for _, _, w in scored[:limit]]
        return SourceSearch(
            source=self.name, works=works, query="fake-any:" + " ".join(terms), total=len(scored)
        )

    async def semantic_search(
        self, text: str, *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """A stand-in for OpenAlex's semantic search: works sharing any word of ``text`` (longer than
        three letters), most shared first. Recorded as ``semantic:<text>``."""
        self.queries.append("semantic:" + text)
        record_literature_call(self.name)
        if self.error is not None:
            raise self.error
        wanted = {t for t in text.casefold().split() if len(t) > 3}
        scored: list[tuple[int, int, Work]] = []
        for w in self._visible():
            words = set(" ".join([w.title, w.abstract or "", *w.topics]).casefold().split())
            score = len(wanted & words)
            if score and (year_from is None or w.year is None or w.year >= year_from):
                scored.append((score, w.cited_by or 0, w))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        works = [w for _, _, w in scored[:limit]]
        return SourceSearch(source=self.name, works=works, query="fake-semantic:" + text, total=len(scored))

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        self.queries.append(f"{scheme.value}:{value}")
        record_literature_call(self.name)
        if self.error is not None:
            raise self.error
        alias = f"{scheme.value}:{value}"
        return next((w for w in self._visible() if alias in w.aliases()), None)


class FakeLiteratureService(LiteratureService):
    """:class:`LiteratureService` over an in-memory corpus (no HTTP, no cache, no credits).

    Search, ``get``, privacy handling, merging and the citation-gate issues are the real ones; title
    lookups during :meth:`verify_reference` fuzzy-match the whole corpus (``check_candidate`` rules)
    and retraction status comes from ``Work.retracted`` (``None`` counts as checked and not
    retracted; failing both Crossref and OpenAlex makes it unknown, which blocks verification).
    ``failures`` maps a source name to the error that source raises (to test degraded behaviour);
    ``registries`` maps a DOI that no source knows to its registration agency (``CNKI`` …). The corpus
    has the four core sources (:data:`~orange_core.literature.http.CORE_SOURCES`).

    DOI cross-check: a corpus DOI counts as registered (and its corpus work as the registry's record)
    unless it is in ``unregistered`` (an aggregator's wrong DOI); a DOI in ``registries`` is registered
    with that agency; any other DOI does not exist.
    """

    def __init__(
        self,
        works: Iterable[Work] = (),
        config: LiteratureSection | LiteratureSettings | None = None,
        *,
        failures: Mapping[str, LiteratureError] | None = None,
        registries: Mapping[str, str] | None = None,
        unregistered: Iterable[str] = (),
    ) -> None:
        self.works: list[Work] = list(works)
        self.registries = {k.lower(): v for k, v in (registries or {}).items()}
        self.unregistered = {d.lower() for d in unregistered}
        self.retraction_checks: list[tuple[str, timedelta | None]] | None = []
        """Every retraction check as ``(doi, max_age)`` (tests); ``None`` records nothing (the demo
        server's long-lived instance)."""
        self.retraction_fetched_at: datetime | None = None
        failures = dict(failures or {})
        self.corpus_sources = {
            name: CorpusSource(name, self.works, error=failures.get(name)) for name in CORE_SOURCES
        }
        super().__init__(LiteratureHttp(use_cache=False, offline=True), config, sources=self.corpus_sources)

    def add(self, *works: Work) -> None:
        """Add works to the corpus (visible to every later call)."""
        self.works.extend(works)

    async def _find_by_title(
        self,
        title: str,
        authors: Sequence[str | Author] | None,
        year: int | None,
        trace: list[SourceQuery] | None = None,
    ) -> tuple[Work | None, VerificationMethod, CandidateCheck | None, list[Work], list[VerificationIssue]]:
        if trace is not None:
            trace.append(SourceQuery(source="fake", query=f"title:{title}", count=len(self.works)))
        best: tuple[Work, CandidateCheck] | None = None
        for w in self.works:
            if not any(s in self.enabled_sources for s in _seen_by(w)):
                continue
            check = check_candidate(w, title=title, authors=authors, year=year)
            if check.passed and (best is None or (check.title_score or 0) > (best[1].title_score or 0)):
                best = (w, check)
        if best is not None:
            method = _TITLE_METHODS.get(_seen_by(best[0])[0], VerificationMethod.OPENALEX)
            return best[0], method, best[1], [], []
        near = sorted(self.works, key=lambda w: -title_similarity(title, w.title))
        return (
            None,
            VerificationMethod.NONE,
            None,
            [w for w in near[:3] if title_similarity(title, w.title) > 0.5],
            [],
        )

    async def _doi_registry(self, doi: str, trace: list[SourceQuery] | None = None) -> DoiRegistration:
        """``registries`` maps a DOI unknown to the corpus to its (non-Crossref) registration agency; a
        corpus DOI is Crossref's (unless ``unregistered``); any other DOI does not exist."""
        agency = self.registries.get(doi.lower())
        if agency is not None and trace is not None:
            trace.append(SourceQuery(source="fake", query=f"ra:{doi}", count=1))
        if agency is not None:
            return DoiRegistration(agency=agency, exists=True)
        if doi.lower() not in self.unregistered and any(w.ids.doi == doi.lower() for w in self.works):
            return DoiRegistration(agency="Crossref", exists=True)
        return DoiRegistration(exists=False)

    async def _confirm_doi(self, work: Work, trace: list[SourceQuery] | None = None) -> DoiConfirmation:
        """A DOI in ``unregistered`` is not registered; every other DOI of the found work is."""
        doi = work.ids.doi or ""
        if doi.lower() in self.unregistered:
            return DoiConfirmation(doi=doi, confirmed=False, reason="not_registered", via="fake")
        return DoiConfirmation(doi=doi, confirmed=True, reason="registered", via="fake")

    async def _retraction_status(
        self, norm: str, trace: list[SourceQuery] | None = None, *, max_age: timedelta | None = None
    ) -> RetractionStatus:
        """The corpus is the truth: a corpus work is retracted iff ``Work.retracted is True``. Unknown
        (``retracted=None``) when the DOI is not in the corpus, or when every enabled retraction
        service (Crossref, OpenAlex) has a configured failure. Each call is recorded in
        :attr:`retraction_checks` as ``(doi, max_age)`` (unless it is ``None``); ``retraction_fetched_at`` (when set) is the
        ``fetched_at`` of every answer."""
        if self.retraction_checks is not None:
            self.retraction_checks.append((norm, max_age))
        if trace is not None:
            trace.append(SourceQuery(source="fake", query=f"doi:{norm}"))
        sources = [
            s
            for n, s in self.corpus_sources.items()
            if n in ("crossref", "openalex") and n in self.enabled_sources
        ]
        failures = [s.error for s in sources if s.error is not None]
        if sources and len(failures) == len(sources):
            return RetractionStatus(doi=norm, retracted=None, error=failures[-1].code)
        work = next((w for w in self.works if w.ids.doi == norm), None)
        if work is None:
            return RetractionStatus(doi=norm, retracted=None)
        notices = [RetractionNotice(type="retraction", source="fake")] if work.retracted else []
        return RetractionStatus(
            doi=norm,
            retracted=work.retracted is True,
            notices=notices,
            checked_via="fake",
            fetched_at=self.retraction_fetched_at,
        )
