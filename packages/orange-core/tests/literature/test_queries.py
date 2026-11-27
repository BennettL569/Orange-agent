from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import respx
from orange_core.config import LiteratureSection
from orange_core.literature.errors import InvalidQuery, SourceUnavailable
from orange_core.literature.model import Work
from orange_core.literature.queries import (
    NoveltyCandidates,
    QuerySet,
    build_queries,
    cheap_novelty_candidates,
)
from orange_core.literature.service import LiteratureService, SearchResults
from orange_core.literature.testing import make_test_http


def test_build_queries() -> None:
    qs = build_queries(
        title="Towards Novel Retrieval-Augmented Generation for Citation Verification",
        keywords=["citation hallucination", "  large language models "],
        problem="LLMs fabricate references",
        method="retrieve then verify with Crossref",
        extra=["citation verification retrieval-augmented generation"],  # same words as the title query
    )
    assert isinstance(qs, QuerySet)
    assert qs.queries == [
        "retrieval-augmented generation citation verification",
        "citation hallucination large language models",
        "llms fabricate references retrieve verify crossref",
    ]
    assert list(qs) == qs.queries and len(qs) == 3


def test_build_queries_limits_and_empty_input() -> None:
    qs = build_queries(extra=[f"topic{i} graph learning" for i in range(10)], max_queries=2, max_terms=2)
    assert qs.queries == ["topic0 graph", "topic1 graph"]
    assert build_queries().queries == []
    assert build_queries(title="we propose a novel approach").queries == []


def test_build_queries_subset_rule() -> None:
    qs = build_queries(extra=["graph neural networks molecules", "graph neural networks", "graph"])
    # "graph neural networks" is only one word shorter than the first query -> dropped; "graph" is kept
    assert qs.queries == ["graph neural networks molecules", "graph"]


def test_build_queries_cjk() -> None:
    qs = build_queries(title="基于检索增强生成的引用幻觉检测")
    assert qs.queries == ["检索增强生成 引用幻觉检测"]


def _work(key: str, title: str) -> Work:
    scheme, _, value = key.partition(":")
    return Work.model_validate({"ids": {scheme: value}, "title": title, "year": 2024, "sources_seen": ["openalex"]})


class FakeService:
    def __init__(self, answers: dict[str, list[Work] | Exception]) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    async def search(self, query: str, **kw: Any) -> SearchResults:
        self.calls.append({"query": query, **kw})
        answer = self.answers[query]
        if isinstance(answer, Exception):
            raise answer
        return SearchResults(query=query, outgoing_query=f"sent:{query}", privacy_mode="keywords_only", works=answer)

    def outgoing_query(self, query: str) -> str:
        return f"sent:{query}"


async def test_cheap_novelty_candidates_union_and_ranking() -> None:
    a, b, c, d = (_work(f"doi:10.1000/{x}", f"Paper {x} about graphs and things {x}") for x in "abcd")
    svc = FakeService({
        "q1": [a, b, c],
        "q2": [c, d],
        "q3": SourceUnavailable("down"),
        "q4": [c.model_copy(update={"sources_seen": ["crossref"]}), a],
        "q5": InvalidQuery("nothing left after privacy reduction"),
    })
    res = await cheap_novelty_candidates(svc, QuerySet(queries=["q1", "q2", "q3", "q4", "q5"]), per_query=5, limit=3, year_from=2020)  # type: ignore[arg-type]
    assert isinstance(res, NoveltyCandidates)
    assert [w.key for w in res.works] == ["doi:10.1000/c", "doi:10.1000/a", "doi:10.1000/b"]
    assert res.hits["doi:10.1000/c"] == ["q1", "q2", "q4"]
    assert res.hits["doi:10.1000/a"] == ["q1", "q4"]
    assert set(res.works[0].sources_seen) == {"openalex", "crossref"}
    assert res.errors == {"q3": "literature.source_unavailable", "q5": "literature.invalid_query"}
    # q3 failed after it was sent (it is logged); q5 was refused before anything left the machine
    assert res.outgoing_queries == ["sent:q1", "sent:q2", "sent:q3", "sent:q4"]
    assert svc.calls[0] == {"query": "q1", "limit": 5, "sources": None, "year_from": 2020}
    assert res.model_dump(mode="json")["works"][0]["key"] == "doi:10.1000/c"


_OPENALEX_SEARCH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "literature" / "openalex.works.search.nokey.json"
).read_bytes()


@respx.mock
async def test_cheap_novelty_candidates_with_real_service(tmp_path: Path) -> None:
    route = respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, content=_OPENALEX_SEARCH))
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex"]))
    qs = build_queries(title="Few-shot learners: novel large language models", keywords=["gpt"])
    res = await cheap_novelty_candidates(svc, qs)
    assert route.call_count == 2
    assert [w.key for w in res.works] == ["arxiv:2005.14165", "arxiv:2303.08774"]
    assert res.hits["arxiv:2005.14165"] == qs.queries
    assert res.outgoing_queries == ["few-shot learners large language models", "gpt"]
