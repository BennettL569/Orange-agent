"""OpenAlex data of a specific venue: its source id, recent works, topic distribution and exemplars.

Plan §5.4 item 1 ("近 3 年的 OpenAlex 主题分布，再附上 5 篇示范论文的 DOI") and §5.21 ("主题分布、示范论文 DOI，
由定时任务自动生成"). Everything goes through :class:`~orange_core.literature.service.LiteratureService`, so the
HTTP cache, rate limits, the API key, ``mailto`` and the offline mode (``external_search = "off"``: cache only)
apply. Only **public venue identifiers** leave the machine — an OpenAlex source id or an ISSN, never text of the
user's research.

Shapes verified against the live API in 2026-12 (``docs/dev/api-notes/openalex-venues.md``):

* ``GET /works?filter=primary_location.source.id:S…,publication_year:2023-2025&group_by=primary_topic.id`` →
  ``meta.count`` = every work of the window, ``group_by[]`` = ``{key: "https://openalex.org/T…",
  key_display_name, count}`` (works without a primary topic are in ``meta.count`` but not listed).
* ``GET /works?filter=primary_location.source.id:S…,…&sort=cited_by_count:desc`` → ``results[]`` with ``doi``
  (``https://doi.org/…``), ``primary_topic.id``, ``cited_by_count``, ``abstract_inverted_index``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from orange_core.literature.identifiers import normalize_doi
from orange_core.literature.sources.openalex import OPENALEX_BASE
from orange_core.venues.schema import TopicDistribution, TopicShare, VenueProfile, normalize_source_id

if TYPE_CHECKING:
    from orange_core.literature.service import LiteratureService

__all__ = [
    "DISTRIBUTION_TOPICS",
    "EXEMPLAR_COUNT",
    "ExemplarPick",
    "distribution_url",
    "exemplar_filters",
    "exemplars_url",
    "pick_exemplars",
    "recent_works",
    "recent_works_filters",
    "resolve_source_id",
    "select_exemplars",
    "source_url",
    "three_year_window",
    "topic_distribution",
    "topic_distribution_from_groups",
]

log = logging.getLogger(__name__)

#: Topics kept in a generated :class:`TopicDistribution`.
DISTRIBUTION_TOPICS = 15
#: Exemplar DOIs per profile (plan §5.4 item 1: "5 篇示范论文").
EXEMPLAR_COUNT = 5
#: Works fetched to choose the exemplars from.
EXEMPLAR_POOL = 50
#: Recent works fetched as the reference set of the scope similarity (plan §5.4 item 2.1).
RECENT_WORKS = 50


def three_year_window(today: date) -> tuple[int, int]:
    """The last three *complete* calendar years before ``today`` (``2026-12-04`` → ``(2023, 2025)``)."""
    return today.year - 3, today.year - 1


def source_url(source_id: str) -> str:
    """The public OpenAlex API URL of a source (used as provenance ``source_url``)."""
    return f"{OPENALEX_BASE}/sources/{normalize_source_id(source_id)}"


def distribution_url(source_id: str, from_year: int, to_year: int) -> str:
    """The API call a topic distribution came from (provenance ``source_url``)."""
    sid = normalize_source_id(source_id)
    return (
        f"{OPENALEX_BASE}/works?filter=primary_location.source.id:{sid},publication_year:{from_year}-{to_year}"
        "&group_by=primary_topic.id"
    )


def exemplar_filters(from_year: int, to_year: int) -> dict[str, str]:
    return {
        "publication_year": f"{from_year}-{to_year}",
        "has_doi": "true",
        "is_retracted": "false",
        "is_paratext": "false",
    }


def exemplars_url(source_id: str, from_year: int, to_year: int) -> str:
    sid = normalize_source_id(source_id)
    extra = ",".join(f"{k}:{v}" for k, v in exemplar_filters(from_year, to_year).items())
    return f"{OPENALEX_BASE}/works?filter=primary_location.source.id:{sid},{extra}&sort=cited_by_count:desc"


def recent_works_filters(today: date) -> dict[str, str]:
    """Works of the last three years (to the day) with an abstract, no paratext (editorials, indexes)."""
    try:
        start = today.replace(year=today.year - 3)
    except ValueError:  # 29 February
        start = today.replace(year=today.year - 3, day=28)
    return {
        "from_publication_date": start.isoformat(),
        "to_publication_date": today.isoformat(),
        "has_abstract": "true",
        "is_paratext": "false",
    }


async def resolve_source_id(literature: LiteratureService, profile: VenueProfile) -> str | None:
    """The venue's OpenAlex source id: the profile's ``openalex_id``, else a lookup by ISSN / e-ISSN.

    Never a fuzzy name search: a wrong source would make every downstream number wrong. ``None`` when OpenAlex
    is not enabled or nothing matches. Literature errors propagate (callers decide whether to skip).
    """
    if profile.openalex_id:
        return profile.openalex_id
    if literature.source("openalex") is None:
        return None
    for issn in dict.fromkeys(x for x in (profile.issn, profile.eissn) if x):
        data, _ = await literature.venue_source(issn)
        raw = data.get("id") if isinstance(data, dict) else None
        if isinstance(raw, str):
            try:
                return normalize_source_id(raw)
            except ValueError:
                continue
    return None


def topic_distribution_from_groups(
    payload: dict[str, Any],
    *,
    source_id: str,
    from_year: int,
    to_year: int,
    today: date,
    limit: int = DISTRIBUTION_TOPICS,
) -> TopicDistribution:
    """Pure part of :func:`topic_distribution`: shares over **all** works of the window (``total``), the
    "unknown" group (no primary topic) dropped from the list, the largest ``limit`` topics kept."""
    total = int(payload.get("total") or 0)
    shares: list[TopicShare] = []
    groups = sorted(
        (g for g in payload.get("groups") or [] if isinstance(g, dict)),
        key=lambda g: (-(g.get("count") or 0), str(g.get("key_display_name") or "")),
    )
    counted = sum(int(g.get("count") or 0) for g in groups)
    total = max(total, counted)
    for group in groups:
        key = str(group.get("key") or "").strip()
        name = str(group.get("key_display_name") or "").strip()
        count = int(group.get("count") or 0)
        if (
            not key
            or not name
            or key.casefold() in ("unknown", "null")
            or name.casefold() in ("unknown", "null")
        ):
            continue
        if count <= 0 or total <= 0:
            continue
        try:
            shares.append(TopicShare(id=key, name=name, share=round(count / total, 4), count=count))
        except ValueError:
            continue
        if len(shares) >= limit:
            break
    # Rounding may push the sum a hair over 1 when one topic holds everything.
    while shares and sum(s.share for s in shares) > 1:
        top = shares[0]
        shares[0] = top.model_copy(update={"share": round(top.share - 0.0001, 4)})
    return TopicDistribution(
        source=source_id, from_year=from_year, to_year=to_year, works=total, topics=shares, retrieved_at=today
    )


async def topic_distribution(
    literature: LiteratureService, source_id: str, today: date
) -> TopicDistribution | None:
    """The venue's OpenAlex topic distribution over the last three complete years (one list call, 1 credit).
    ``None`` when OpenAlex is not enabled."""
    from_year, to_year = three_year_window(today)
    payload = await literature.source_topic_groups(source_id, from_year, to_year)
    if payload is None:
        return None
    return topic_distribution_from_groups(
        payload, source_id=source_id, from_year=from_year, to_year=to_year, today=today
    )


@dataclass(frozen=True)
class ExemplarPick:
    doi: str
    topic: str | None
    cited_by: int


def select_exemplars(
    rows: list[dict[str, Any]], distribution: TopicDistribution | None, n: int = EXEMPLAR_COUNT
) -> list[str]:
    """Pure part of :func:`pick_exemplars`: first the most-cited work of each top topic (in the order of the
    distribution), then the most-cited remaining works. DOIs only, lower-case, no duplicates."""
    picks: list[ExemplarPick] = []
    for row in rows:
        doi = normalize_doi(row.get("doi")) if isinstance(row.get("doi"), str) else None
        if not doi:
            continue
        if row.get("is_retracted") is True or row.get("is_paratext") is True:
            continue
        topic = row.get("primary_topic") if isinstance(row.get("primary_topic"), dict) else {}
        tid = str(topic.get("id") or "").rsplit("/", 1)[-1].upper() or None
        cited = row.get("cited_by_count") if isinstance(row.get("cited_by_count"), int) else 0
        picks.append(ExemplarPick(doi=doi, topic=tid, cited_by=cited))
    picks.sort(key=lambda p: (-p.cited_by, p.doi))
    chosen: list[str] = []
    for share in distribution.topics if distribution is not None else []:
        if len(chosen) >= n:
            break
        hit = next((p.doi for p in picks if p.topic and p.topic == share.id and p.doi not in chosen), None)
        if hit:
            chosen.append(hit)
    for pick in picks:
        if len(chosen) >= n:
            break
        if pick.doi not in chosen:
            chosen.append(pick.doi)
    return chosen[: max(0, n)]


async def pick_exemplars(
    literature: LiteratureService,
    source_id: str,
    distribution: TopicDistribution | None,
    today: date,
    n: int = EXEMPLAR_COUNT,
) -> list[str]:
    """Exemplar DOIs: from the 50 most-cited works of the window (DOI, not retracted, not paratext), the
    most-cited one of each top topic, then by citations (one list call, 1 credit)."""
    if distribution is not None:
        from_year, to_year = distribution.from_year, distribution.to_year
    else:
        from_year, to_year = three_year_window(today)
    rows = await literature.source_works(
        source_id,
        filters=exemplar_filters(from_year, to_year),
        limit=EXEMPLAR_POOL,
        sort="cited_by_count:desc",
    )
    return select_exemplars(rows, distribution, n)


async def recent_works(
    literature: LiteratureService, source_id: str, today: date, limit: int = RECENT_WORKS
) -> list[dict[str, Any]]:
    """The venue's recently published works with abstracts (last three years to the day, most cited first;
    one list call, 1 credit): the reference set of the scope similarity (plan §5.4 item 2.1)."""
    return await literature.source_works(
        source_id, filters=recent_works_filters(today), limit=limit, sort="cited_by_count:desc"
    )
