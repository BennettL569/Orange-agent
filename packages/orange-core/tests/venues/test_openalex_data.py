"""Auto-generated venue fields (plan §5.4 item 1, §5.21): OpenAlex source id, topic distribution, exemplars."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from orange_core.venues.assess import scope_topics_text
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.openalex_data import (
    pick_exemplars,
    recent_works_filters,
    resolve_source_id,
    select_exemplars,
    three_year_window,
    topic_distribution,
    topic_distribution_from_groups,
)
from orange_core.venues.schema import TopicDistribution, TopicShare, VenueProfile, normalize_source_id
from pydantic import ValidationError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
TODAY = date(2026, 12, 4)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeLit:
    """The few LiteratureService calls the venue data uses (no HTTP)."""

    def __init__(self, *, enabled: bool = True, source: dict[str, Any] | None = None) -> None:
        self.enabled = enabled
        self.source_record = source
        self.calls: list[tuple[str, Any]] = []
        groups = _fixture("openalex.works.group_by_primary_topic.jcp.json")
        self.groups = {"total": groups["meta"]["count"], "groups": groups["group_by"]}
        self.rows = _fixture("openalex.works.source_most_cited.jcp.json")["results"]

    def source(self, name: str) -> object | None:
        return object() if self.enabled else None

    async def venue_source(self, query: str) -> tuple[dict[str, Any] | None, None]:
        self.calls.append(("venue_source", query))
        return self.source_record, None

    async def source_topic_groups(self, sid: str, start: int, end: int) -> dict[str, Any] | None:
        self.calls.append(("groups", (sid, start, end)))
        return self.groups if self.enabled else None

    async def source_works(
        self, sid: str, *, filters: Any = None, limit: int = 50, sort: Any = None
    ) -> list[dict[str, Any]]:
        self.calls.append(("works", (sid, dict(filters or {}), limit, sort)))
        return list(self.rows)


def _jcp() -> VenueProfile:
    """The built-in JCP profile without its auto-generated fields (as before its first refresh)."""
    jcp = VenueRegistry().get("venue/jcp")
    auto = ("openalex_id", "scope.topic_distribution", "exemplars")
    return jcp.model_copy(
        update={
            "openalex_id": None,
            "exemplars": [],
            "scope": jcp.scope.model_copy(update={"topic_distribution": None}),
            "field_provenance": {k: v for k, v in jcp.field_provenance.items() if k not in auto},
        }
    )


def test_source_id_normalisation() -> None:
    assert normalize_source_id("https://openalex.org/S148709879") == "S148709879"
    assert normalize_source_id("openalex:s1") == "S1"
    for bad in ("W123", "https://example.org/S1", "S", ""):
        with pytest.raises(ValueError):
            normalize_source_id(bad)
    data = _jcp().model_dump(mode="json")
    assert (
        VenueProfile.model_validate({**data, "openalex_id": "https://openalex.org/S148709879"}).openalex_id
        == "S148709879"
    )
    with pytest.raises(ValidationError):
        VenueProfile.model_validate({**data, "openalex_id": "W1"})


def test_three_year_window_uses_complete_years() -> None:
    assert three_year_window(TODAY) == (2023, 2025)
    assert recent_works_filters(TODAY)["from_publication_date"] == "2023-12-04"
    assert recent_works_filters(date(2028, 2, 29))["from_publication_date"] == "2025-02-28"


def test_distribution_shares_over_all_works_and_unknown_dropped() -> None:
    payload = _fixture("openalex.works.group_by_primary_topic.jcp.json")
    groups = [*payload["group_by"], {"key": "unknown", "key_display_name": "unknown", "count": 50}]
    dist = topic_distribution_from_groups(
        {"total": payload["meta"]["count"], "groups": groups},
        source_id="S148709879",
        from_year=2023,
        to_year=2025,
        today=TODAY,
    )
    assert dist.works == 2179
    assert [t.id for t in dist.topics[:2]] == ["T10173", "T11206"]
    assert dist.topics[0].share == pytest.approx(448 / 2179, abs=1e-4)
    assert all(t.name != "unknown" for t in dist.topics)
    assert sum(t.share for t in dist.topics) <= 1


def test_distribution_keeps_top_fifteen() -> None:
    groups = [
        {"key": f"https://openalex.org/T{i}", "key_display_name": f"Topic {i}", "count": 100 - i}
        for i in range(30)
    ]
    dist = topic_distribution_from_groups(
        {"total": 5000, "groups": groups}, source_id="S1", from_year=2023, to_year=2025, today=TODAY
    )
    assert len(dist.topics) == 15 and dist.topics[0].name == "Topic 0"


def test_distribution_validation() -> None:
    with pytest.raises(ValidationError):
        TopicDistribution(
            source="S1", from_year=2023, to_year=2025, works=10, retrieved_at=TODAY,
            topics=[TopicShare(name="a", share=0.7, count=7), TopicShare(name="b", share=0.6, count=6)],
        )  # fmt: skip
    with pytest.raises(ValidationError):
        TopicDistribution(source="S1", from_year=2026, to_year=2025, works=0, retrieved_at=TODAY)
    with pytest.raises(ValidationError):
        TopicShare(id="W1", name="x", share=0.1, count=1)


def test_exemplars_cover_top_topics_then_citations() -> None:
    rows = _fixture("openalex.works.source_most_cited.jcp.json")["results"]
    dist = TopicDistribution(
        source="S148709879", from_year=2023, to_year=2025, works=100, retrieved_at=TODAY,
        topics=[TopicShare(id="T10173", name="CFD", share=0.3, count=30), TopicShare(id="T11206", name="ROM", share=0.2, count=20)],
    )  # fmt: skip
    rows = [*rows, {**rows[0]}, {"doi": None, "cited_by_count": 9999}]  # a duplicate and a work without DOI
    rows.append(
        {
            "doi": "https://doi.org/10.1016/J.JCP.2099.1",
            "cited_by_count": 1,
            "primary_topic": {"id": "https://openalex.org/T10173"},
        }
    )
    picks = select_exemplars(rows, dist, 5)
    assert picks[0] == "10.1016/j.jcp.2099.1"  # the only (most cited) work of the top topic comes first
    assert picks[1] == "10.1016/j.jcp.2022.111902"  # then the most cited of the second topic
    assert len(picks) == 5 and len(set(picks)) == 5
    assert all(p == p.lower() and not p.startswith("http") for p in picks)


async def test_auto_fields_from_openalex() -> None:
    lit = FakeLit()
    dist = await topic_distribution(lit, "S148709879", TODAY)  # type: ignore[arg-type]
    assert dist is not None and (dist.from_year, dist.to_year) == (2023, 2025)
    picks = await pick_exemplars(lit, "S148709879", dist, TODAY)  # type: ignore[arg-type]
    assert len(picks) == 5
    kind, (sid, filters, limit, sort) = lit.calls[-1]
    assert kind == "works" and sid == "S148709879" and filters["publication_year"] == "2023-2025"
    assert filters["has_doi"] == "true" and limit == 50 and sort == "cited_by_count:desc"
    assert await topic_distribution(FakeLit(enabled=False), "S1", TODAY) is None  # type: ignore[arg-type]


async def test_resolve_source_id() -> None:
    jcp = _jcp()
    lit = FakeLit(source=_fixture("openalex.source.issn.jcp.json"))
    assert await resolve_source_id(lit, jcp) == "S148709879"  # type: ignore[arg-type]
    assert lit.calls == [("venue_source", "0021-9991")]  # by ISSN, never a name search
    lit2 = FakeLit()
    with_id = jcp.model_copy(update={"openalex_id": "S9"})
    assert await resolve_source_id(lit2, with_id) == "S9" and lit2.calls == []  # type: ignore[arg-type]
    iclr = VenueRegistry().get("venue/iclr")
    lit3 = FakeLit(source={"id": "https://openalex.org/S1"})
    assert await resolve_source_id(lit3, iclr) is None and lit3.calls == []  # type: ignore[arg-type]
    assert await resolve_source_id(FakeLit(enabled=False), jcp) is None  # type: ignore[arg-type]


def test_scope_prompt_uses_the_distribution() -> None:
    jcp = _jcp()
    assert scope_topics_text(jcp) == ", ".join(jcp.scope.topics)
    dist = TopicDistribution(
        source="S148709879", from_year=2023, to_year=2025, works=2179, retrieved_at=TODAY,
        topics=[TopicShare(id="T10173", name="Computational Fluid Dynamics and Aerodynamics", share=0.21, count=448)],
    )  # fmt: skip
    with_dist = jcp.model_copy(update={"scope": jcp.scope.model_copy(update={"topic_distribution": dist})})
    text = scope_topics_text(with_dist)
    assert text.startswith("Computational Fluid Dynamics and Aerodynamics (21%)")
    assert "2179 works 2023–2025" in text and "also: Advanced Numerical Methods" in text
