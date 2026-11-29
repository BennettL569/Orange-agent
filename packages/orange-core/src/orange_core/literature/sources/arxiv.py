"""arXiv connector (``https://export.arxiv.org/api/query``; Atom XML, 1 request / 3 s).

Quirks (verified 2026-11-27): ``id_list`` results come back sorted by date, **not** in input order
(we reorder); an unknown id gives 200 with ``totalResults=0``; a malformed id gives 400 with one error
entry; ``arxiv.org/api/query`` 302-redirects to plain http, so the export host is called directly.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import datetime

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidIdentifier, InvalidQuery, SourceUnavailable
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_arxiv_id
from orange_core.literature.model import Author, Work, WorkIds, WorkType, clean_text
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.terms import PROFILE_FIELD, PROFILE_NAMESPACE, AbstractProfile

__all__ = [
    "ARXIV_API",
    "ArxivSource",
    "any_terms_search_query",
    "build_search_query",
    "parse_atom",
    "title_search_query",
    "title_terms_query",
]

ARXIV_API = "https://export.arxiv.org/api/query"
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "os": "http://a9.com/-/spec/opensearch/1.1/",
    "orange": PROFILE_NAMESPACE,
}
MAX_TERMS = 6
#: Terms of an any-term search (:meth:`ArxivSource.search_any`).
MAX_ANY_TERMS = 12
#: Title words used by :func:`title_terms_query` (privacy-reduced title lookups).
MAX_TITLE_TERMS = 8
_UNSAFE_XML = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_QUERY_CHARS = re.compile(r"[^\w\-+.]+", re.UNICODE)


class _AtomError(Exception):
    def __init__(self, error_id: str, message: str) -> None:
        super().__init__(message)
        self.error_id = error_id
        self.message = message


def _stored_profile(text: str | None) -> AbstractProfile | None:
    """A stored abstract profile of an entry (Orange's sanitised eval fixtures,
    :mod:`~orange_core.literature.terms`; arXiv never sends one)."""
    if not text:
        return None
    try:
        return AbstractProfile.from_payload(json.loads(text))
    except ValueError:
        return None


def parse_atom(text: str, *, retrieved_at: datetime | None = None) -> tuple[list[Work], int | None]:
    """Parse an arXiv Atom feed into works (+ ``totalResults``). Raises ``_AtomError`` for error entries.

    ``retrieved_at``: fetch time of the response (cached responses keep theirs); defaults to now."""
    if _UNSAFE_XML.search(text):
        raise SourceUnavailable("arXiv returned an unexpected XML document", details={"source": "arxiv"})
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise SourceUnavailable(f"arXiv returned malformed XML: {exc}", details={"source": "arxiv"}) from exc
    total_text = root.findtext("os:totalResults", None, NS)
    total = int(total_text) if total_text and total_text.strip().isdigit() else None
    works: list[Work] = []
    now = retrieved_at or utcnow()
    for entry in root.findall("a:entry", NS):
        entry_id = (entry.findtext("a:id", "", NS) or "").strip()
        if "/api/errors" in entry_id:
            raise _AtomError(entry_id, clean_text(entry.findtext("a:summary", "", NS)) or "arXiv API error")
        arxiv_id = normalize_arxiv_id(entry_id)
        if not arxiv_id:
            continue
        published = entry.findtext("a:published", "", NS) or ""
        year = int(published[:4]) if published[:4].isdigit() else None
        authors = [
            Author.parse(name)
            for name in (clean_text(a.findtext("a:name", "", NS)) for a in entry.findall("a:author", NS))
            if name
        ]
        primary = entry.find("arxiv:primary_category", NS)
        categories = [primary.get("term")] if primary is not None and primary.get("term") else []
        categories += [c.get("term") for c in entry.findall("a:category", NS) if c.get("term")]
        journal_ref = clean_text(entry.findtext("arxiv:journal_ref", None, NS))
        works.append(
            Work(
                ids=WorkIds(arxiv=arxiv_id, doi=entry.findtext("arxiv:doi", None, NS)),
                title=entry.findtext("a:title", "", NS) or "",
                authors=authors,
                year=year,
                years=[year] if year is not None else [],
                venue=journal_ref or "arXiv",
                type=WorkType.PREPRINT,
                abstract=entry.findtext("a:summary", None, NS),
                abstract_profile=_stored_profile(entry.findtext(f"orange:{PROFILE_FIELD}", None, NS)),
                url=f"https://arxiv.org/abs/{arxiv_id}",
                oa_pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
                topics=list(dict.fromkeys(c for c in categories if c)),
                sources_seen=["arxiv"],
                retrieved_at=now,
            )
        )
    return works, total


def build_search_query(query: str, *, max_terms: int = MAX_TERMS) -> str:
    """``search_query`` from keyword text: ``all:"t1" AND all:"t2" …`` (at most ``max_terms`` terms)."""
    terms = [t for t in (_QUERY_CHARS.sub(" ", w).strip() for w in query.split()) if t]
    terms = list(dict.fromkeys(terms))[:max_terms]
    return " AND ".join(f'all:"{t}"' for t in terms)


def any_terms_search_query(terms: Sequence[str], *, max_terms: int = MAX_ANY_TERMS) -> str:
    """``search_query`` matching any of the terms: ``all:"t1" OR all:"t2" …`` (at most ``max_terms``)."""
    words = [w for w in (_QUERY_CHARS.sub(" ", t).strip() for t in terms) if w]
    words = list(dict.fromkeys(words))[:max_terms]
    return " OR ".join(f'all:"{w}"' for w in words)


def title_search_query(title: str) -> str:
    """``search_query`` for a phrase search in titles: ``ti:"<title words>"`` (empty if no words)."""
    words = _QUERY_CHARS.sub(" ", title).split()
    return f'ti:"{" ".join(words)}"' if words else ""


def title_terms_query(terms: Sequence[str], *, max_terms: int = MAX_TITLE_TERMS) -> str:
    """``search_query`` requiring every keyword in the title: ``ti:"t1" AND ti:"t2" …`` (empty if no
    terms). Used instead of the exact title in ``keywords_only`` privacy mode."""
    words = [w for w in (_QUERY_CHARS.sub(" ", t).strip() for t in terms) if w]
    words = list(dict.fromkeys(words))[:max_terms]
    return " AND ".join(f'ti:"{w}"' for w in words)


class ArxivSource:
    """arXiv API: lookups by id (reordered to the requested order) and keyword / title search."""

    name = "arxiv"
    schemes = frozenset({KeyScheme.ARXIV})

    def __init__(self, http: LiteratureHttp, *, api_url: str = ARXIV_API) -> None:
        self.http = http
        self.api_url = api_url

    async def _query(self, params: dict[str, str | int], *, ids: bool) -> tuple[list[Work], int | None, bool]:
        resp = await self.http.request(self.name, self.api_url, params=params)
        try:
            works, total = parse_atom(resp.text, retrieved_at=resp.fetched_at)
        except _AtomError as err:
            exc_type = InvalidIdentifier if ids else InvalidQuery
            raise exc_type(
                f"arXiv: {err.message}", details={"source": self.name, "error": err.error_id}
            ) from None
        if resp.status == 400:
            exc_type = InvalidIdentifier if ids else InvalidQuery
            raise exc_type("arXiv rejected the request", details={"source": self.name})
        return works, total, resp.from_cache

    async def get_many(self, ids: Sequence[str]) -> list[Work | None]:
        """Look up several ids; result ``i`` belongs to ``ids[i]`` (``None`` = unknown id).

        Malformed ids raise :class:`InvalidIdentifier` without contacting arXiv.
        """
        requested: list[str] = []
        for raw in ids:
            norm = normalize_arxiv_id(raw)
            if norm is None:
                raise InvalidIdentifier(
                    f"not an arXiv id: {raw!r}", details={"source": self.name, "value": raw}
                )
            requested.append(norm)
        unique = list(dict.fromkeys(requested))
        if not unique:
            return []
        works, _, _ = await self._query(
            {"id_list": ",".join(unique), "start": 0, "max_results": len(unique)}, ids=True
        )
        by_id = {w.ids.arxiv: w for w in works}
        return [by_id.get(i) for i in requested]

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        if scheme is not KeyScheme.ARXIV:
            return None
        return (await self.get_many([value]))[0]

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        search_query = build_search_query(query)
        if not search_query:
            raise InvalidQuery("empty arXiv query", details={"source": self.name})
        works, total, cached = await self._query(
            {
                "search_query": search_query,
                "start": 0,
                "max_results": max(1, min(int(limit), 200)),
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
            ids=False,
        )
        if year_from is not None:
            works = [w for w in works if w.year is None or w.year >= year_from]
        return SourceSearch(
            source=self.name,
            works=works,
            query=f"search_query={search_query}",
            total=total,
            from_cache=cached,
        )

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Works containing any of ``terms`` (``all:"t1" OR all:"t2" …``), by arXiv relevance."""
        search_query = any_terms_search_query(terms)
        if not search_query:
            raise InvalidQuery("empty arXiv query", details={"source": self.name})
        works, total, cached = await self._query(
            {
                "search_query": search_query,
                "start": 0,
                "max_results": max(1, min(int(limit), 200)),
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
            ids=False,
        )
        if year_from is not None:
            works = [w for w in works if w.year is None or w.year >= year_from]
        return SourceSearch(
            source=self.name, works=works, query=f"search_query={search_query}", total=total, from_cache=cached
        )

    async def search_title(
        self, title: str, *, limit: int = 5, terms: Sequence[str] | None = None
    ) -> list[Work]:
        """Title search used by reference verification: a phrase search for ``title``, or — when
        ``terms`` (privacy-reduced keywords) are given — every term in the title."""
        query = title_terms_query(terms) if terms is not None else title_search_query(title)
        if not query:
            return []
        works, _, _ = await self._query(
            {"search_query": query, "start": 0, "max_results": max(1, min(limit, 20))}, ids=False
        )
        return works
