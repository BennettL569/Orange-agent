"""Semantic Scholar connector (``https://api.semanticscholar.org/graph/v1``) — **opt-in**.

The Semantic Scholar API license allows non-commercial use only, so Orange never calls it unless the
user turned it on: an ``[apis.<id>]`` entry with ``kind = "semantic_scholar"`` (``orange api enable
semantic_scholar``, or the switch on the APIs settings page) **and** ``semantic_scholar`` in the
project's ``[literature] sources``.

* Search: ``GET /paper/search?query=<keywords>&limit=<n>&year=<from>-&fields=…`` (relevance order).
* Lookups: ``GET /paper/DOI:<doi>``, ``/paper/ARXIV:<id>``, ``/paper/PMID:<pmid>``; 404 for an unknown id.

An API key (``x-api-key`` header) is optional. Without one, requests share a pool with every other
keyless client and often get 429 (verified 2026-12-04); Orange paces keyless requests 3 s apart and keyed
ones 1 s apart (the key's documented limit). Only keywords and public identifiers are sent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import (
    KeyScheme,
    is_arxiv_doi,
    normalize_arxiv_id,
    normalize_dblp_key,
    normalize_doi,
    normalize_pmid,
)
from orange_core.literature.model import Author, Work, WorkIds, WorkType
from orange_core.literature.sources.base import SourceSearch

__all__ = ["FIELDS", "SEMANTIC_SCHOLAR_BASE", "SemanticScholarSource", "work_from_semantic_scholar"]

SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
FIELDS = (
    "paperId,externalIds,title,authors,year,venue,abstract,citationCount,publicationTypes,"
    "openAccessPdf,url,publicationDate,journal"
)
MAX_TERMS = 12
_UNSAFE = re.compile(r"[^\w\-.']+", re.UNICODE)
_TYPES: dict[str, WorkType] = {
    "journalarticle": WorkType.JOURNAL_ARTICLE,
    "conference": WorkType.CONFERENCE_PAPER,
    "review": WorkType.REVIEW,
    "book": WorkType.BOOK,
    "booksection": WorkType.BOOK_CHAPTER,
    "dataset": WorkType.DATASET,
    "thesis": WorkType.DISSERTATION,
}
_PREFIX: dict[KeyScheme, str] = {KeyScheme.DOI: "DOI", KeyScheme.ARXIV: "ARXIV", KeyScheme.PMID: "PMID"}


def search_text(text: str | Sequence[str], *, max_terms: int = MAX_TERMS) -> str:
    """The ``query`` Semantic Scholar's search receives: plain words (its search syntax treats ``+``,
    ``|``, ``-``, quotes … as operators)."""
    raw = text.split() if isinstance(text, str) else [w for t in text for w in t.split()]
    words = [w.strip("-.'") for w in (_UNSAFE.sub(" ", r).strip() for r in raw)]
    return " ".join(list(dict.fromkeys(w for w in words if w))[:max_terms])


def _work_type(types: Any, arxiv: str | None, doi: str | None) -> WorkType | None:
    for raw in types if isinstance(types, list) else []:
        found = _TYPES.get(str(raw).lower())
        if found is not None:
            return found
    if arxiv and (doi is None or is_arxiv_doi(doi)):
        return WorkType.PREPRINT
    return None


def work_from_semantic_scholar(
    record: Mapping[str, Any], *, retrieved_at: datetime | None = None
) -> Work | None:
    """Map one paper record to :class:`Work` (``None`` without a DOI, arXiv id, PMID or dblp key)."""
    ext = record.get("externalIds") if isinstance(record.get("externalIds"), Mapping) else {}
    doi = normalize_doi(str(ext.get("DOI"))) if ext.get("DOI") else None
    arxiv = normalize_arxiv_id(str(ext.get("ArXiv"))) if ext.get("ArXiv") else None
    pmid = normalize_pmid(str(ext.get("PubMed"))) if ext.get("PubMed") else None
    dblp = normalize_dblp_key(str(ext.get("DBLP"))) if ext.get("DBLP") else None
    ids = WorkIds(doi=doi, arxiv=arxiv, pmid=pmid, dblp=dblp)
    if ids.key() is None:
        return None
    year = record.get("year") if isinstance(record.get("year"), int) else None
    journal = record.get("journal") if isinstance(record.get("journal"), Mapping) else {}
    venue = record.get("venue") or journal.get("name") or None
    pdf = record.get("openAccessPdf") if isinstance(record.get("openAccessPdf"), Mapping) else {}
    authors = [
        Author.parse(str(a["name"]))
        for a in record.get("authors") or []
        if isinstance(a, Mapping) and isinstance(a.get("name"), str) and a["name"].strip()
    ]
    cited = record.get("citationCount")
    abstract = record.get("abstract")
    return Work(
        ids=ids,
        title=record.get("title") if isinstance(record.get("title"), str) else "",
        authors=authors,
        year=year,
        years=[year] if year is not None else [],
        venue=venue if isinstance(venue, str) else None,
        type=_work_type(record.get("publicationTypes"), arxiv, doi),
        abstract=abstract if isinstance(abstract, str) else None,
        cited_by=cited if isinstance(cited, int) and not isinstance(cited, bool) else None,
        url=record.get("url") if isinstance(record.get("url"), str) else None,
        oa_pdf_url=pdf.get("url") if isinstance(pdf.get("url"), str) and pdf.get("url") else None,
        sources_seen=["semantic_scholar"],
        retrieved_at=retrieved_at or utcnow(),
    )


class SemanticScholarSource:
    """Semantic Scholar Academic Graph: keyword / title search and DOI / arXiv / PMID lookups."""

    name = "semantic_scholar"
    schemes = frozenset({KeyScheme.DOI, KeyScheme.ARXIV, KeyScheme.PMID})

    def __init__(
        self, http: LiteratureHttp, *, api_key: str | None = None, base_url: str = SEMANTIC_SCHOLAR_BASE
    ) -> None:
        self.http = http
        self._api_key = api_key or None
        self.base_url = base_url.rstrip("/")

    @property
    def has_key(self) -> bool:
        return self._api_key is not None

    @property
    def bucket(self) -> str:
        """Limiter bucket: 1 request / s with a key, 1 / 3 s in the shared keyless pool."""
        return "semantic_scholar" if self._api_key else "semantic_scholar_public"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key} if self._api_key else {}

    async def _search(
        self, text: str, limit: int, year_from: int | None
    ) -> tuple[list[Work], int | None, bool, str]:
        params: dict[str, Any] = {"query": text, "limit": max(1, min(int(limit), 100)), "fields": FIELDS}
        if year_from is not None:
            params["year"] = f"{int(year_from)}-"
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/paper/search",
            params=params,
            headers=self._headers(),
            bucket=self.bucket,
        )
        if resp.status == 400:
            raise InvalidQuery("Semantic Scholar rejected the query", details={"source": self.name})
        data = resp.json_body(self.name)
        records = data.get("data") if isinstance(data, Mapping) else None
        works = [
            w
            for w in (
                work_from_semantic_scholar(r, retrieved_at=resp.fetched_at)
                for r in records or []
                if isinstance(r, Mapping)
            )
            if w is not None
        ]
        total = data.get("total") if isinstance(data, Mapping) else None
        sent = f"query={text}" + (f"&year={params['year']}" if "year" in params else "")
        return works, total if isinstance(total, int) else None, resp.from_cache, sent

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        text = search_text(query)
        if not text:
            raise InvalidQuery("empty Semantic Scholar query", details={"source": self.name})
        works, total, cached, sent = await self._search(text, limit, year_from)
        return SourceSearch(source=self.name, works=works, query=sent, total=total, from_cache=cached)

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Semantic Scholar's search ranks works by relevance to any of the words: the same request as
        :meth:`search` of the joined terms."""
        return await self.search(" ".join(t for t in terms if t.strip()), limit=limit, year_from=year_from)

    async def search_title(
        self, title: str, *, limit: int = 5, terms: Sequence[str] | None = None
    ) -> list[Work]:
        """Title lookup of the citation gate: the title's words, or the privacy-reduced ``terms``."""
        text = search_text(
            terms if terms is not None else title, max_terms=32 if terms is None else MAX_TERMS
        )
        if not text:
            return []
        works, _, _, _ = await self._search(text, min(limit, 20), None)
        return works

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        prefix = _PREFIX.get(scheme)
        if prefix is None:
            return None
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/paper/{prefix}:{quote(value, safe='/')}",
            params={"fields": FIELDS},
            headers=self._headers(),
            bucket=self.bucket,
        )
        if resp.status in (400, 404):
            return None
        data = resp.json_body(self.name)
        return (
            work_from_semantic_scholar(data, retrieved_at=resp.fetched_at)
            if isinstance(data, Mapping)
            else None
        )
