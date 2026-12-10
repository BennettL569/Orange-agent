"""Europe PMC connector (``https://www.ebi.ac.uk/europepmc/webservices/rest``): PubMed / PMC records,
life-science preprints (bioRxiv, medRxiv, Preprints.org, Research Square …) and PubMed's retraction flags.

* Search: ``GET /search?query=TITLE_ABS:(…)&format=json&resultType=core`` — the keywords must occur in
  the title or abstract (``AND`` for :meth:`EuropePmcSource.search`, ``OR`` for
  :meth:`~EuropePmcSource.search_any`); ``PUB_YEAR:[<from> TO 3000]`` restricts the years.
* Lookup: ``GET /article/MED/<pmid>?format=json&resultType=core``; an unknown PMID answers 200 with
  ``hitCount: 0`` and an empty ``result``.
* A ``Retracted Publication`` publication type marks a retracted article (PubMed adds it when the
  retraction notice is indexed); its absence proves nothing, so ``retracted`` stays unknown otherwise.

Quirks (verified 2026-12-04): titles end with a period; ``abstractText`` carries HTML (``<sup>``); no
rate-limit headers and no published per-second limit (Orange paces it at 2 requests / s). Only keywords
and public identifiers are sent; no contact address.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_pmid
from orange_core.literature.model import Author, Work, WorkIds, WorkType, clean_text
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.sources.crossref import abstract_text

__all__ = [
    "EUROPEPMC_BASE",
    "EuropePmcSource",
    "any_terms_query",
    "keyword_query",
    "title_query",
    "work_from_europepmc",
]

EUROPEPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
MAX_TERMS = 8
MAX_ANY_TERMS = 12
_UNSAFE = re.compile(r"[^\w\-.']+", re.UNICODE)
_OPERATORS = frozenset({"and", "or", "not", "to"})
_RETRACTED_TYPES = frozenset({"retracted publication"})
_PREPRINT_SOURCES = frozenset({"PPR"})


def _term(raw: str) -> str | None:
    """One search term, safe inside a Lucene query: letters, digits, ``-``, ``.`` and ``'`` only;
    quoted when it is a phrase or contains punctuation; boolean operator words lower-cased."""
    words = [w.strip("-.'") for w in _UNSAFE.sub(" ", raw).split()]
    words = [w for w in words if w]
    if not words:
        return None
    text = " ".join(w.lower() if w.lower() in _OPERATORS else w for w in words)
    if len(words) > 1 or any(c in text for c in "-.'"):
        return '"' + text.replace('"', "") + '"'
    return text


def _terms(raw: Sequence[str], limit: int) -> list[str]:
    out = [t for t in (_term(r) for r in raw) if t]
    return list(dict.fromkeys(out))[:limit]


def _with_year(query: str, year_from: int | None) -> str:
    return f"{query} AND PUB_YEAR:[{int(year_from)} TO 3000]" if year_from is not None else query


def keyword_query(text: str, *, year_from: int | None = None) -> str:
    """``TITLE_ABS:(t1 AND t2 …)``: every keyword in the title or abstract (empty if none)."""
    terms = _terms(text.split(), MAX_TERMS)
    return _with_year(f"TITLE_ABS:({' AND '.join(terms)})", year_from) if terms else ""


def any_terms_query(terms: Sequence[str], *, year_from: int | None = None) -> str:
    """``TITLE_ABS:(t1 OR "t 2" …)``: any of the terms (phrases kept together)."""
    words = _terms(terms, MAX_ANY_TERMS)
    return _with_year(f"TITLE_ABS:({' OR '.join(words)})", year_from) if words else ""


def title_query(title: str, *, terms: Sequence[str] | None = None) -> str:
    """``TITLE:"<title words>"`` (a phrase), or — with privacy-reduced ``terms`` — ``TITLE:(k1 AND k2 …)``."""
    if terms is not None:
        words = _terms(terms, MAX_TERMS)
        return f"TITLE:({' AND '.join(words)})" if words else ""
    words = [w for w in (w.strip("-.'") for w in _UNSAFE.sub(" ", title).split()) if w]
    return f'TITLE:"{" ".join(words)}"' if words else ""


def _int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value[:4].isdigit():
        return int(value[:4])
    return None


def _authors(record: Mapping[str, Any]) -> list[Author]:
    listed = record.get("authorList")
    entries = listed.get("author") if isinstance(listed, Mapping) else None
    out: list[Author] = []
    for a in entries if isinstance(entries, list) else []:
        if not isinstance(a, Mapping):
            continue
        author_id = a.get("authorId")
        orcid = (
            author_id.get("value")
            if isinstance(author_id, Mapping) and str(author_id.get("type", "")).upper() == "ORCID"
            else None
        )
        if a.get("lastName"):
            out.append(
                Author(family=a.get("lastName"), given=a.get("firstName") or a.get("initials"), orcid=orcid)
            )
        elif a.get("collectiveName"):
            out.append(Author(family=a.get("collectiveName")))
        elif a.get("fullName"):
            out.append(_initials_name(str(a["fullName"]), orcid=orcid))
    if out:
        return out
    text = clean_text(record.get("authorString")) if isinstance(record.get("authorString"), str) else None
    return [_initials_name(n) for n in (text or "").rstrip(".").split(", ") if n.strip()]


def _initials_name(name: str, *, orcid: str | None = None) -> Author:
    """``"Zhou P"`` / ``"Yang XL"`` (PubMed order: family name, then initials)."""
    tokens = name.strip().split()
    if len(tokens) > 1 and tokens[-1].isupper() and len(tokens[-1]) <= 3:
        return Author(family=" ".join(tokens[:-1]), given=tokens[-1], orcid=orcid)
    return Author.parse(name, orcid=orcid)


def _pub_types(record: Mapping[str, Any]) -> list[str]:
    listed = record.get("pubTypeList")
    types = listed.get("pubType") if isinstance(listed, Mapping) else None
    if isinstance(types, str):
        return [types]
    return [str(t) for t in types or [] if t] if isinstance(types, list) else []


def _work_type(record: Mapping[str, Any], types: list[str]) -> WorkType:
    lowered = {t.lower() for t in types}
    if record.get("source") in _PREPRINT_SOURCES or "preprint" in lowered:
        return WorkType.PREPRINT
    if lowered & {"review", "systematic review", "review-article"}:
        return WorkType.REVIEW
    if lowered & {"book", "books and documents"}:
        return WorkType.BOOK
    if record.get("source") == "MED" or lowered & {"journal article", "research-article"}:
        return WorkType.JOURNAL_ARTICLE
    return WorkType.OTHER


def _pdf(record: Mapping[str, Any]) -> str | None:
    listed = record.get("fullTextUrlList")
    urls = listed.get("fullTextUrl") if isinstance(listed, Mapping) else None
    for u in urls if isinstance(urls, list) else []:
        if (
            isinstance(u, Mapping)
            and u.get("documentStyle") == "pdf"
            and u.get("availabilityCode") in ("OA", "F")
            and isinstance(u.get("url"), str)
        ):
            return str(u["url"])
    return None


def _strip_period(title: str) -> str:
    title = title.strip()
    return title[:-1] if title.endswith(".") and not title.endswith("..") else title


def work_from_europepmc(record: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    """Map one Europe PMC ``result`` (``resultType=core``) to :class:`Work` (``None`` without a DOI or
    PMID)."""
    source = record.get("source")
    pmid = normalize_pmid(str(record["pmid"])) if record.get("pmid") else None
    if pmid is None and source == "MED" and record.get("id"):
        pmid = normalize_pmid(str(record["id"]))
    ids = WorkIds(doi=record.get("doi"), pmid=pmid)
    if ids.key() is None:
        return None
    types = _pub_types(record)
    work_type = _work_type(record, types)
    journal_info = record.get("journalInfo") if isinstance(record.get("journalInfo"), Mapping) else {}
    journal = journal_info.get("journal") if isinstance(journal_info.get("journal"), Mapping) else {}
    book = record.get("bookOrReportDetails") if isinstance(record.get("bookOrReportDetails"), Mapping) else {}
    year = _int(record.get("pubYear"))
    years = {
        y
        for y in (
            year,
            _int(journal_info.get("yearOfPublication")),
            _int(journal_info.get("printPublicationDate")),
            _int(record.get("firstPublicationDate")),
        )
        if y is not None
    }
    # PubMed dates the published article; a preprint server's date is not a publication's
    dated = sorted(years) if work_type is not WorkType.PREPRINT and source == "MED" else []
    title = (
        _strip_period(clean_text(record.get("title")) or "") if isinstance(record.get("title"), str) else ""
    )
    if pmid:
        url = f"https://europepmc.org/article/MED/{pmid}"
    elif source and record.get("id"):
        url = f"https://europepmc.org/article/{source}/{record['id']}"
    else:
        url = None
    retracted = True if {t.lower() for t in types} & _RETRACTED_TYPES else None
    cited = record.get("citedByCount")
    return Work(
        ids=ids,
        title=title,
        authors=_authors(record),
        year=year,
        years=sorted(years),
        dated_years=dated,
        venue=journal.get("title") or book.get("publisher") or None,
        type=work_type,
        abstract=abstract_text(record.get("abstractText"))
        if isinstance(record.get("abstractText"), str)
        else None,
        cited_by=cited if isinstance(cited, int) and not isinstance(cited, bool) else None,
        url=url,
        oa_pdf_url=_pdf(record),
        retracted=retracted,
        sources_seen=["europepmc"],
        retrieved_at=retrieved_at or utcnow(),
    )


class EuropePmcSource:
    """Europe PMC: keyword / title search over titles and abstracts, PMID lookups."""

    name = "europepmc"
    schemes = frozenset({KeyScheme.PMID})

    def __init__(self, http: LiteratureHttp, *, base_url: str = EUROPEPMC_BASE) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def _search(self, query: str, limit: int) -> tuple[list[Work], int | None, bool]:
        params = {
            "query": query,
            "format": "json",
            "resultType": "core",
            "pageSize": max(1, min(int(limit), 100)),
        }
        resp = await self.http.request(self.name, f"{self.base_url}/search", params=params)
        if resp.status == 400:
            raise InvalidQuery("Europe PMC rejected the query", details={"source": self.name})
        data = resp.json_body(self.name)
        listed = data.get("resultList") if isinstance(data, Mapping) else None
        results = listed.get("result") if isinstance(listed, Mapping) else None
        works = [
            w
            for w in (
                work_from_europepmc(r, retrieved_at=resp.fetched_at)
                for r in results or []
                if isinstance(r, Mapping)
            )
            if w is not None
        ]
        total = data.get("hitCount") if isinstance(data, Mapping) else None
        return works, total if isinstance(total, int) else None, resp.from_cache

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        sent = keyword_query(query, year_from=year_from)
        if not sent:
            raise InvalidQuery("empty Europe PMC query", details={"source": self.name})
        works, total, cached = await self._search(sent, limit)
        return SourceSearch(
            source=self.name, works=works, query=f"query={sent}", total=total, from_cache=cached
        )

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Works with any of ``terms`` in the title or abstract, by Europe PMC relevance."""
        sent = any_terms_query(terms, year_from=year_from)
        if not sent:
            raise InvalidQuery("empty Europe PMC query", details={"source": self.name})
        works, total, cached = await self._search(sent, limit)
        return SourceSearch(
            source=self.name, works=works, query=f"query={sent}", total=total, from_cache=cached
        )

    async def search_title(
        self, title: str, *, limit: int = 5, terms: Sequence[str] | None = None
    ) -> list[Work]:
        """Title lookup of the citation gate: the title as a phrase, or every privacy-reduced keyword in
        the title."""
        sent = title_query(title, terms=terms)
        if not sent:
            return []
        works, _, _ = await self._search(sent, min(limit, 20))
        return works

    async def get(self, scheme: KeyScheme, value: str, *, max_age: timedelta | None = None) -> Work | None:
        """The PubMed record of a PMID. ``max_age``: use a cached answer only when it is at most that old
        (``timedelta(0)``: ask again; the retraction re-check)."""
        if scheme is not KeyScheme.PMID:
            return None
        pmid = normalize_pmid(value)
        if pmid is None:
            return None
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/article/MED/{pmid}",
            params={"format": "json", "resultType": "core"},
            max_age=max_age,
        )
        if resp.status in (400, 404):
            return None
        data = resp.json_body(self.name)
        record = data.get("result") if isinstance(data, Mapping) else None
        if not isinstance(record, Mapping) or not record:
            return None
        return work_from_europepmc(record, retrieved_at=resp.fetched_at)
