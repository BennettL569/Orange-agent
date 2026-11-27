"""Query helpers for the explore pipeline (plan §5.5): build a small set of literature queries from an
idea card, and collect cheap novelty candidates (the union of the top results of every query).

The pipeline calls these inside ``ctx.step`` (HTTP is a side effect); results are Pydantic models, so
``model_dump(mode="json")`` makes them step-serialisable.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from orange_core.literature.errors import InvalidQuery, LiteratureError, PrivacyRestricted
from orange_core.literature.keywords import extract_keywords, normalize_query
from orange_core.literature.matching import group_duplicates
from orange_core.literature.model import Work, merge_works

if TYPE_CHECKING:
    from orange_core.literature.service import LiteratureService

__all__ = ["NoveltyCandidates", "QuerySet", "build_queries", "cheap_novelty_candidates", "normalize_query"]


class QuerySet(BaseModel):
    """Ordered, de-duplicated keyword queries (most specific first)."""

    queries: list[str] = Field(default_factory=list)

    def __iter__(self) -> Iterator[str]:  # type: ignore[override]
        return iter(self.queries)

    def __len__(self) -> int:
        return len(self.queries)


def _signature(query: str) -> frozenset[str]:
    return frozenset(query.casefold().split())


def build_queries(
    *,
    title: str | None = None,
    keywords: Sequence[str] = (),
    problem: str | None = None,
    method: str | None = None,
    extra: Sequence[str] = (),
    max_queries: int = 4,
    max_terms: int = 8,
) -> QuerySet:
    """Keyword queries for an idea: from its title, its explicit keywords, problem + method, and any
    extra phrases. Every query is reduced to at most ``max_terms`` content words (the same reduction
    as the ``keywords_only`` privacy mode), normalised, and de-duplicated by word set (word order and
    case ignored). Queries that are subsets of an earlier query are kept only if they are shorter by
    at least two words (a broader query finds different neighbours)."""
    raw: list[str] = []
    if title:
        raw.append(title)
    kws = [normalize_query(k) for k in keywords if k and normalize_query(k)]
    if kws:
        raw.append(" ".join(kws))
    if problem or method:
        raw.append(" ".join(p for p in (problem, method) if p))
    raw.extend(e for e in extra if e)
    out: list[str] = []
    signatures: list[frozenset[str]] = []
    for text in raw:
        query = " ".join(extract_keywords(normalize_query(text, max_chars=2000), max_terms=max_terms))
        if not query:
            continue
        sig = _signature(query)
        if any(sig == s for s in signatures):
            continue
        if any(sig < s and len(s) - len(sig) < 2 for s in signatures):
            continue
        out.append(query)
        signatures.append(sig)
        if len(out) >= max_queries:
            break
    return QuerySet(queries=out)


class NoveltyCandidates(BaseModel):
    """Union of the top results of a :class:`QuerySet` (closest existing works first)."""

    works: list[Work] = Field(default_factory=list)
    hits: dict[str, list[str]] = Field(default_factory=dict)
    """Work key → the queries whose results contained it."""
    outgoing_queries: list[str] = Field(default_factory=list)
    """Exactly what was sent (after the privacy reduction), one per query that left the machine —
    including queries whose services all failed afterwards — for the provenance log."""
    errors: dict[str, str] = Field(default_factory=dict)
    """Query → error code for queries that failed completely."""


async def cheap_novelty_candidates(
    service: LiteratureService,
    query_set: QuerySet | Sequence[str],
    *,
    per_query: int = 10,
    limit: int = 30,
    sources: Sequence[str] | None = None,
    year_from: int | None = None,
) -> NoveltyCandidates:
    """Run every query (``per_query`` results each), merge duplicates across queries, and rank works by
    how many queries found them, then by their best rank. A failing query is recorded in ``errors``
    and does not stop the others."""
    queries = list(query_set.queries if isinstance(query_set, QuerySet) else query_set)
    collected: list[Work] = []
    found_by: list[str] = []
    best_rank: list[int] = []
    result = NoveltyCandidates()
    for query in queries:
        try:
            res = await service.search(query, limit=per_query, sources=sources, year_from=year_from)
        except (InvalidQuery, PrivacyRestricted) as exc:  # refused before anything was sent
            result.errors[query] = exc.code
            continue
        except LiteratureError as exc:  # every source failed — after the query was sent
            result.errors[query] = exc.code
            sent = exc.details.get("outgoing_query") or service.outgoing_query(query)
            if sent:
                result.outgoing_queries.append(str(sent))
            continue
        result.outgoing_queries.append(res.outgoing_query)
        for rank, work in enumerate(res.works):
            collected.append(work)
            found_by.append(query)
            best_rank.append(rank)
    ranked: list[tuple[int, int, int, Work, list[str]]] = []
    for order, group in enumerate(group_duplicates(collected)):
        work = merge_works([collected[i] for i in group])
        queries_hit = list(dict.fromkeys(found_by[i] for i in group))
        ranked.append((-len(queries_hit), min(best_rank[i] for i in group), order, work, queries_hit))
    ranked.sort(key=lambda r: (r[0], r[1], r[2]))
    for _, _, _, work, queries_hit in ranked[: max(0, limit)]:
        result.works.append(work)
        result.hits[work.key] = queries_hit
    return result
