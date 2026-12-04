"""OpenReview connector (``https://api2.openreview.net``, API v2): conference and workshop papers (ICLR,
NeurIPS, EMNLP Findings, TMLR …), including submissions under review, rejected and withdrawn ones.

* Search: ``GET /notes/search?term=<keywords>&source=forum&limit=<n>`` — a relevance search over
  titles, abstracts and authors that works without an account. Its limit is 20 requests a minute
  (``ratelimit-policy: 20;w=60``), so Orange spaces OpenReview requests 3 s apart.
* No lookup by id: ``GET /notes?id=…`` answers anonymous clients with a 403 "challenge" page (a bot
  wall, verified 2026-12-04) and the search does not match ids. An OpenReview id is therefore checked
  through its title (:meth:`OpenReviewSource.search_title`): the reference is verified when a title
  lookup finds the note with that id.

Venue of a note: ``content.venue`` (``ICLR 2026 Poster``, ``Submitted to ICLR 2026``, ``EMNLP 2023
Findings``); a submission that is not (yet) accepted — under review, rejected, withdrawn — counts as a
preprint. Only keywords (and, in ``full`` privacy mode, a claimed title) are sent; no contact address.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_openreview_id
from orange_core.literature.model import Author, Work, WorkIds, WorkType, clean_text
from orange_core.literature.sources.base import SourceSearch

__all__ = ["OPENREVIEW_API", "OPENREVIEW_WEB", "OpenReviewSource", "search_term", "work_from_openreview"]

OPENREVIEW_API = "https://api2.openreview.net"
OPENREVIEW_WEB = "https://openreview.net"
MAX_TERMS = 12
_UNSAFE = re.compile(r"[^\w\-.']+", re.UNICODE)
_UNPUBLISHED = re.compile(
    r"\b(?:submitted to|under review|rejected|withdrawn|desk[ _]rejected|blind submission)\b", re.IGNORECASE
)
_UNPUBLISHED_VENUE_ID = re.compile(
    r"/(?:Rejected|Withdrawn|Desk_Rejected)_Submission$|/Submission$", re.IGNORECASE
)
_JOURNAL = re.compile(r"\b(?:TMLR|Transactions on|Journal)\b", re.IGNORECASE)
_WORKSHOP = re.compile(r"\bworkshop\b", re.IGNORECASE)
_BIBTEX_YEAR = re.compile(r"\byear\s*=\s*[{\"]?\s*(\d{4})", re.IGNORECASE)
_VENUE_YEAR = re.compile(r"\b(19[89]\d|20\d{2})\b")


def search_term(text: str | Sequence[str], *, max_terms: int = MAX_TERMS) -> str:
    """The ``term`` OpenReview's search receives: the words, without punctuation (at most ``max_terms``)."""
    raw = text.split() if isinstance(text, str) else [w for t in text for w in t.split()]
    words = [w.strip("-.'") for w in (_UNSAFE.sub(" ", r).strip() for r in raw)]
    return " ".join(list(dict.fromkeys(w for w in words if w))[:max_terms])


def _value(content: Mapping[str, Any], key: str) -> Any:
    """API v2 wraps every content field in ``{"value": …}`` (API v1 did not)."""
    raw = content.get(key)
    return raw.get("value") if isinstance(raw, Mapping) else raw


def _year_of_ms(ms: Any) -> int | None:
    if isinstance(ms, int | float) and not isinstance(ms, bool) and ms > 0:
        return datetime.fromtimestamp(ms / 1000, tz=UTC).year
    return None


def _work_type(venue: str | None, venue_id: str | None) -> WorkType:
    text = venue or ""
    if _UNPUBLISHED.search(text) or (venue_id and _UNPUBLISHED_VENUE_ID.search(venue_id)):
        return WorkType.PREPRINT
    if not text:
        return WorkType.PREPRINT  # no venue: a submission without a decision
    if _JOURNAL.search(text):
        return WorkType.JOURNAL_ARTICLE
    return WorkType.CONFERENCE_PAPER


def work_from_openreview(note: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    """Map one note (a forum's submission) to :class:`Work` (``None`` for a reply, or without a title)."""
    note_id = note.get("id")
    forum = note.get("forum") or note_id
    if not isinstance(forum, str) or (note_id and note_id != forum):
        return None  # a review, comment or decision, not the paper
    openreview_id = normalize_openreview_id(forum)
    content = note.get("content") if isinstance(note.get("content"), Mapping) else {}
    title = _value(content, "title")
    if openreview_id is None or not isinstance(title, str) or not title.strip():
        return None
    venue = _value(content, "venue")
    venue = clean_text(venue) if isinstance(venue, str) else None
    venue_id = _value(content, "venueid")
    venue_id = venue_id if isinstance(venue_id, str) else None
    work_type = _work_type(venue, venue_id)
    bibtex = _value(content, "_bibtex")
    year: int | None = None
    if isinstance(bibtex, str) and (m := _BIBTEX_YEAR.search(bibtex)):
        year = int(m.group(1))
    if year is None and venue and (m := _VENUE_YEAR.search(venue)):
        year = int(m.group(1))
    if year is None:
        year = (
            _year_of_ms(note.get("pdate")) or _year_of_ms(note.get("odate")) or _year_of_ms(note.get("cdate"))
        )
    names = _value(content, "authors")
    authors = (
        [Author.parse(n) for n in names if isinstance(n, str) and n.strip()]
        if isinstance(names, list)
        else []
    )
    pdf = _value(content, "pdf")
    abstract = _value(content, "abstract")
    keywords = _value(content, "keywords")
    published = work_type is not WorkType.PREPRINT and not _WORKSHOP.search(venue or "")
    return Work(
        ids=WorkIds(openreview=openreview_id),
        title=title,
        authors=authors,
        year=year,
        years=[year] if year is not None else [],
        # the venue's decision dates a published paper; a submission's date does not
        dated_years=[year] if year is not None and published else [],
        venue=venue,
        type=work_type,
        abstract=abstract if isinstance(abstract, str) else None,
        url=f"{OPENREVIEW_WEB}/forum?id={openreview_id}",
        oa_pdf_url=f"{OPENREVIEW_WEB}{pdf}" if isinstance(pdf, str) and pdf.startswith("/") else None,
        topics=[str(k) for k in keywords if k][:10] if isinstance(keywords, list) else [],
        sources_seen=["openreview"],
        retrieved_at=retrieved_at or utcnow(),
    )


class OpenReviewSource:
    """OpenReview search (keywords, titles). Lookups by id are not possible anonymously (module
    docstring): :attr:`schemes` is empty."""

    name = "openreview"
    schemes: frozenset[KeyScheme] = frozenset()

    def __init__(self, http: LiteratureHttp, *, base_url: str = OPENREVIEW_API) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def _search(self, term: str, limit: int) -> tuple[list[Work], int | None, bool]:
        params = {"term": term, "source": "forum", "limit": max(1, min(int(limit), 50))}
        resp = await self.http.request(self.name, f"{self.base_url}/notes/search", params=params)
        if resp.status == 400:
            raise InvalidQuery("OpenReview rejected the query", details={"source": self.name})
        data = resp.json_body(self.name)
        notes = data.get("notes") if isinstance(data, Mapping) else None
        works = [
            w
            for w in (
                work_from_openreview(n, retrieved_at=resp.fetched_at)
                for n in notes or []
                if isinstance(n, Mapping)
            )
            if w is not None
        ]
        total = data.get("count") if isinstance(data, Mapping) else None
        return works, total if isinstance(total, int) else None, resp.from_cache

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        term = search_term(query)
        if not term:
            raise InvalidQuery("empty OpenReview query", details={"source": self.name})
        works, total, cached = await self._search(term, limit)
        if year_from is not None:
            works = [w for w in works if w.year is None or w.year >= year_from]
        return SourceSearch(
            source=self.name, works=works, query=f"term={term}", total=total, from_cache=cached
        )

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """OpenReview's search is a relevance search over any of its words already: the same request
        as :meth:`search` of the joined terms."""
        return await self.search(" ".join(t for t in terms if t.strip()), limit=limit, year_from=year_from)

    async def search_title(
        self, title: str, *, limit: int = 5, terms: Sequence[str] | None = None
    ) -> list[Work]:
        """Title lookup of the citation gate: the title's words, or the privacy-reduced ``terms``."""
        term = search_term(terms if terms is not None else title)
        if not term:
            return []
        works, _, _ = await self._search(term, min(limit, 20))
        return works

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        """Always ``None``: OpenReview answers id lookups of anonymous clients with a bot wall."""
        return None
