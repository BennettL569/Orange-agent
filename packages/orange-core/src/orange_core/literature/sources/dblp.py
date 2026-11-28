"""dblp connector over SPARQL (``https://sparql.dblp.org/sparql``, a QLever endpoint).

The dblp search API (``dblp.org/search/*/api``) sits behind an Anubis bot wall (HTTP 202 + HTML) and
must not be automated; the SPARQL endpoint answers normally. dblp titles end with a period
("Attention is All you Need.") — stripped when mapping.

Every lookup is two small queries (verified live 2026-11-27):

1. **find** — ``SELECT ?p ?title ?year`` with ``CONTAINS(LCASE(?title), …)`` filters and typed
   ``xsd:gYear`` comparisons, no ``ORDER BY``, ``LIMIT n`` (0.6–3 s). ``STR(?year)`` comparisons and
   ``ORDER BY`` make QLever scan and sort far more and answer ``429 Operation timed out`` after 30 s.
2. **describe** — the found record keys in ``VALUES`` with a fixed predicate list plus the ordered
   author signatures (``UNION``), ~50 ms. A single query that joins the signatures with ``OPTIONAL``
   and ``GROUP BY`` times out even for one record.

Exact-title equality is brittle (case, punctuation), so title lookups filter on the longest plain
segment of the title and the caller fuzzy-matches in Python.

**Only where it is fast.** Every request has a short timeout (:data:`DBLP_TIMEOUT`, 10 s) and a
timeout — ours, or the endpoint's 429 "Operation timed out" — is never retried. Title lookups (one
long needle, or a few long words, with a year range) answer in seconds. Keyword search over titles
(several short ``CONTAINS`` terms, no year) makes QLever scan everything and time out after ~30 s
(re-checked 2026-11-28), so :class:`~orange_core.literature.service.LiteratureService` leaves dblp
out of keyword searches unless ``[literature] dblp_keyword_search = true``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidIdentifier, InvalidQuery, LiteratureError, SourceUnavailable
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_arxiv_id, normalize_dblp_key
from orange_core.literature.model import Author, Work, WorkIds, WorkType
from orange_core.literature.sources.base import SourceSearch

__all__ = [
    "DBLP_SPARQL",
    "DBLP_TIMEOUT",
    "DblpSource",
    "describe_query",
    "keyword_query",
    "record_query",
    "title_needle",
    "title_query",
    "title_terms",
    "title_terms_query",
    "works_from_description",
    "works_from_sparql",
]

log = logging.getLogger(__name__)

DBLP_SPARQL = "https://sparql.dblp.org/sparql"
#: Seconds a dblp SPARQL request may take; timeouts are not retried (module docstring).
DBLP_TIMEOUT = 10.0
_ACCEPT = {"Accept": "application/sparql-results+json"}
_REC_PREFIX = "https://dblp.org/rec/"
_SCHEMA = "https://dblp.org/rdf/schema#"
_RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
MAX_KEYWORD_TERMS = 4
#: Records described per request (keeps the ``VALUES`` block and the URL small).
MAX_DESCRIBE = 50
_TYPES: dict[str, WorkType] = {
    "Inproceedings": WorkType.CONFERENCE_PAPER,
    "Article": WorkType.JOURNAL_ARTICLE,
    "Informal": WorkType.PREPRINT,
    "Book": WorkType.BOOK,
    "Incollection": WorkType.BOOK_CHAPTER,
    "Editorship": WorkType.BOOK,
    "Data": WorkType.DATASET,
    "Reference": WorkType.OTHER,
    "Withdrawn": WorkType.OTHER,
}
_CORR_KEY_RE = re.compile(r"^journals/corr/abs-(\d{4})-(\d{4,5})$")
_SEGMENT_SPLIT = re.compile(r"[^a-z0-9 ]+")

_PREFIXES = (
    f"PREFIX dblp: <{_SCHEMA}>\n"
    "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>\n"
    "PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>\n"
)
_DESCRIBED = ("title", "yearOfPublication", "publishedIn", "doi", "primaryDocumentPage")


def _literal(text: str) -> str:
    """A SPARQL string literal (JSON escaping is a valid subset of SPARQL's)."""
    cleaned = "".join(ch for ch in text if ch >= " ")
    return json.dumps(cleaned, ensure_ascii=False)


def _gyear(year: int) -> str:
    return f'"{int(year):04d}"^^xsd:gYear'


def _find(filters: Sequence[str], *, limit: int) -> str:
    lines = [
        _PREFIXES + "SELECT ?p ?title ?year WHERE {",
        "  ?p dblp:title ?title ; dblp:yearOfPublication ?year .",
        *(f"  FILTER({f})" for f in filters),
        "}",
        f"LIMIT {max(1, int(limit))}",
    ]
    return "\n".join(lines) + "\n"


def _contains(needle: str) -> str:
    return f"CONTAINS(LCASE(?title), {_literal(needle)})"


def title_needle(title: str) -> str:
    """Longest lower-case segment of ``title`` made only of ASCII letters, digits and spaces — what
    dblp's lower-cased title must contain verbatim (accented letters and punctuation split segments,
    because their spelling in dblp may differ)."""
    lowered = title.casefold()
    segments = [" ".join(s.split()) for s in _SEGMENT_SPLIT.split(lowered)]
    segments = [s for s in segments if s]
    return max(segments, key=len) if segments else ""


def title_query(title: str, *, year: int | None = None, limit: int = 10) -> str:
    """Find query: titles containing :func:`title_needle` (optionally published ``year ± 1``)."""
    needle = title_needle(title)
    if not needle:
        raise InvalidQuery("title has no searchable words", details={"source": "dblp"})
    filters = []
    if year is not None:
        filters.append(f"?year >= {_gyear(year - 1)} && ?year <= {_gyear(year + 1)}")
    filters.append(_contains(needle))
    return _find(filters, limit=limit)


def title_terms(terms: Sequence[str], *, max_terms: int = MAX_KEYWORD_TERMS) -> list[str]:
    """The plain words of ``terms`` usable as dblp ``CONTAINS`` needles (ASCII letters/digits, ≥ 3
    characters; hyphenated terms are split), longest first, at most ``max_terms``."""
    words: list[str] = []
    for term in terms:
        for part in _SEGMENT_SPLIT.split(term.casefold()):
            for word in part.split():
                if len(word) >= 3 and word not in words:
                    words.append(word)
    return sorted(words, key=len, reverse=True)[:max_terms]


def title_terms_query(
    terms: Sequence[str], *, year: int | None = None, limit: int = 10, max_terms: int = MAX_KEYWORD_TERMS
) -> str:
    """Find query for privacy-reduced title lookups: titles containing every word of
    :func:`title_terms` (optionally published ``year ± 1``)."""
    words = title_terms(terms, max_terms=max_terms)
    if not words:
        raise InvalidQuery("title has no searchable words", details={"source": "dblp"})
    filters = []
    if year is not None:
        filters.append(f"?year >= {_gyear(year - 1)} && ?year <= {_gyear(year + 1)}")
    filters.append(" && ".join(_contains(w) for w in words))
    return _find(filters, limit=limit)


def keyword_query(terms: Sequence[str], *, year_from: int | None = None, limit: int = 20) -> str:
    """Find query: AND of ``CONTAINS`` filters on lower-cased titles (at most
    :data:`MAX_KEYWORD_TERMS` terms), optionally ``year >= year_from``."""
    words = [w for w in (t.casefold().strip() for t in terms) if w][:MAX_KEYWORD_TERMS]
    if not words:
        raise InvalidQuery("no keywords for dblp", details={"source": "dblp"})
    filters = []
    if year_from is not None:
        filters.append(f"?year >= {_gyear(year_from)}")
    filters.append(" && ".join(_contains(w) for w in words))
    return _find(filters, limit=limit)


def describe_query(keys: Sequence[str]) -> str:
    """Describe query for record keys (validated, so they are safe inside IRIs): title, year, venue,
    DOI, primary document page, type, and the ordered author signatures."""
    norm: list[str] = []
    for key in keys:
        nk = normalize_dblp_key(key)
        if nk is None:
            raise InvalidIdentifier(f"not a dblp key: {key!r}", details={"source": "dblp", "value": key})
        norm.append(nk)
    if not norm:
        raise InvalidQuery("no dblp records to describe", details={"source": "dblp"})
    values = " ".join(f"<{_REC_PREFIX}{k}>" for k in dict.fromkeys(norm))
    preds = " ".join(f"dblp:{p}" for p in _DESCRIBED) + " rdf:type"
    return (
        _PREFIXES + "SELECT ?p ?pred ?o ?ord WHERE {\n"
        f"  {{ VALUES ?p {{ {values} }} VALUES ?pred {{ {preds} }} ?p ?pred ?o . }}\n"
        "  UNION\n"
        f"  {{ VALUES ?p {{ {values} }} ?p dblp:hasSignature ?sig .\n"
        "    ?sig dblp:signatureOrdinal ?ord ; dblp:signatureDblpName ?o .\n"
        "    BIND(dblp:signatureDblpName AS ?pred) }\n"
        "}\n"
    )


def record_query(key: str) -> str:
    """Describe query for one record key (raises :class:`InvalidIdentifier` for malformed keys)."""
    return describe_query([key])


# --- mapping --------------------------------------------------------------------------------


def _value(binding: Mapping[str, Any], name: str) -> str | None:
    cell = binding.get(name)
    if isinstance(cell, dict) and cell.get("value") not in (None, ""):
        return str(cell["value"])
    return None


def _strip_period(title: str) -> str:
    title = title.strip()
    return title[:-1] if title.endswith(".") else title


def _year_of(text: str | None) -> int | None:
    text = text or ""
    return int(text[:4]) if text[:4].isdigit() else None


def _arxiv_of(key: str, ee: str | None) -> str | None:
    arxiv = normalize_arxiv_id(ee) if ee and "arxiv.org" in ee else None
    if arxiv is None and (m := _CORR_KEY_RE.match(key)):
        arxiv = normalize_arxiv_id(f"{m.group(1)}.{m.group(2)}")
    return arxiv


def _work(
    key: str,
    *,
    title: str,
    year: int | None,
    venue: str | None = None,
    doi: str | None = None,
    ee: str | None = None,
    type_name: str | None = None,
    authors: Sequence[str] = (),
    retrieved_at: datetime | None = None,
) -> Work:
    preprint = type_name == "Informal" or key.startswith("journals/corr/")
    return Work(
        ids=WorkIds(dblp=key, doi=doi, arxiv=_arxiv_of(key, ee)),
        title=_strip_period(title),
        authors=[Author.parse(name) for name in authors if name.strip()],
        year=year,
        years=[year] if year is not None else [],
        # dblp dates a venue's records by the venue's year; its CoRR records are preprints
        dated_years=[year] if year is not None and not preprint else [],
        venue=venue,
        type=_TYPES.get(type_name, WorkType.OTHER) if type_name else None,
        url=ee or f"{_REC_PREFIX}{key}",
        sources_seen=["dblp"],
        retrieved_at=retrieved_at or utcnow(),
    )


def works_from_sparql(data: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> list[Work]:
    """Map row-per-record results (find queries: ``p title year``, optionally ``venue doi ee type``),
    de-duplicated by record key in order of appearance. ``retrieved_at``: fetch time (default now)."""
    results = data.get("results") if isinstance(data, Mapping) else None
    bindings = results.get("bindings") if isinstance(results, dict) else None
    works: dict[str, Work] = {}
    for b in bindings or []:
        if not isinstance(b, dict):
            continue
        key = normalize_dblp_key(_value(b, "p"))
        if not key or key in works:
            continue
        type_iri = _value(b, "type") or ""
        works[key] = _work(
            key,
            title=_value(b, "title") or "",
            year=_year_of(_value(b, "year")),
            venue=_value(b, "venue"),
            doi=_value(b, "doi"),
            ee=_value(b, "ee"),
            type_name=type_iri.rsplit("#", 1)[-1] if type_iri.startswith(_SCHEMA) else None,
            retrieved_at=retrieved_at,
        )
    return list(works.values())


def works_from_description(data: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> list[Work]:
    """Map describe-query results (one row per ``?p ?pred ?o`` triple; author rows carry ``?ord``).
    ``retrieved_at``: fetch time (default now)."""
    results = data.get("results") if isinstance(data, Mapping) else None
    bindings = results.get("bindings") if isinstance(results, dict) else None
    records: dict[str, dict[str, Any]] = {}
    for b in bindings or []:
        if not isinstance(b, dict):
            continue
        key = normalize_dblp_key(_value(b, "p"))
        pred, obj = _value(b, "pred"), _value(b, "o")
        if not key or not pred or obj is None:
            continue
        rec = records.setdefault(key, {"authors": []})
        name = pred.rsplit("#", 1)[-1] if pred.startswith(_SCHEMA) else pred
        if name == "signatureDblpName":
            try:
                ordinal = int(_value(b, "ord") or 0)
            except ValueError:
                ordinal = 0
            rec["authors"].append((ordinal, obj))
        elif pred == _RDF_TYPE:
            if obj.startswith(_SCHEMA) and obj != f"{_SCHEMA}Publication":
                rec.setdefault("type", obj.rsplit("#", 1)[-1])
        else:
            rec.setdefault(name, obj)
    works: list[Work] = []
    for key, rec in records.items():
        if "title" not in rec:
            continue
        works.append(
            _work(
                key,
                title=rec["title"],
                year=_year_of(rec.get("yearOfPublication")),
                venue=rec.get("publishedIn"),
                doi=rec.get("doi"),
                ee=rec.get("primaryDocumentPage"),
                type_name=rec.get("type"),
                authors=[name for _, name in sorted(rec["authors"], key=lambda a: a[0])],
                retrieved_at=retrieved_at,
            )
        )
    return works


# --- connector ------------------------------------------------------------------------------


class DblpSource:
    """dblp over SPARQL: title lookup, keyword search (titles), record by key."""

    name = "dblp"
    schemes = frozenset({KeyScheme.DBLP})

    def __init__(
        self, http: LiteratureHttp, *, endpoint: str = DBLP_SPARQL, timeout: float = DBLP_TIMEOUT
    ) -> None:
        self.http = http
        self.endpoint = endpoint
        self.timeout = timeout

    async def _run(self, query: str) -> tuple[dict[str, Any], bool, datetime]:
        resp = await self.http.request(
            self.name,
            self.endpoint,
            params={"query": query},
            headers=_ACCEPT,
            request_timeout=self.timeout,
            retry_timeouts=False,
        )
        if resp.status == 400:
            raise InvalidQuery("dblp rejected the SPARQL query", details={"source": self.name})
        if not resp.ok:
            raise SourceUnavailable(
                f"dblp answered HTTP {resp.status}", details={"source": self.name, "status": resp.status}
            )
        data = resp.json_or_none()
        if not isinstance(data, dict):
            raise SourceUnavailable("dblp returned a non-JSON response", details={"source": self.name})
        return data, resp.from_cache, resp.fetched_at

    async def describe(self, keys: Sequence[str]) -> list[Work]:
        """Full records (authors in order, type, venue, DOI) for record keys, in the order given."""
        unique = list(dict.fromkeys(k for k in (normalize_dblp_key(k) or k for k in keys)))
        found: dict[str, Work] = {}
        for i in range(0, len(unique), MAX_DESCRIBE):
            data, _, fetched_at = await self._run(describe_query(unique[i : i + MAX_DESCRIBE]))
            found.update({w.ids.dblp or "": w for w in works_from_description(data, retrieved_at=fetched_at)})
        return [found[k] for k in unique if k in found]

    async def _find_and_describe(self, query: str, *, strict: bool = False) -> tuple[list[Work], bool]:
        data, cached, fetched_at = await self._run(query)
        basic = works_from_sparql(data, retrieved_at=fetched_at)
        if not basic:
            return [], cached
        try:
            described = {w.ids.dblp: w for w in await self.describe([w.ids.dblp or "" for w in basic])}
        except LiteratureError as exc:
            if strict:
                raise
            # search: keep the bare records (no authors) rather than nothing
            log.info("dblp describe failed (%s); returning records without details", exc.code)
            return basic, cached
        return [described.get(w.ids.dblp, w) for w in basic], cached

    async def lookup_title(
        self,
        title: str,
        *,
        year: int | None = None,
        limit: int = 10,
        terms: Sequence[str] | None = None,
    ) -> list[Work]:
        """Records whose title contains the longest plain segment of ``title`` — or, when ``terms``
        (privacy-reduced keywords) are given, every one of :func:`title_terms` — published
        ``year ± 1`` when given; fuzzy-match the result.

        Verification needs the authors, so a failing describe query raises (records without authors
        would silently disable the author check)."""
        if terms is not None:
            query = title_terms_query(terms, year=year, limit=limit)
        else:
            query = title_query(title, year=year, limit=limit)
        works, _ = await self._find_and_describe(query, strict=True)
        return works

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        """Titles containing every keyword (first :data:`MAX_KEYWORD_TERMS`), newest first."""
        terms = query.split()
        sparql = keyword_query(terms, year_from=year_from, limit=max(1, min(int(limit), 100)))
        works, cached = await self._find_and_describe(sparql)
        works.sort(key=lambda w: -(w.year or 0))
        used = [t.casefold() for t in terms][:MAX_KEYWORD_TERMS]
        sent = (
            "title contains: " + ", ".join(used) + (f"; year >= {year_from}" if year_from is not None else "")
        )
        return SourceSearch(source=self.name, works=works, query=sent, from_cache=cached)

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        if scheme is not KeyScheme.DBLP:
            return None
        works = await self.describe([value])
        return works[0] if works else None
