"""Venue facts from OpenAlex (plan D9: "OpenAlex 期刊/来源数据 CC0"): publisher, ISSNs, open-access
status, DOAJ membership, APC, size and citation counts, topics — looked up at run time by ISSN or name.

Only the venue's name or ISSN is sent (never anything about the user's research) through the shared
literature HTTP layer (cache, rate limits, User-Agent, the user's OpenAlex key). A project with
``[literature] external_search = "off"`` reads the cache only; demo mode never touches the network.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

__all__ = ["VenueFacts", "facts_from_openalex", "lookup_venue_facts"]

FACTS_LICENSE = "CC0-1.0 (OpenAlex)"


class VenueFacts(BaseModel):
    """What OpenAlex knows about a venue (its *source* record)."""

    openalex_id: str
    display_name: str
    issn_l: str | None = None
    issns: list[str] = Field(default_factory=list)
    publisher: str | None = None
    type: str | None = None
    is_oa: bool | None = None
    is_in_doaj: bool | None = None
    apc_usd: int | None = None
    works_count: int | None = None
    cited_by_count: int | None = None
    h_index: int | None = None
    homepage_url: str | None = None
    topics: list[str] = Field(default_factory=list)
    retrieved_at: datetime | None = None
    license: str = FACTS_LICENSE
    source_url: str | None = None


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def facts_from_openalex(data: dict[str, Any], *, retrieved_at: datetime | None = None) -> VenueFacts | None:
    """:class:`VenueFacts` of an OpenAlex source record (``None`` without id / name)."""
    oid = str(data.get("id") or "").strip()
    name = str(data.get("display_name") or "").strip()
    if not oid or not name:
        return None
    stats = data.get("summary_stats") if isinstance(data.get("summary_stats"), dict) else {}
    topics = [
        str(t.get("display_name"))
        for t in data.get("topics") or []
        if isinstance(t, dict) and t.get("display_name")
    ][:10]
    short = oid.rsplit("/", 1)[-1]
    return VenueFacts(
        openalex_id=short,
        display_name=name,
        issn_l=data.get("issn_l") or None,
        issns=[str(x) for x in data.get("issn") or [] if x],
        publisher=data.get("host_organization_name") or None,
        type=data.get("type") or None,
        is_oa=data.get("is_oa") if isinstance(data.get("is_oa"), bool) else None,
        is_in_doaj=data.get("is_in_doaj") if isinstance(data.get("is_in_doaj"), bool) else None,
        apc_usd=_int(data.get("apc_usd")),
        works_count=_int(data.get("works_count")),
        cited_by_count=_int(data.get("cited_by_count")),
        h_index=_int(stats.get("h_index")),
        homepage_url=data.get("homepage_url") or None,
        topics=topics,
        retrieved_at=retrieved_at,
        source_url=f"https://openalex.org/{short}",
    )


async def lookup_venue_facts(service: Any, query: str) -> VenueFacts | None:
    """Facts for ``query`` (ISSN or name) through a
    :class:`~orange_core.literature.service.LiteratureService`. Literature errors propagate
    (``OfflineCacheMiss`` when the network is off and the answer is not cached)."""
    data, fetched_at = await service.venue_source(query)
    if not data:
        return None
    return facts_from_openalex(data, retrieved_at=fetched_at)
