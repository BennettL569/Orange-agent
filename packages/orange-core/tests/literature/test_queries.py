from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import respx
from orange_core.config import LiteratureSection
from orange_core.literature.errors import InvalidQuery, SourceUnavailable
from orange_core.literature.keywords import extract_keywords
from orange_core.literature.model import Work
from orange_core.literature.queries import (
    DEFAULT_QUERY_TERMS,
    NoveltyCandidates,
    QuerySet,
    broaden_query,
    build_queries,
    cheap_novelty_candidates,
    key_terms,
    us_spelling,
)
from orange_core.literature.service import LiteratureService, SearchResults
from orange_core.literature.testing import make_test_http

CARD = {
    # an idea card written for this test (not a gold-set item)
    "title": "Contrastive pre-training of protein language models on structure-aligned sequence pairs",
    "problem": "Protein language models trained on sequences alone capture little about tertiary structure, "
    "which limits their use for predicting binding sites and stability changes.",
    "method": "Align pairs of homologous sequences with predicted structures, train a contrastive "
    "objective that pulls embeddings of structurally similar residues together, and fine-tune on "
    "binding-site and thermostability benchmarks against masked-language-model baselines.",
    "claimed_delta": "Structure-aware residue embeddings without any structure input at inference time.",
}


def _all_card_words(card: dict[str, str]) -> set[str]:
    return set(extract_keywords(" ".join(card.values()), max_terms=500))


def test_build_queries_are_short_diverse_and_cover_the_method() -> None:
    qs = build_queries(**CARD)
    assert isinstance(qs, QuerySet) and list(qs) == qs.queries
    assert 4 <= len(qs) <= 6
    terms = [q.split() for q in qs]
    assert all(2 <= len(t) <= DEFAULT_QUERY_TERMS for t in terms)  # never one long all-terms list
    # the title, the method and the problem each reach a query (the old builder cut problem + method to
    # the first 8 words of the problem, so no method word was ever sent)
    method_words = set(extract_keywords(CARD["method"], max_terms=100)) - set(extract_keywords(CARD["title"]))
    assert any(set(t) & method_words for t in terms)
    assert set(terms[0]) <= set(extract_keywords(CARD["title"]))
    # diverse: no query is contained in another, and together they use many more words than one query
    sigs = [frozenset(t) for t in terms]
    assert all(not (a <= b) for i, a in enumerate(sigs) for j, b in enumerate(sigs) if i != j)
    assert len(set().union(*sigs)) >= 2 * DEFAULT_QUERY_TERMS
    # privacy: only keywords of the card leave the machine
    assert set().union(*sigs) <= _all_card_words(CARD)


def test_build_queries_prefer_central_specific_terms_over_generic_ones() -> None:
    qs = build_queries(**CARD)
    sent = " ".join(qs).split()
    assert "protein" in qs.queries[0].split()  # in the title, the problem and the method
    for generic in ("models", "benchmarks", "baselines", "use", "train"):
        assert generic not in qs.queries[0].split()
    picked = key_terms("We train models on 12k scans with 3.5B voxels of data from LIDC", max_terms=3)
    assert set(picked) == {"lidc", "scans", "voxels"}  # not "12k", "3.5b", "models", "data"
    assert "12k" not in sent
    # technical tokens that start with a digit are not quantities
    assert set(key_terms("3d 5g 1-bit 40% 1990-2010 7-billion-parameter", max_terms=3)) == {"3d", "5g", "1-bit"}


def test_a_generic_word_gains_nothing_by_recurring_in_every_field() -> None:
    """A term counts the fields it recurs in only if it is specific: a generic research word repeated
    in title, problem, method and claimed delta does not outrank a specific word of the title."""
    card = {
        "title": "Tide gauge gap imputation with a harmonic model",
        "problem": "Gauge records have gaps; a model that fills them is needed.",
        "method": "A model with a harmonic prior.",
        "claimed_delta": "The model keeps the harmonic constituents.",
    }
    queries = build_queries(**card).queries
    first = queries[0].split()
    assert "model" not in first and "harmonic" in first  # recurring and specific: first
    assert all(q.split()[0] != "model" for q in queries)  # never a query's anchor


def test_build_queries_keywords_first_limits_and_empty_input() -> None:
    qs = build_queries(keywords=["protein contrastive learning", "  structure "], **CARD, max_queries=2)
    assert qs.queries[0] == "protein contrastive learning structure" and len(qs) == 2
    qs3 = build_queries(**CARD, max_terms=3)
    assert all(len(q.split()) <= 3 for q in qs3)
    assert build_queries().queries == []
    assert build_queries(title="we propose a novel approach").queries == []
    assert build_queries(extra=["graph neural networks molecules", "graph neural networks"]).queries == [
        "graph neural networks molecules"  # the second is contained in the first
    ]


def test_build_queries_cjk() -> None:
    qs = build_queries(title="基于检索增强生成的引用幻觉检测")
    assert qs.queries == ["检索增强生成 引用幻觉检测"]


def test_british_spellings_are_searched_in_american_form() -> None:
    assert us_spelling("normalisation") == "normalization"
    assert us_spelling("parameterised") == "parameterized"
    assert us_spelling("modelling") == "modeling"
    assert us_spelling("neighbour") == "neighbor"
    assert us_spelling("graph-normalisation") == "graph-normalization"
    for kept in ("supervised", "revised", "denoised", "promised", "noise", "precise"):
        assert us_spelling(kept) == kept
    qs = build_queries(title="Layer normalisation behaviour in graph transformers")
    assert "normalization" in qs.queries[0] and "behavior" in qs.queries[0]


def test_broaden_query_drops_the_weakest_last_term() -> None:
    assert broaden_query("protein contrastive structure residue") == "protein contrastive structure"
    assert broaden_query("protein contrastive") is None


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
    # each source returns per_query works; the merged answer of one query is not cut to per_query
    assert svc.calls[0] == {"query": "q1", "limit": 20, "per_source_limit": 5, "sources": None, "year_from": 2020}
    assert res.scores["doi:10.1000/c"] > res.scores["doi:10.1000/a"] > res.scores["doi:10.1000/b"]
    assert res.model_dump(mode="json")["works"][0]["key"] == "doi:10.1000/c"


_OPENALEX_SEARCH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "literature" / "openalex.works.search.nokey.json"
).read_bytes()


@respx.mock
async def test_cheap_novelty_candidates_with_real_service(tmp_path: Path) -> None:
    route = respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, content=_OPENALEX_SEARCH))
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex"]))
    qs = build_queries(title="Few-shot learners: novel large language models", keywords=["gpt"])
    assert qs.queries == ["gpt", "few-shot learners language large", "few-shot learners language gpt"]
    res = await cheap_novelty_candidates(svc, qs)
    # OpenAlex (the only source here) is metered: the third query is not sent at all
    assert route.call_count == 2
    assert [w.key for w in res.works] == ["arxiv:2005.14165", "arxiv:2303.08774"]
    assert res.hits["arxiv:2005.14165"] == qs.queries[:2]
    assert res.outgoing_queries == ["gpt", "few-shot learners language large"]
    assert route.calls[0].request.url.params["per_page"] == "30"  # metered: 3 x per_query (10), same cost


_ARXIV_SEARCH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "literature" / "handmade.arxiv.query.search.atom.xml"
).read_bytes()
_EMPTY_OPENALEX = {"meta": {"count": 0}, "results": []}


def _two_source_service(tmp_path: Path) -> LiteratureService:
    return LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex", "arxiv"]))


@respx.mock
async def test_a_source_that_finds_nothing_gets_the_query_without_its_weakest_term(tmp_path: Path) -> None:
    def openalex(request: httpx.Request) -> httpx.Response:
        terms = request.url.params["search.title_and_abstract"].split()
        return httpx.Response(200, json=_EMPTY_OPENALEX) if len(terms) > 3 else httpx.Response(200, content=_OPENALEX_SEARCH)

    oa = respx.get("https://api.openalex.org/works").mock(side_effect=openalex)
    ax = respx.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(200, content=_ARXIV_SEARCH))
    res = await cheap_novelty_candidates(_two_source_service(tmp_path), ["few-shot learners language large"])
    assert [c.request.url.params["search.title_and_abstract"] for c in oa.calls] == [
        "few-shot learners language large",
        "few-shot learners language",  # broadened once, only for the source that found nothing
    ]
    assert ax.call_count == 1
    assert res.broadened == {"few-shot learners language large": "few-shot learners language"}
    assert res.outgoing_queries == ["few-shot learners language large", "few-shot learners language"]
    assert {w.key for w in res.works} >= {"arxiv:2005.14165", "arxiv:1706.03762"}
    assert res.hits["arxiv:2005.14165"] == ["few-shot learners language large"]  # credited to the query


@respx.mock
async def test_no_broadening_after_errors_or_when_disabled(tmp_path: Path) -> None:
    oa = respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, json=_EMPTY_OPENALEX))
    respx.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(503))
    res = await cheap_novelty_candidates(_two_source_service(tmp_path), ["a1 b2 c3 d4"], broaden=False)
    assert oa.call_count == 1 and res.broadened == {} and res.works == []


@respx.mock
async def test_metered_sources_receive_only_the_first_searches(tmp_path: Path) -> None:
    oa = respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, content=_OPENALEX_SEARCH))
    ax = respx.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(200, content=_ARXIV_SEARCH))
    queries = ["gpt language", "few-shot learners", "attention transformer", "retrieval generation"]
    res = await cheap_novelty_candidates(_two_source_service(tmp_path), queries, metered_searches=2)
    assert [c.request.url.params["search.title_and_abstract"] for c in oa.calls] == queries[:2]
    assert {c.request.url.params["per_page"] for c in oa.calls} == {"30"}  # a metered search returns more
    assert {c.request.url.params["max_results"] for c in ax.calls} == {"10"}
    assert ax.call_count == 4
    assert len(res.outgoing_queries) == 4
    unlimited = await cheap_novelty_candidates(_two_source_service(tmp_path / "u"), queries, metered_searches=None)
    assert oa.call_count == 2 + 4 and unlimited.works


@respx.mock
async def test_rank_fusion_rewards_agreement_of_queries_and_sources(tmp_path: Path) -> None:
    """GPT-3 is found by OpenAlex for both queries; the arXiv-only works once each: GPT-3 ranks first."""
    respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(200, content=_OPENALEX_SEARCH))
    respx.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(200, content=_ARXIV_SEARCH))
    res = await cheap_novelty_candidates(_two_source_service(tmp_path), ["gpt language", "few-shot learners"])
    assert res.works[0].key == "arxiv:2005.14165"
    assert res.hits["arxiv:2005.14165"] == ["gpt language", "few-shot learners"]
    assert list(res.scores) == [w.key for w in res.works]
    assert list(res.scores.values()) == sorted(res.scores.values(), reverse=True)


async def test_citations_only_break_ties() -> None:
    cited = _work("doi:10.1000/cited", "A cited paper on graphs").model_copy(update={"cited_by": 5000})
    fresh = _work("doi:10.1000/fresh", "A fresh paper on graphs")
    svc = FakeService({"q1": [fresh, cited], "q2": [fresh], "q3": [cited], "q4": [fresh]})
    res = await cheap_novelty_candidates(svc, ["q1"], per_query=5)  # type: ignore[arg-type]
    assert [w.key for w in res.works] == ["doi:10.1000/fresh", "doi:10.1000/cited"]  # rank wins
    tie = await cheap_novelty_candidates(svc, ["q4", "q3"], per_query=5)  # type: ignore[arg-type]
    assert [w.key for w in tie.works] == ["doi:10.1000/cited", "doi:10.1000/fresh"]  # equal: citations


async def test_a_single_first_answer_is_not_buried_by_many_middling_hits() -> None:
    """Standard RRF (k = 60) rewards agreement; a work that one search engine ranks first for one facet
    still comes before works that several facets find further down."""
    common = [_work(f"doi:10.1000/c{i}", f"Common paper {i}") for i in range(12)]
    lone = _work("doi:10.1000/lone", "The one paper the third facet finds first")
    filler = [_work(f"doi:10.1000/f{i}", f"Filler {i}") for i in range(3)]
    answers: dict[str, list[Work] | Exception] = {
        "facet a": [filler[0], *common],
        "facet b": [filler[1], *common],
        "facet c": [lone, filler[2]],
    }
    res = await cheap_novelty_candidates(FakeService(answers), list(answers), per_query=20, limit=10)  # type: ignore[arg-type]
    keys = [w.key for w in res.works]
    assert set(keys[:3]) == {"doi:10.1000/f0", "doi:10.1000/f1", "doi:10.1000/lone"}  # first answers
    # then agreement wins: the works both facets found come before a single second answer
    assert keys[3:5] == ["doi:10.1000/c0", "doi:10.1000/c1"] and "doi:10.1000/f2" not in keys
    assert res.scores["doi:10.1000/c0"] > res.scores["doi:10.1000/lone"]  # the fused score is plain RRF
    assert res.scores["doi:10.1000/lone"] == round(1 / 61, 6)


@respx.mock
async def test_a_failed_broadened_retry_is_recorded_under_the_broadened_query(tmp_path: Path) -> None:
    """OpenAlex finds nothing for the query and fails on its broadening, arXiv answers the query: the
    query did not fail, its broadening did."""
    def openalex(request: httpx.Request) -> httpx.Response:
        terms = request.url.params["search.title_and_abstract"].split()
        return httpx.Response(200, json=_EMPTY_OPENALEX) if len(terms) > 3 else httpx.Response(503)

    respx.get("https://api.openalex.org/works").mock(side_effect=openalex)
    respx.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(200, content=_ARXIV_SEARCH))
    svc = LiteratureService(make_test_http(tmp_path, max_retries=0), LiteratureSection(sources=["openalex", "arxiv"]))
    res = await cheap_novelty_candidates(svc, ["few-shot learners language large"])
    assert res.works  # arXiv's answer
    assert res.broadened == {"few-shot learners language large": "few-shot learners language"}
    assert res.errors == {"few-shot learners language": "literature.source_unavailable"}
    # what a later lookup may reuse: the query as sent, not its broadening
    assert res.sent == {"few-shot learners language large": "few-shot learners language large"}
    assert res.outgoing_queries == ["few-shot learners language large", "few-shot learners language"]
