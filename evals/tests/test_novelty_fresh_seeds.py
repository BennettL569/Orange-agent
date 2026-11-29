"""novelty-fresh simulates the idea's date: the citation stage of the lookup may expand only from works
known to be published before the cutoff — never from the source paper, never from later work (their
reference lists and citing works did not exist at the idea's date)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from orange_core.config import LiteratureSection
from orange_core.literature import Work, WorkIds
from orange_core.literature.service import CitationNeighbours, SearchResults
from orange_evals.datasets import load_set
from orange_evals.runners import novelty


class _Service:
    """Every search answers ``works`` in this order; the citation stage's seeds are recorded."""

    def __init__(self, works: list[Work]) -> None:
        self.works = works
        self.seeds: list[list[str]] = []
        self.settings = LiteratureSection()
        self.keyword_sources = ["openalex", "crossref", "arxiv"]

    async def search(self, query: str, **kw: Any) -> SearchResults:
        return SearchResults(query=query, outgoing_query=query, privacy_mode="keywords_only", works=self.works)

    def outgoing_query(self, query: str, **_: Any) -> str:
        return query

    async def citation_neighbours(self, seeds: list[Work], **_: Any) -> CitationNeighbours:
        self.seeds.append([w.key for w in seeds])
        return CitationNeighbours()


class _NoHttp:
    async def request(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no network in this test")


async def test_the_source_and_later_work_never_seed_the_citation_stage() -> None:
    item = load_set("novelty-fresh").items[0]
    ids: dict[str, str] = {}
    for key in item.source_ids:
        scheme, _, value = key.partition(":")
        ids.setdefault(scheme, value)
    source = Work(ids=WorkIds(**ids), title=item.source_title, year=item.published.year, sources_seen=["arxiv"])
    later = [
        Work(ids=WorkIds(doi=f"10.1000/later.{n}"), title=f"A later study {n}", year=item.published.year + 1)
        for n in range(3)
    ]
    earlier = [
        Work(ids=WorkIds(doi=f"10.1000/earlier.{n}"), title=f"An earlier study {n}", year=2019 + n % 3)
        for n in range(8)
    ]
    service = _Service([source, *later, *earlier])
    lit = SimpleNamespace(service=service, http=_NoHttp())
    dating = novelty.FreshDating(lit, item)  # type: ignore[arg-type]
    await novelty.retrieve(lit, item, per_query=10, limit=30, seed_filter=dating.may_seed)  # type: ignore[arg-type]
    assert service.seeds, "the citation stage ran"
    seeds = {k for call in service.seeds for k in call}
    assert source.key not in seeds
    assert not seeds & {w.key for w in later}
    assert seeds and seeds <= {w.key for w in earlier}
    assert dating.seeds_refused >= 1 + len(later)
    # without the filter (novelty-prior, the pipeline) the first hits seed it, the source included
    plain = _Service([source, *later, *earlier])
    await novelty.retrieve(SimpleNamespace(service=plain), item, per_query=10, limit=30)  # type: ignore[arg-type]
    assert source.key in plain.seeds[0]
