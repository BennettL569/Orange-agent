"""The novelty lookup's new stages: the any-term query, the citation-graph neighbours, the local
re-ranking and (``external_search = "full"`` only) the semantic search. Cards and works are invented
for these tests (not gold-set items)."""

from __future__ import annotations

from typing import Any

from orange_core.config import LiteratureSection
from orange_core.explore import pipelines
from orange_core.literature.errors import PrivacyRestricted
from orange_core.literature.model import Work, WorkIds
from orange_core.literature.queries import any_query, cheap_novelty_candidates, query_signature
from orange_core.literature.service import CitationNeighbours, NeighbourList, SearchResults
from orange_core.literature.testing import FakeLiteratureService

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "problem": "Optical satellites miss kelp canopies under cloud cover, so coastal managers lack monthly maps.",
    "hypothesis": "Radar backscatter separates floating kelp canopies from open water at 10 m resolution.",
    "method": "Train a segmentation network on Sentinel-1 backscatter with labels from cloud-free Landsat scenes.",
    "claimed_delta": "Cloud-independent kelp canopy maps.",
}
FILLER = " ".join(["The paper reports measurements across several regions and seasons."] * 3)


def _work(n: int, title: str, abstract: str | None = None, *, cited: int = 0) -> Work:
    return Work(
        ids=WorkIds(doi=f"10.1000/w{n}", openalex=f"W{n}"),
        title=title,
        abstract=abstract,
        year=2021,
        cited_by=cited,
        sources_seen=["openalex"],
    )


class Recorder:
    """A LiteratureService stand-in: canned answers by (query, match), canned citation lists."""

    def __init__(self, answers: dict[tuple[str, str], list[Work]], neighbours: list[NeighbourList] | None = None):
        self.answers = answers
        self.neighbours = neighbours or []
        self.calls: list[dict[str, Any]] = []
        self.seeds: list[list[str]] = []
        self.settings = LiteratureSection()

    async def search(self, query: str, **kw: Any) -> SearchResults:
        self.calls.append({"query": query, **kw})
        if kw.get("semantic") and self.settings.external_search != "full":
            raise PrivacyRestricted("semantic search needs full")
        match = "semantic" if kw.get("semantic") else kw.get("match", "all")
        works = self.answers.get((query, match), [])
        return SearchResults(query=query, outgoing_query=query, privacy_mode="keywords_only", works=works)

    def outgoing_query(self, query: str) -> str:
        return query

    async def citation_neighbours(self, seeds: list[Work], **_: Any) -> CitationNeighbours:
        self.seeds.append([w.key for w in seeds])
        return CitationNeighbours(lists=self.neighbours)


def test_the_any_term_query_only_uses_words_the_normal_queries_send() -> None:
    queries = pipelines.verify_queries(CARD)
    wide = any_query(queries, **{k: CARD[k] for k in ("title", "problem", "method", "claimed_delta")})
    assert wide is not None and 3 <= len(wide.split()) <= 10
    sent = set().union(*(query_signature(q) for q in queries))
    assert query_signature(wide) <= sent
    assert wide.split()[0] == "kelp"  # the strongest term first
    assert any_query(["kelp"], title="kelp") is None  # fewer than three terms: no any-term query


async def test_any_queries_go_first_and_take_the_first_metered_search(tmp_path: Any) -> None:
    corpus = [_work(1, "Kelp canopy radar", "kelp canopy radar backscatter " + FILLER)]
    svc = FakeLiteratureService(corpus, config=LiteratureSection(sources=["openalex", "crossref"]))
    res = await cheap_novelty_candidates(
        svc, ["kelp radar", "canopy backscatter", "sentinel landsat"], any_queries=["kelp canopy radar"], metered_searches=2
    )
    openalex = svc.corpus_sources["openalex"].queries
    assert openalex == ["any:kelp canopy radar", "kelp radar"]  # 2 metered searches: the any-term one first
    assert svc.corpus_sources["crossref"].queries[0] == "any:kelp canopy radar"
    assert res.any_queries == ["kelp canopy radar"]
    assert res.outgoing_queries[0] == "kelp canopy radar"


async def test_the_local_text_match_reorders_readable_works_only() -> None:
    noise = _work(1, "Coastal management report", "Managers discuss budgets for coastal parks. " + FILLER)
    target = _work(
        2,
        "Mapping floating kelp with Sentinel-1",
        "We map kelp canopy extent from synthetic aperture radar backscatter of Sentinel-1 and train a "
        "segmentation network with Landsat labels; the maps are independent of cloud cover. " + FILLER,
    )
    bare = _work(3, "Kelp canopies from radar")  # no abstract: keeps its retrieval position
    svc = Recorder({("q1", "all"): [noise, bare, target]})
    plain = await cheap_novelty_candidates(svc, ["q1"], first_answers_first=False)  # type: ignore[arg-type]
    assert [w.key for w in plain.works] == [noise.key, bare.key, target.key]
    ranked = await cheap_novelty_candidates(svc, ["q1"], idea=CARD, first_answers_first=False)  # type: ignore[arg-type]
    assert ranked.works[0].key == target.key
    # stripped records (an offline replay): nothing moves
    stripped = Recorder({("q1", "all"): [w.model_copy(update={"abstract": None}) for w in (noise, bare, target)]})
    same = await cheap_novelty_candidates(stripped, ["q1"], idea=CARD, first_answers_first=False)  # type: ignore[arg-type]
    assert [w.key for w in same.works] == [noise.key, bare.key, target.key]


async def test_citation_neighbours_join_the_pool_from_the_first_ranking() -> None:
    hits = [_work(i, f"Kelp radar hit {i}") for i in range(1, 8)]
    later = _work(50, "A later kelp canopy radar study", cited=900)
    svc = Recorder(
        {("q1", "all"): hits},
        neighbours=[NeighbourList(kind="co_citing", seeds=[hits[0].key, hits[1].key], works=[later])],
    )
    res = await cheap_novelty_candidates(svc, ["q1"], citations=True, citation_seeds=5, limit=50)  # type: ignore[arg-type]
    assert svc.seeds == [[h.key for h in hits[:5]]]
    assert later.key in [w.key for w in res.works]
    assert res.hits[later.key] == ["citations:co_citing"]
    off = await cheap_novelty_candidates(svc, ["q1"], limit=50)  # type: ignore[arg-type]
    assert later.key not in [w.key for w in off.works] and len(svc.seeds) == 1


async def test_semantic_search_only_in_full_mode() -> None:
    target = _work(7, "Kelp from radar")
    svc = Recorder({("card text", "semantic"): [target]})
    refused = await cheap_novelty_candidates(svc, ["q1"], semantic_text="card text")  # type: ignore[arg-type]
    assert refused.errors == {"semantic": "literature.privacy_restricted"} and not refused.works
    assert pipelines._semantic_text(svc, CARD) is None  # keywords_only (the default): no semantic text
    svc.settings = LiteratureSection(external_search="full")
    text = pipelines._semantic_text(svc, CARD)
    assert text is not None and text.startswith(CARD["title"]) and CARD["hypothesis"] not in text
    found = await cheap_novelty_candidates(svc, ["q1"], semantic_text="card text", metered_searches=1)  # type: ignore[arg-type]
    assert [w.key for w in found.works] == [target.key]
    semantic = [c for c in svc.calls if c.get("semantic")]
    assert semantic and semantic[-1]["sources"] == ["openalex"]


async def test_verify_literature_is_the_pipeline_lookup() -> None:
    corpus = [
        _work(1, "Kelp canopy mapping with radar", "kelp canopy synthetic aperture radar backscatter " + FILLER),
        _work(2, "Protein folding", "protein structures " + FILLER),
    ]
    svc = FakeLiteratureService(corpus)
    found = await pipelines.verify_literature(svc, dict(CARD), limit=5)
    assert found.works[0].key == corpus[0].key
    assert found.any_queries and found.outgoing_queries[0] == found.any_queries[0]
    sent = " ".join(q for s in svc.corpus_sources.values() for q in s.queries)
    # only keywords: no sentence of the card was sent
    assert CARD["problem"] not in sent and CARD["hypothesis"] not in sent


def test_expansion_queries_are_reduced_to_keywords() -> None:
    out = pipelines.expansion_queries(
        {"queries": ["The kelp canopy mapping, from SAR!", "kelp canopy mapping sar", "", "a b c d e f g h i"]}
    )
    assert out[0] == "kelp canopy mapping sar"
    assert len(out) == 1  # the duplicate, the empty query and one of one-letter words (no keyword) are dropped
    assert all(len(q.split()) <= pipelines.EXPANSION_TERMS for q in out)
    assert pipelines.expansion_queries(None) == []


async def test_an_exact_title_match_without_abstract_stays_in_the_verify_works() -> None:
    """Crossref-only journal records and publishers whose abstracts OpenAlex lacks have no abstract: the
    local ordering cannot judge them, but a precise title match (every key term of a query in its title)
    keeps its retrieval place instead of falling behind every readable work (here: 20 readable
    distractors that match the card's words better)."""
    exact = Work(
        ids=WorkIds(doi="10.1000/exact"),
        title=CARD["title"],
        year=2019,
        sources_seen=["crossref"],
    )
    distractors = [
        _work(
            100 + i,
            f"Kelp canopy radar backscatter survey {i}",
            "Kelp canopy mapping from synthetic aperture radar backscatter of Sentinel-1 with a segmentation "
            "network, Landsat labels and cloud-free scenes for coastal managers. " + FILLER,
            cited=1000 - i,
        )
        for i in range(20)
    ]
    svc = FakeLiteratureService([exact, *distractors], LiteratureSection(sources=["openalex", "crossref"]))
    found = await pipelines.verify_literature(svc, dict(CARD))
    keys = [w.key for w in found.works]
    assert len(keys) == pipelines.VERIFY_WORKS and sum(k != exact.key for k in keys) >= 14
    assert exact.key in keys[: pipelines.VERIFY_WORKS]
    # the same record under a title that covers no query is not kept (the documented limit)
    vague = exact.model_copy(update={"title": "Notes on coastal observation"})
    svc2 = FakeLiteratureService([vague, *distractors], LiteratureSection(sources=["openalex", "crossref"]))
    found2 = await pipelines.verify_literature(svc2, {**CARD, "claimed_delta": CARD["claimed_delta"] + " coastal observation notes"})
    assert vague.key not in [w.key for w in found2.works]
