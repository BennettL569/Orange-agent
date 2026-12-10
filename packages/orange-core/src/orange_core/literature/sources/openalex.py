"""OpenAlex connector (``https://api.openalex.org``; CC0 data, credit-metered API).

Costs (verified 2026-11-27): keyword or semantic search 10 credits, list/filter 1, singleton GET 0.
Keyless budget is 1000 credits/day shared per IP; a free key gives 10,000. An invalid key yields 401
and never falls back to keyless. The key is sent as ``Authorization: Bearer`` (never in the URL).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

from orange_core.clock import utcnow
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.http import HttpResponse, LiteratureHttp
from orange_core.literature.identifiers import (
    KeyScheme,
    arxiv_doi,
    normalize_arxiv_id,
    normalize_openalex_id,
)
from orange_core.literature.model import Author, Work, WorkIds, WorkType, reconstruct_abstract
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.terms import PROFILE_FIELD, AbstractProfile

__all__ = [
    "OPENALEX_BASE",
    "SEMANTIC_FILTERS",
    "OpenAlexSource",
    "any_terms_query",
    "work_from_openalex",
]

OPENALEX_BASE = "https://api.openalex.org"
SELECT_FIELDS = (
    "id,doi,ids,title,display_name,publication_year,type,authorships,primary_location,best_oa_location,"
    "locations,open_access,cited_by_count,abstract_inverted_index,primary_topic,topics,is_retracted,is_pulled"
)
#: Fields of a venue (*source*) record.
VENUE_SOURCE_FIELDS = (
    "id,display_name,issn_l,issn,type,host_organization_name,is_oa,is_in_doaj,apc_usd,"
    "works_count,cited_by_count,summary_stats,homepage_url,topics"
)
SEARCH_COST = 10
LIST_COST = 1
#: Fields of a citation lookup (:meth:`OpenAlexSource.references`): ids only, no abstract.
REFERENCE_FIELDS = "id,doi,ids,referenced_works"
#: OpenAlex accepts at most this many values in one ``|`` (OR) filter.
MAX_OR_VALUES = 100
#: The only filters accepted together with ``search.semantic`` (others give HTTP 400).
SEMANTIC_FILTERS = frozenset(
    {
        "author.id",
        "authorships.author.id",
        "authorships.institutions.id",
        "authorships.institutions.lineage",
        "funders.id",
        "has_abstract",
        "has_fulltext",
        "institution.id",
        "institutions.id",
        "is_oa",
        "is_retracted",
        "language",
        "open_access.is_oa",
        "primary_location.license",
        "primary_location.source.id",
        "publication_year",
        "type",
    }
)
SearchField = Literal["title_and_abstract", "title", "fulltext"]
_SEARCH_PARAM: dict[str, str] = {
    "title_and_abstract": "search.title_and_abstract",
    "title": "search.title",
    "fulltext": "search",
}
_TYPES: dict[str, WorkType] = {
    "preprint": WorkType.PREPRINT,
    "posted-content": WorkType.PREPRINT,
    "conference-paper": WorkType.CONFERENCE_PAPER,
    "proceedings-article": WorkType.CONFERENCE_PAPER,
    "journal-article": WorkType.JOURNAL_ARTICLE,
    "book": WorkType.BOOK,
    "book-chapter": WorkType.BOOK_CHAPTER,
    "dissertation": WorkType.DISSERTATION,
    "dataset": WorkType.DATASET,
    "report": WorkType.REPORT,
    "review": WorkType.REVIEW,
}


def _source_of(location: Any) -> dict[str, Any]:
    if isinstance(location, dict) and isinstance(location.get("source"), dict):
        return location["source"]
    return {}


def _work_type(raw: str | None, primary: Any) -> WorkType | None:
    if raw is None:
        return None
    if raw == "article":
        source_type = _source_of(primary).get("type")
        if source_type == "conference":
            return WorkType.CONFERENCE_PAPER
        if source_type == "repository":
            return WorkType.PREPRINT
        return WorkType.JOURNAL_ARTICLE
    return _TYPES.get(raw, WorkType.OTHER)


def _oa_pdf(record: dict[str, Any], arxiv: str | None) -> str | None:
    """``best_oa_location.pdf_url`` is often null although another open-access location has a PDF:
    scan the OA locations, then fall back to the arXiv PDF. PDFs of closed locations (paywalled
    publisher copies) are never reported as open access."""
    best = record.get("best_oa_location")
    if isinstance(best, dict) and best.get("pdf_url"):
        return best["pdf_url"]
    locations: list[Any] = [record.get("primary_location"), *(record.get("locations") or [])]
    for loc in locations:
        if isinstance(loc, dict) and loc.get("is_oa") is True and loc.get("pdf_url"):
            return loc["pdf_url"]
    return f"https://arxiv.org/pdf/{arxiv}" if arxiv else None


def _topics(record: dict[str, Any]) -> list[str]:
    names: list[str] = []
    primary = record.get("primary_topic")
    for topic in [primary, *(record.get("topics") or [])]:
        if isinstance(topic, dict) and topic.get("display_name"):
            names.append(topic["display_name"])
    return list(dict.fromkeys(names))


def work_from_openalex(record: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    """Map one OpenAlex work object to :class:`Work` (``None`` if it carries no usable identifier).

    ``retrieved_at``: when the response was fetched (``HttpResponse.fetched_at``; cached responses keep
    their original time); defaults to now."""
    rec = dict(record)
    ids_raw = rec.get("ids") if isinstance(rec.get("ids"), dict) else {}
    arxiv = normalize_arxiv_id(ids_raw.get("arxiv")) if ids_raw.get("arxiv") else None
    ids = WorkIds(
        doi=rec.get("doi") or ids_raw.get("doi"),
        arxiv=arxiv,
        openalex=rec.get("id") or ids_raw.get("openalex"),
    )
    if ids.key() is None:
        return None
    authors = []
    for authorship in rec.get("authorships") or []:
        if not isinstance(authorship, dict):
            continue
        author = authorship.get("author") if isinstance(authorship.get("author"), dict) else {}
        name = author.get("display_name") or authorship.get("raw_author_name")
        if name:
            authors.append(Author.parse(name, orcid=author.get("orcid")))
    primary = rec.get("primary_location")
    source = _source_of(primary)
    venue = source.get("display_name") or (
        primary.get("raw_source_name") if isinstance(primary, dict) else None
    )
    landing = primary.get("landing_page_url") if isinstance(primary, dict) else None
    flags = [rec[k] for k in ("is_retracted", "is_pulled") if isinstance(rec.get(k), bool)]
    year = rec.get("publication_year") if isinstance(rec.get("publication_year"), int) else None
    retracted = None if not flags else any(flags)
    return Work(
        ids=ids,
        title=rec.get("title") or rec.get("display_name") or "",
        authors=authors,
        year=year,
        years=[year] if year is not None else [],
        venue=venue,
        type=_work_type(rec.get("type"), primary),
        abstract=reconstruct_abstract(rec.get("abstract_inverted_index")),
        abstract_profile=AbstractProfile.from_payload(rec.get(PROFILE_FIELD)),
        cited_by=rec.get("cited_by_count") if isinstance(rec.get("cited_by_count"), int) else None,
        url=landing or (f"https://doi.org/{ids.doi}" if ids.doi else rec.get("id")),
        oa_pdf_url=_oa_pdf(rec, ids.arxiv),
        topics=_topics(rec),
        retracted=retracted,
        sources_seen=["openalex"],
        retrieved_at=retrieved_at or utcnow(),
    )


def any_terms_query(terms: Sequence[str]) -> str:
    """``t1 OR t2 OR "t-3"`` (OpenAlex boolean search: upper-case operators, quoted phrases)."""
    out: list[str] = []
    for raw in terms:
        term = raw.replace('"', " ").strip()
        if not term or term.upper() in ("AND", "OR", "NOT"):
            continue
        out.append(f'"{term}"' if not term.isalnum() else term)
    return " OR ".join(dict.fromkeys(out))


def _filter_string(filters: Mapping[str, str | int | bool] | None, year_from: int | None) -> str | None:
    parts = []
    for key, value in (filters or {}).items():
        text = str(value).lower() if isinstance(value, bool) else str(value)
        parts.append(f"{key}:{text}")
    if year_from is not None:
        parts.append(f"publication_year:>{int(year_from) - 1}")
    return ",".join(parts) or None


class OpenAlexSource:
    """OpenAlex works: keyword search, semantic search, singleton lookups (free) and DOI batches."""

    name = "openalex"
    schemes = frozenset({KeyScheme.DOI, KeyScheme.ARXIV, KeyScheme.OPENALEX})

    def __init__(
        self, http: LiteratureHttp, *, api_key: str | None = None, base_url: str = OPENALEX_BASE
    ) -> None:
        self.http = http
        self._api_key = api_key or None
        self.base_url = base_url.rstrip("/")

    @property
    def has_key(self) -> bool:
        return self._api_key is not None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

    def _works(self, data: Any, resp: HttpResponse) -> list[Work]:
        results = data.get("results") if isinstance(data, dict) else None
        works = [
            work_from_openalex(r, retrieved_at=resp.fetched_at) for r in results or [] if isinstance(r, dict)
        ]
        return [w for w in works if w is not None]

    async def search(
        self,
        query: str,
        *,
        limit: int = 20,
        year_from: int | None = None,
        filters: Mapping[str, str | int | bool] | None = None,
        field: SearchField = "title_and_abstract",
        sort: str | None = None,
    ) -> SourceSearch:
        """Keyword search (10 credits). Uses ``search.title_and_abstract`` by default and falls back to
        the full-text ``search`` parameter if the scoped parameter is rejected (HTTP 400)."""
        if not query.strip():
            raise InvalidQuery("empty OpenAlex query", details={"source": self.name})
        filt = _filter_string(filters, year_from)
        param = _SEARCH_PARAM[field]
        resp = await self._search_request(param, query, limit, filt, sort)
        if resp.status == 400 and param != "search":
            param = "search"
            resp = await self._search_request(param, query, limit, filt, sort)
        if resp.status == 400:
            body = resp.json_or_none() or {}
            raise InvalidQuery(
                f"OpenAlex rejected the query: {body.get('message') or body.get('error') or resp.text[:200]}",
                details={"source": self.name},
            )
        data = resp.json_body(self.name)
        sent = f"{param}={query}" + (f"&filter={filt}" if filt else "")
        meta = data.get("meta") if isinstance(data, dict) else None
        return SourceSearch(
            source=self.name,
            works=self._works(data, resp),
            query=sent,
            total=meta.get("count") if isinstance(meta, dict) else None,
            from_cache=resp.from_cache,
        )

    async def search_any(
        self, terms: Sequence[str], *, limit: int = 20, year_from: int | None = None
    ) -> SourceSearch:
        """Works containing any of ``terms`` in title or abstract, by OpenAlex relevance (BM25: works
        sharing more, and rarer, terms first). One boolean ``OR`` query (10 credits, like any search);
        a hyphenated term is sent as a phrase."""
        query = any_terms_query(terms)
        if not query:
            raise InvalidQuery("empty OpenAlex query", details={"source": self.name})
        return await self.search(query, limit=limit, year_from=year_from)

    async def _search_request(
        self, param: str, query: str, limit: int, filt: str | None, sort: str | None
    ) -> Any:
        params: dict[str, Any] = {
            param: query,
            "per_page": max(1, min(int(limit), 100)),
            "select": SELECT_FIELDS,
        }
        if filt:
            params["filter"] = filt
        if sort:
            params["sort"] = sort
        return await self.http.request(
            self.name,
            f"{self.base_url}/works",
            params=params,
            headers=self._headers(),
            bucket="openalex_search",
            expected_credits=SEARCH_COST,
        )

    async def semantic_search(
        self,
        text: str,
        *,
        limit: int = 20,
        year_from: int | None = None,
        filters: Mapping[str, str | int | bool] | None = None,
    ) -> SourceSearch:
        """``search.semantic`` (10 credits, ≤ 50 results, 1 req/s, restricted filter set)."""
        if not text.strip():
            raise InvalidQuery("empty OpenAlex semantic query", details={"source": self.name})
        bad = sorted(set(filters or {}) - SEMANTIC_FILTERS)
        if bad:
            raise InvalidQuery(
                f"filters not supported with semantic search: {', '.join(bad)}",
                details={"source": self.name, "filters": bad},
            )
        filt = _filter_string(filters, year_from)
        params: dict[str, Any] = {
            "search.semantic": text[:2000],
            "per_page": max(1, min(int(limit), 50)),
            "select": SELECT_FIELDS,
        }
        if filt:
            params["filter"] = filt
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/works",
            params=params,
            headers=self._headers(),
            bucket="openalex_semantic",
            expected_credits=SEARCH_COST,
        )
        if resp.status == 400:
            body = resp.json_or_none() or {}
            raise InvalidQuery(
                f"OpenAlex rejected the semantic query: {body.get('message', '')}",
                details={"source": self.name},
            )
        data = resp.json_body(self.name)
        meta = data.get("meta") if isinstance(data, dict) else None
        return SourceSearch(
            source=self.name,
            works=self._works(data, resp),
            query=f"search.semantic={text[:2000]}" + (f"&filter={filt}" if filt else ""),
            total=meta.get("count") if isinstance(meta, dict) else None,
            from_cache=resp.from_cache,
        )

    async def get(self, scheme: KeyScheme, value: str, *, max_age: timedelta | None = None) -> Work | None:
        """Free singleton lookup by DOI, arXiv id (via its DataCite DOI) or ``W`` id; 404 → ``None``.
        ``max_age``: use a cached answer only when it is at most that old (``timedelta(0)``: ask again)."""
        if scheme is KeyScheme.DOI:
            path = "doi:" + quote(value, safe="/:;()._-")
        elif scheme is KeyScheme.ARXIV:
            path = "doi:" + quote(arxiv_doi(value), safe="/:;()._-")
        elif scheme is KeyScheme.OPENALEX:
            path = value
        else:
            return None
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/works/{path}",
            params={"select": SELECT_FIELDS},
            headers=self._headers(),
            max_age=max_age,
        )
        if resp.status in (400, 404):
            return None
        data = resp.json_body(self.name)
        return work_from_openalex(data, retrieved_at=resp.fetched_at) if isinstance(data, dict) else None

    # --- venues (plan D9: OpenAlex source data, CC0) -------------------------------------------
    async def venue_source(self, query: str) -> tuple[dict[str, Any] | None, HttpResponse | None]:
        """The OpenAlex *source* (journal / conference) for an OpenAlex source id (``/sources/S…``), an ISSN
        (``/sources/issn:<issn>``) or a name (``/sources?search=<name>``, best match). Only the venue id,
        name or ISSN is sent. ``(None, resp)`` when nothing matches."""
        from orange_core.venues.schema import normalize_issn, normalize_source_id

        query = (query or "").strip()
        if not query:
            return None, None
        issn = normalize_issn(query)
        select = VENUE_SOURCE_FIELDS
        try:
            path: str | None = normalize_source_id(query)
        except ValueError:
            path = f"issn:{issn}" if issn is not None else None
        if path is not None:
            resp = await self.http.request(
                self.name,
                f"{self.base_url}/sources/{path}",
                params={"select": select},
                headers=self._headers(),
            )
            if resp.status in (400, 404):
                return None, resp
            data = resp.json_body(self.name)
            return (data if isinstance(data, dict) else None), resp
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/sources",
            params={"search": query[:200], "per_page": 5, "select": select},
            headers=self._headers(),
        )
        if resp.status in (400, 404):
            return None, resp
        data = resp.json_body(self.name)
        results = data.get("results") if isinstance(data, dict) else None
        first = next((r for r in results or [] if isinstance(r, dict)), None)
        return first, resp

    async def venue_candidates(self, name: str, limit: int = 10) -> list[dict[str, Any]]:
        """Every OpenAlex source a name search returns (best match first, at most ``limit``): for an author
        who must choose one (``orange-venue-builder``). Only the name is sent."""
        query = (name or "").strip()
        if not query:
            return []
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/sources",
            params={"search": query[:200], "per_page": max(1, min(int(limit), 25)), "select": VENUE_SOURCE_FIELDS},
            headers=self._headers(),
        )
        if resp.status in (400, 404):
            return []
        data = resp.json_body(self.name)
        results = data.get("results") if isinstance(data, dict) else None
        return [r for r in results or [] if isinstance(r, dict)]

    async def source_works(
        self,
        source_id: str,
        *,
        filters: Mapping[str, str | int | bool] | None = None,
        limit: int = 50,
        sort: str | None = "cited_by_count:desc",
    ) -> list[dict[str, Any]]:
        """Raw work records published in one OpenAlex *source* (``primary_location.source.id``), plus
        ``filters``, in ``sort`` order — one list call (1 credit, at most 100 works). Only the public
        source id (and the filter values) leave the machine. Used for a venue's recent works (scope
        similarity) and exemplars (plan §5.4 item 1)."""
        from orange_core.venues.schema import normalize_source_id

        filt = _filter_string(
            {"primary_location.source.id": normalize_source_id(source_id), **(filters or {})}, None
        )
        resp = await self._list_request(filt or "", limit, sort=sort)
        data = resp.json_body(self.name)
        results = data.get("results") if isinstance(data, dict) else None
        return [r for r in results or [] if isinstance(r, dict)][: max(0, int(limit))]

    async def source_topic_groups(self, source_id: str, from_year: int, to_year: int) -> dict[str, Any]:
        """Primary-topic counts of the works one source published in ``from_year``–``to_year``: one
        ``group_by=primary_topic.id`` list call (1 credit). Returns ``{"total": <works of the window>,
        "groups": [{"key", "key_display_name", "count"}, ...]}``; ``total`` is ``meta.count``, so works
        without a primary topic count in it but are not listed (verified 2026-12, see
        ``docs/dev/api-notes/openalex-venues.md``)."""
        from orange_core.venues.schema import normalize_source_id

        sid = normalize_source_id(source_id)
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/works",
            params={
                "filter": f"primary_location.source.id:{sid},publication_year:{int(from_year)}-{int(to_year)}",
                "group_by": "primary_topic.id",
            },
            headers=self._headers(),
            expected_credits=LIST_COST,
        )
        if resp.status == 400:
            body = resp.json_or_none() or {}
            raise InvalidQuery(
                f"OpenAlex rejected the group_by request: {body.get('message') or resp.text[:200]}",
                details={"source": self.name},
            )
        data = resp.json_body(self.name)
        meta = data.get("meta") if isinstance(data, dict) else None
        groups = data.get("group_by") if isinstance(data, dict) else None
        total = meta.get("count") if isinstance(meta, dict) else None
        return {
            "total": int(total) if isinstance(total, int) else 0,
            "groups": [g for g in groups or [] if isinstance(g, dict)],
        }

    # --- citation graph (identifiers only; plan §5.8: public ids may leave the machine) ----------
    async def references(self, scheme: KeyScheme, value: str) -> tuple[str | None, list[str]]:
        """``(OpenAlex id, ids of the works it cites)`` of one work — a free singleton lookup by DOI,
        arXiv id or ``W`` id (``(None, [])`` when OpenAlex does not know it)."""
        if scheme is KeyScheme.DOI:
            path = "doi:" + quote(value, safe="/:;()._-")
        elif scheme is KeyScheme.ARXIV:
            path = "doi:" + quote(arxiv_doi(value), safe="/:;()._-")
        elif scheme is KeyScheme.OPENALEX:
            path = value
        else:
            return None, []
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/works/{path}",
            params={"select": REFERENCE_FIELDS},
            headers=self._headers(),
        )
        if resp.status in (400, 404):
            return None, []
        data = resp.json_body(self.name)
        if not isinstance(data, dict):
            return None, []
        own = normalize_openalex_id(data.get("id"))
        cited = [w for w in (normalize_openalex_id(r) for r in data.get("referenced_works") or []) if w]
        return own, list(dict.fromkeys(cited))

    async def works_by_ids(self, ids: Sequence[str], *, limit: int = MAX_OR_VALUES) -> SourceSearch:
        """The records of OpenAlex ``W`` ids (one list call, 1 credit; at most :data:`MAX_OR_VALUES`),
        in the order of ``ids``."""
        wanted = [w for w in dict.fromkeys(normalize_openalex_id(i) for i in ids) if w][
            : max(1, min(int(limit), MAX_OR_VALUES))
        ]
        if not wanted:
            raise InvalidQuery("no OpenAlex work ids", details={"source": self.name})
        filt = "openalex:" + "|".join(wanted)
        resp = await self._list_request(filt, len(wanted), sort=None)
        works = self._works(resp.json_body(self.name), resp)
        order = {w: i for i, w in enumerate(wanted)}
        works.sort(key=lambda w: order.get(w.ids.openalex or "", len(order)))
        return SourceSearch(source=self.name, works=works, query=f"filter={filt}", from_cache=resp.from_cache)

    async def citing_all(self, ids: Sequence[str], *, limit: int = 25) -> SourceSearch:
        """Works that cite **every** one of ``ids`` (``cites:W1,cites:W2``), most cited first — one list
        call, 1 credit."""
        wanted = [w for w in dict.fromkeys(normalize_openalex_id(i) for i in ids) if w]
        if not wanted:
            raise InvalidQuery("no OpenAlex work ids", details={"source": self.name})
        filt = ",".join(f"cites:{w}" for w in wanted)
        resp = await self._list_request(filt, limit, sort="cited_by_count:desc")
        works = self._works(resp.json_body(self.name), resp)
        return SourceSearch(
            source=self.name,
            works=works,
            query=f"filter={filt}&sort=cited_by_count:desc",
            from_cache=resp.from_cache,
        )

    async def _list_request(self, filt: str, limit: int, *, sort: str | None) -> HttpResponse:
        params: dict[str, Any] = {
            "filter": filt,
            "per_page": max(1, min(int(limit), 100)),
            "select": SELECT_FIELDS,
        }
        if sort:
            params["sort"] = sort
        resp = await self.http.request(
            self.name,
            f"{self.base_url}/works",
            params=params,
            headers=self._headers(),
            expected_credits=LIST_COST,
        )
        if resp.status == 400:
            body = resp.json_or_none() or {}
            raise InvalidQuery(
                f"OpenAlex rejected the list request: {body.get('message') or resp.text[:200]}",
                details={"source": self.name},
            )
        return resp

    async def get_many_by_doi(self, dois: Sequence[str] | Iterable[str]) -> list[Work]:
        """Batch lookup (1 credit per 100 DOIs, a list call) — cheaper than many singletons only in
        requests, not credits (singletons are free)."""
        unique = list(dict.fromkeys(d for d in dois if d))
        out: list[Work] = []
        for i in range(0, len(unique), 100):
            chunk = unique[i : i + 100]
            resp = await self.http.request(
                self.name,
                f"{self.base_url}/works",
                params={"filter": "doi:" + "|".join(chunk), "per_page": 100, "select": SELECT_FIELDS},
                headers=self._headers(),
                expected_credits=LIST_COST,
            )
            if resp.status == 400:
                raise InvalidQuery("OpenAlex rejected the DOI batch", details={"source": self.name})
            out.extend(self._works(resp.json_body(self.name), resp))
        return out
