"""Crossref connector (``https://api.crossref.org``): DOI metadata, strict bibliographic matching and
retraction detection (Retraction Watch data is inside Crossref's ``updated-by``).

``query.bibliographic`` returns junk for famous titles — e.g. the top hits for "Attention is all you
need" are 2025 ``posted-content`` re-deposits under prefix ``10.65215``. :meth:`CrossrefSource.match`
therefore never accepts a hit without checking type, title, author overlap and year.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_doi
from orange_core.literature.matching import MAX_YEAR_SPREAD, CandidateCheck, check_candidate, claimed_surname
from orange_core.literature.model import (
    Author,
    RetractionNotice,
    RetractionStatus,
    Work,
    WorkIds,
    WorkType,
)
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.terms import PROFILE_FIELD, AbstractProfile

__all__ = [
    "CONCERN_TYPES",
    "CROSSREF_BASE",
    "PULLED_TYPES",
    "BibliographicMatch",
    "CrossrefSource",
    "RejectedCandidate",
    "abstract_text",
    "crossref_dated_years",
    "crossref_years",
    "is_retraction_notice",
    "retraction_from_crossref",
    "work_from_crossref",
]

CROSSREF_BASE = "https://api.crossref.org"
SELECT_FIELDS = (
    "DOI,title,author,issued,published,published-print,published-online,container-title,type,"
    "is-referenced-by-count,updated-by,update-to,abstract,URL,subject,score"
)
#: ``updated-by`` types that mean the work was pulled.
PULLED_TYPES = frozenset({"retraction", "withdrawal", "removal"})
#: ``updated-by`` types that are warnings, not retractions.
CONCERN_TYPES = frozenset({"expression_of_concern", "expression-of-concern"})
#: Crossref types that are never a citable match for a bibliographic reference.
REJECTED_MATCH_TYPES = frozenset(
    {
        "peer-review",
        "component",
        "grant",
        "standard",
        "database",
        "journal",
        "journal-issue",
        "journal-volume",
        "proceedings",
        "proceedings-series",
        "book-series",
        "book-set",
        "report-series",
        "report-component",
        "other",
    }
)
#: Retraction checks ignore cached Crossref records older than this.
RETRACTION_MAX_AGE = timedelta(days=1)
_TYPES: dict[str, WorkType] = {
    "journal-article": WorkType.JOURNAL_ARTICLE,
    "proceedings-article": WorkType.CONFERENCE_PAPER,
    "posted-content": WorkType.PREPRINT,
    "book-chapter": WorkType.BOOK_CHAPTER,
    "book-section": WorkType.BOOK_CHAPTER,
    "book-part": WorkType.BOOK_CHAPTER,
    "book": WorkType.BOOK,
    "monograph": WorkType.BOOK,
    "edited-book": WorkType.BOOK,
    "reference-book": WorkType.BOOK,
    "dissertation": WorkType.DISSERTATION,
    "report": WorkType.REPORT,
    "dataset": WorkType.DATASET,
}
_TAG_RE = re.compile(r"<[^>]+>")
_RETRACTED_TITLE_RE = re.compile(r"^\s*(?:retracted|withdrawn)\s*[:\-]", re.IGNORECASE)


def _first_text(value: Any) -> str | None:
    if isinstance(value, list):
        return next((str(v) for v in value if v), None)
    return str(value) if value else None


#: Crossref date fields that date the publication itself (not the DOI registration or a re-deposit),
#: in order of preference.
_PUBLICATION_DATES = ("issued", "published", "published-print", "published-online", "posted")
#: Dates of the printed / issued version; a ``published-online`` date more than
#: :data:`~orange_core.literature.matching.MAX_YEAR_SPREAD` years after the earliest of them is the
#: digitisation of a back file (Wiley, OUP, Springer put decades-old articles online with that date).
_PRINT_DATES = ("issued", "published", "published-print")
_FOUR_DIGIT_YEAR_RE = re.compile(r"(?<![\d.])(1[89]\d{2}|20\d{2})(?![\d.])")
#: ``IJCNN'91``, ``ICML ’17`` — only the apostrophe form (``-95`` is too often just a number).
_TWO_DIGIT_YEAR_RE = re.compile(r"['\u2019\u2018]\s?(\d{2})(?!\d)")


def _date_year(value: Any) -> int | None:
    parts = value.get("date-parts") if isinstance(value, dict) else None
    if parts and isinstance(parts[0], list) and parts[0] and isinstance(parts[0][0], int):
        return parts[0][0]
    return None


def _named_year(text: str | None, *, latest: int) -> int | None:
    """Year written in an event or proceedings name: ``2016 IEEE Conference …`` or ``IJCNN'91``."""
    if not text:
        return None
    if m := _FOUR_DIGIT_YEAR_RE.search(text):
        year = int(m.group(1))
        return year if year <= latest else None
    if m := _TWO_DIGIT_YEAR_RE.search(text):
        two = int(m.group(1))
        year = 2000 + two if 2000 + two <= latest else 1900 + two
        return year
    return None


def crossref_dated_years(
    msg: Mapping[str, Any], *, now: datetime | None = None
) -> tuple[int | None, list[int], list[int]]:
    """``(preferred year, every publication year, dated years)`` of a Crossref work message.

    Publication years: ``issued`` / ``published`` / ``published-print`` / ``published-online`` /
    ``posted``, the event's start date, and — for proceedings — the year in the event name, acronym or
    proceedings title (``Proceedings of IJCNN'91``: legacy proceedings digitised years later often have
    no issued date at all). A ``published-online`` year more than
    :data:`~orange_core.literature.matching.MAX_YEAR_SPREAD` years after the print / issued year is a
    back-file digitisation date and left out. The preferred year is the first of those in that order;
    only when none exists does the DOI registration date (``created``) stand in, and it is never listed
    among the publication years (it is the digitisation year for old proceedings). Dated years
    (:attr:`Work.dated_years <orange_core.literature.model.Work.dated_years>`): the publication years of
    a published version — none for ``posted-content`` (a preprint's posting date)."""
    latest = (now or utcnow()).year + 1
    printed = [y for y in (_date_year(msg.get(k)) for k in _PRINT_DATES) if y is not None]
    first_print = min(printed) if printed else None
    dated: list[int] = []
    for key in _PUBLICATION_DATES:
        y = _date_year(msg.get(key))
        if y is None:
            continue
        if key == "published-online" and first_print is not None and y > first_print + MAX_YEAR_SPREAD:
            continue  # back-file digitisation, not a publication year
        dated.append(y)
    event = msg.get("event") if isinstance(msg.get("event"), dict) else {}
    named: list[int] = []
    if y := _date_year(event.get("start")):
        named.append(y)
    texts: list[str | None] = [event.get("name"), event.get("acronym")] if event else []
    if event or msg.get("type") == "proceedings-article":
        texts += [str(t) for t in msg.get("container-title") or [] if t]
    for text in texts:
        if (y := _named_year(text if isinstance(text, str) else None, latest=latest)) is not None:
            named.append(y)
    years = sorted({*dated, *named})
    preferred = dated[0] if dated else (named[0] if named else _date_year(msg.get("created")))
    published_version = msg.get("type") != "posted-content"
    return preferred, years, years if published_version else []


def crossref_years(msg: Mapping[str, Any], *, now: datetime | None = None) -> tuple[int | None, list[int]]:
    """``(preferred year, every publication year)`` of a Crossref work message
    (:func:`crossref_dated_years`)."""
    preferred, years, _ = crossref_dated_years(msg, now=now)
    return preferred, years


def _year(msg: Mapping[str, Any]) -> int | None:
    return crossref_years(msg)[0]


def abstract_text(text: str | None) -> str | None:
    """The plain text of a Crossref ``abstract`` (JATS XML): tags removed, entities decoded, whitespace
    collapsed, a leading "Abstract" heading dropped; ``None`` when nothing is left."""
    return _strip_jats(text)


def _strip_jats(text: str | None) -> str | None:
    if not text or not isinstance(text, str):
        return None
    plain = html.unescape(_TAG_RE.sub(" ", text))
    plain = re.sub(r"^\s*abstract\s+", "", " ".join(plain.split()), flags=re.IGNORECASE)
    return plain or None


def _authors(msg: Mapping[str, Any]) -> list[Author]:
    out = []
    for a in msg.get("author") or []:
        if not isinstance(a, dict):
            continue
        if a.get("family") or a.get("given"):
            out.append(Author(family=a.get("family"), given=a.get("given"), orcid=a.get("ORCID")))
        elif a.get("name"):
            out.append(Author(family=a["name"], orcid=a.get("ORCID")))
    return out


def retraction_from_crossref(msg: Mapping[str, Any]) -> tuple[list[RetractionNotice], list[RetractionNotice]]:
    """``(pulled notices, concerns)`` from a work's ``updated-by`` list."""
    pulled: list[RetractionNotice] = []
    concerns: list[RetractionNotice] = []
    for u in msg.get("updated-by") or []:
        if not isinstance(u, dict):
            continue
        kind = str(u.get("type") or "").lower()
        notice = RetractionNotice(
            type=kind,
            notice_doi=normalize_doi(u.get("DOI")),
            source=u.get("source"),
            date=(u.get("updated") or {}).get("date-time") if isinstance(u.get("updated"), dict) else None,
        )
        if kind in PULLED_TYPES:
            pulled.append(notice)
        elif kind in CONCERN_TYPES:
            concerns.append(notice)
    return pulled, concerns


def is_retraction_notice(msg: Mapping[str, Any]) -> bool:
    """The record *is* a retraction/withdrawal notice (it carries ``update-to`` of a pulled type)."""
    return any(
        isinstance(u, dict) and str(u.get("type") or "").lower() in PULLED_TYPES
        for u in msg.get("update-to") or []
    )


def _is_retracted(msg: Mapping[str, Any], pulled: list[RetractionNotice], title: str) -> bool:
    if pulled:
        return True
    # Publishers retitle pulled articles "RETRACTED: …" — but notices sometimes carry that title too.
    return bool(_RETRACTED_TITLE_RE.match(title)) and not is_retraction_notice(msg)


def work_from_crossref(msg: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    """Map one Crossref work message to :class:`Work` (``None`` without a DOI). ``retrieved_at`` is
    the response's fetch time (cached responses keep theirs); defaults to now."""
    doi = normalize_doi(msg.get("DOI"))
    if not doi:
        return None
    title = _first_text(msg.get("title")) or _first_text(msg.get("original-title")) or ""
    pulled, _ = retraction_from_crossref(msg)
    retracted = _is_retracted(msg, pulled, title)
    raw_type = msg.get("type")
    year, years, dated_years = crossref_dated_years(msg, now=retrieved_at)
    return Work(
        ids=WorkIds(doi=doi),
        title=title,
        authors=_authors(msg),
        year=year,
        years=years,
        dated_years=dated_years,
        venue=_first_text(msg.get("container-title")),
        type=_TYPES.get(raw_type, WorkType.OTHER) if raw_type else None,
        abstract=abstract_text(msg.get("abstract")),
        abstract_profile=AbstractProfile.from_payload(msg.get(PROFILE_FIELD)),
        cited_by=msg.get("is-referenced-by-count")
        if isinstance(msg.get("is-referenced-by-count"), int)
        else None,
        url=msg.get("URL") or f"https://doi.org/{doi}",
        topics=[str(s) for s in msg.get("subject") or [] if s],
        retracted=retracted,
        sources_seen=["crossref"],
        retrieved_at=retrieved_at or utcnow(),
    )


class RejectedCandidate(BaseModel):
    work: Work
    crossref_type: str | None = None
    reasons: list[str] = Field(default_factory=list)
    """``type``, ``title``, ``authors``, ``year`` (rules that failed or could not be checked)."""
    check: CandidateCheck


class BibliographicMatch(BaseModel):
    """Strictly validated result of a ``query.bibliographic`` lookup."""

    query: str
    accepted: list[Work] = Field(default_factory=list)
    """Candidates passing every rule, best first (published types before posted-content)."""
    checks: list[CandidateCheck] = Field(default_factory=list)
    """Checks of ``accepted`` (same order)."""
    rejected: list[RejectedCandidate] = Field(default_factory=list)

    @property
    def best(self) -> Work | None:
        return self.accepted[0] if self.accepted else None


class CrossrefSource:
    """Crossref works: DOI lookups, strict bibliographic matching, retraction status, search."""

    name = "crossref"
    schemes = frozenset({KeyScheme.DOI})

    def __init__(self, http: LiteratureHttp, *, base_url: str = CROSSREF_BASE) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def _get_message(
        self, doi: str, *, max_age: timedelta | None = None
    ) -> tuple[dict[str, Any] | None, datetime | None]:
        resp = await self.http.request(
            self.name, f"{self.base_url}/works/{quote(doi, safe='/:;()._-')}", max_age=max_age
        )
        if resp.status in (400, 404):  # 404 has a text/plain body "Resource not found."
            return None, None
        data = resp.json_body(self.name)
        msg = data.get("message") if isinstance(data, dict) else None
        return (msg, resp.fetched_at) if isinstance(msg, dict) else (None, None)

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        if scheme is not KeyScheme.DOI:
            return None
        msg, fetched_at = await self._get_message(value)
        return work_from_crossref(msg, retrieved_at=fetched_at) if msg else None

    async def retraction_status(
        self, doi: str, *, max_age: timedelta | None = None
    ) -> RetractionStatus | None:
        """Retraction status from Crossref (``None`` when Crossref does not know the DOI). A cached
        answer is used when it is at most ``max_age`` old (default :data:`RETRACTION_MAX_AGE`;
        ``timedelta(0)``: ask again); its ``fetched_at`` is when Crossref gave it."""
        msg, fetched_at = await self._get_message(
            doi, max_age=RETRACTION_MAX_AGE if max_age is None else max_age
        )
        if msg is None:
            return None
        pulled, concerns = retraction_from_crossref(msg)
        title = _first_text(msg.get("title")) or ""
        retracted = _is_retracted(msg, pulled, title)
        return RetractionStatus(
            doi=doi,
            retracted=retracted,
            notices=pulled,
            concerns=concerns,
            checked_via=self.name,
            fetched_at=fetched_at,
        )

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        if not query.strip():
            raise InvalidQuery("empty Crossref query", details={"source": self.name})
        params: dict[str, Any] = {
            "query": query,
            "rows": max(1, min(int(limit), 100)),
            "select": SELECT_FIELDS,
        }
        if year_from is not None:
            params["filter"] = f"from-pub-date:{int(year_from)}"
        resp = await self.http.request(self.name, f"{self.base_url}/works", params=params)
        if resp.status == 400:
            raise InvalidQuery("Crossref rejected the query", details={"source": self.name})
        data = resp.json_body(self.name)
        message = data.get("message") if isinstance(data, dict) else {}
        items = message.get("items") if isinstance(message, dict) else []
        works = [
            w
            for w in (
                work_from_crossref(i, retrieved_at=resp.fetched_at)
                for i in items or []
                if isinstance(i, dict)
            )
            if w
        ]
        sent = f"query={query}" + (f"&filter={params['filter']}" if "filter" in params else "")
        return SourceSearch(
            source=self.name,
            works=works,
            query=sent,
            total=message.get("total-results") if isinstance(message, dict) else None,
            from_cache=resp.from_cache,
        )

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Crossref's ``query`` is a relevance search over any of its words already: the same request
        as :meth:`search` of the joined terms."""
        return await self.search(" ".join(t for t in terms if t.strip()), limit=limit, year_from=year_from)

    @staticmethod
    def bibliographic_text(
        title: str, *, authors: Sequence[str | Author] | None = None, year: int | None = None
    ) -> str:
        """The ``query.bibliographic`` value :meth:`match` sends: title text, up to three claimed
        surnames, the year."""
        surnames = [s for s in (claimed_surname(a) for a in authors or []) if s][:3]
        return " ".join([title.strip(), *surnames, *([str(year)] if year else [])])

    async def match(
        self,
        title: str,
        *,
        authors: Sequence[str | Author] | None = None,
        year: int | None = None,
        rows: int = 5,
        query_title: str | None = None,
    ) -> BibliographicMatch:
        """``query.bibliographic`` lookup with STRICT post-validation of every hit:

        * type must be a citable work type (no peer reviews, components, journals …);
        * ``posted-content`` is accepted only when the claimed year is known and within ±1 (re-deposited
          copies of famous papers carry the re-deposit year);
        * the title rule of :func:`~orange_core.literature.matching.check_candidate` (length-dependent
          similarity, same content words), author surname overlap ≥ 0.5 (when authors are claimed, the hit must
          have authors), year within ±1 (when a year is claimed, the hit must have one).

        ``query_title`` replaces the title in the *sent* query (the privacy-reduced keywords); hits are
        still validated against the full claimed ``title``.
        """
        if not title.strip() or (query_title is not None and not query_title.strip()):
            raise InvalidQuery(
                "a title is required for bibliographic matching", details={"source": self.name}
            )
        text = self.bibliographic_text(query_title or title, authors=authors, year=year)
        params = {"query.bibliographic": text, "rows": max(1, min(int(rows), 20)), "select": SELECT_FIELDS}
        resp = await self.http.request(self.name, f"{self.base_url}/works", params=params)
        result = BibliographicMatch(query=f"query.bibliographic={text}")
        if resp.status == 400:
            raise InvalidQuery("Crossref rejected the bibliographic query", details={"source": self.name})
        data = resp.json_body(self.name)
        message = data.get("message") if isinstance(data, dict) else {}
        scored: list[tuple[tuple[int, float, float], Work, CandidateCheck]] = []
        for item in (message.get("items") if isinstance(message, dict) else None) or []:
            if not isinstance(item, dict):
                continue
            work = work_from_crossref(item, retrieved_at=resp.fetched_at)
            if work is None:
                continue
            raw_type = item.get("type")
            check = check_candidate(work, title=title, authors=authors, year=year)
            reasons = list(check.failures) + list(check.unchecked)
            if raw_type in REJECTED_MATCH_TYPES:
                reasons.insert(0, "type")
            if raw_type == "posted-content" and (
                year is None or check.year_delta is None or abs(check.year_delta) > 1
            ):
                if "type" not in reasons:
                    reasons.insert(0, "type")
            if reasons:
                result.rejected.append(
                    RejectedCandidate(
                        work=work, crossref_type=raw_type, reasons=list(dict.fromkeys(reasons)), check=check
                    )
                )
                continue
            rank = (
                1 if raw_type == "posted-content" else 0,
                -(check.title_score or 0.0),
                -float(item.get("score") or 0.0),
            )
            scored.append((rank, work, check))
        scored.sort(key=lambda x: x[0])
        result.accepted = [w for _, w, _ in scored]
        result.checks = [c for _, _, c in scored]
        return result
