"""Source matching and the publication-date cutoff of the novelty runners."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from typing import Any

from orange_core.literature import Work, WorkIds
from orange_evals.datasets import load_set
from orange_evals.runners.novelty import idea_queries, is_source, published_before


class _Resp:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self._body = body

    def json_or_none(self) -> Any:
        return self._body


class _Http:
    def __init__(self, dates: dict[str, str], crossref: dict[str, dict[str, Any]] | None = None) -> None:
        self.dates = dates
        self.crossref = crossref or {}
        self.calls: list[str] = []

    async def request(self, service: str, url: str, **_: Any) -> _Resp:
        self.calls.append(url)
        key = url.split("/works/", 1)[1]
        if service == "crossref":
            if key in self.crossref:
                return _Resp(200, {"status": "ok", "message": self.crossref[key]})
            return _Resp(404, {})
        if key in self.dates:
            return _Resp(200, {"publication_date": self.dates[key]})
        return _Resp(404, {})


def _lit(dates: dict[str, str], crossref: dict[str, dict[str, Any]] | None = None) -> Any:
    return SimpleNamespace(http=_Http(dates, crossref))


def test_is_source_by_alias_or_title() -> None:
    item = load_set("novelty-prior").items[0]  # Differential Transformer
    by_id = Work(ids=WorkIds(arxiv="2410.05258"), title="Something else", year=2024)
    by_title = Work(ids=WorkIds(doi="10.9999/x"), title=item.source_title.upper() + ".", year=2025)
    other = Work(ids=WorkIds(doi="10.9999/y"), title="Attention Is All You Need", year=2017)
    old_same_title = Work(ids=WorkIds(doi="10.9999/z"), title=item.source_title, year=2015)
    assert is_source(by_id, item) and is_source(by_title, item)
    assert not is_source(other, item) and not is_source(old_same_title, item)


def test_idea_queries_follow_the_verify_pipeline() -> None:
    from orange_core.explore import pipelines

    item = load_set("novelty-prior").items[0]
    queries = idea_queries(item)
    assert queries == pipelines.verify_queries(item.idea.as_card())
    assert 2 <= len(queries) <= pipelines.VERIFY_QUERIES
    assert all(len(q.split()) <= 4 for q in queries)  # short queries, not one all-terms list


async def test_published_before_uses_year_arxiv_month_then_openalex() -> None:
    cutoff = date(2026, 9, 10)
    lit = _lit({"W1": "2026-09-01", "W2": "2026-09-20", "W3": "2026-01-01", "doi:10.1000/x": "2026-03-05"})
    older = Work(ids=WorkIds(doi="10.1000/a"), title="t", year=2025)
    newer = Work(ids=WorkIds(doi="10.1000/b"), title="t", year=2027)
    arxiv_before = Work(ids=WorkIds(arxiv="2608.01234"), title="t", year=2026)
    arxiv_after = Work(ids=WorkIds(arxiv="2610.01234"), title="t", year=2026)
    same_month_before = Work(ids=WorkIds(arxiv="2609.01234", openalex="W1"), title="t", year=2026)
    same_month_after = Work(ids=WorkIds(arxiv="2609.05555", openalex="W2"), title="t", year=2026)
    year_only = Work(ids=WorkIds(openalex="W3"), title="t", year=2026)
    by_doi = Work(ids=WorkIds(doi="10.1000/x"), title="t", year=2026)
    unknown = Work(ids=WorkIds(doi="10.1000/unknown"), title="t", year=2026)
    assert await published_before(lit, older, cutoff) is True
    assert await published_before(lit, newer, cutoff) is False
    assert await published_before(lit, arxiv_before, cutoff) is True
    assert await published_before(lit, arxiv_after, cutoff) is False
    assert lit.http.calls == []  # decided without any lookup
    assert await published_before(lit, same_month_before, cutoff) is True
    assert await published_before(lit, same_month_after, cutoff) is False
    assert await published_before(lit, year_only, cutoff) is None  # YYYY-01-01 = year only
    assert await published_before(lit, by_doi, cutoff) is True
    assert await published_before(lit, unknown, cutoff) is None


async def test_published_before_prefers_arxiv_month_over_later_journal_date() -> None:
    # appeared on arXiv in 2026-02, journal version dated 2026-10: it existed before a 2026-06 cutoff
    lit = _lit({"W9": "2026-10-15"})
    work = Work(ids=WorkIds(arxiv="2602.00001", openalex="W9"), title="t", year=2026)
    assert await published_before(lit, work, date(2026, 6, 1)) is True
    assert json.dumps(lit.http.calls) == "[]"  # the month alone decided


async def test_published_before_falls_back_to_crossref_dates() -> None:
    """Same-year works OpenAlex cannot date (no record, or only YYYY-01-01) are dated from Crossref
    instead of being dropped: posted / published dates, or a DOI registered before the cutoff."""
    cutoff = date(2026, 10, 20)

    def created(day: str) -> dict[str, Any]:
        return {"date-time": f"{day}T08:00:00Z", "date-parts": [[int(x) for x in day.split("-")]]}

    lit = _lit(
        {"doi:10.2139/ssrn.1": "2026-01-01"},  # OpenAlex knows the year only
        {
            "10.2139/ssrn.1": {"posted": {"date-parts": [[2026, 3, 2]]}, "created": created("2026-11-01")},
            "10.2139/ssrn.2": {"issued": {"date-parts": [[2026]]}, "created": created("2026-04-07")},
            "10.2139/ssrn.3": {"posted": {"date-parts": [[2026, 11]]}, "created": created("2026-11-03")},
            "10.2139/ssrn.4": {
                "published-online": {"date-parts": [[2026, 10]]},
                "created": created("2026-10-25"),
            },
            "10.2139/ssrn.5": {
                "published-online": {"date-parts": [[2026, 10, 2]]},
                "created": created("2026-10-25"),
            },
            "10.31274/old-thesis": {"issued": {"date-parts": [[None]]}, "created": created("2018-08-16")},
        },
    )

    def work(doi: str, year: int | None = 2026) -> Work:
        return Work(ids=WorkIds(doi=doi), title="t", year=year)

    assert await published_before(lit, work("10.2139/ssrn.1"), cutoff) is True  # posted in March
    assert await published_before(lit, work("10.2139/ssrn.2"), cutoff) is True  # DOI registered in April
    assert await published_before(lit, work("10.2139/ssrn.3"), cutoff) is False  # posted in November
    assert await published_before(lit, work("10.2139/ssrn.4"), cutoff) is None  # cutoff month, no day
    assert await published_before(lit, work("10.2139/ssrn.5"), cutoff) is True  # 2 October
    assert await published_before(lit, work("10.31274/old-thesis", None), cutoff) is True  # no year at all
    assert await published_before(lit, work("10.2139/unknown"), cutoff) is None  # nothing anywhere
