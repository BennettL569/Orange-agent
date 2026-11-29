"""The verify pipeline's literature queries (``verify_queries``) and the public prompt helpers the evals
reuse (``card_text``, ``works_text``, ``work_summary``, ``n_anchors``, ``common_settings``)."""

from __future__ import annotations

import pytest
from orange_core.explore import pipelines
from orange_core.literature import build_queries

CARD = {
    "title": "Sparse mixture-of-experts surrogates for turbulent combustion chemistry",
    "problem": "Detailed chemistry in reacting-flow simulations dominates the cost of each time step.",
    "method": "Route each grid cell to one of several small expert networks trained on stiff kinetics.",
    "claimed_delta": "Ten-fold cheaper chemistry with bounded error on unseen flames.",
}


def test_verify_queries_compose_explorer_queries_card_queries_and_closest_titles() -> None:
    card = {
        **CARD,
        "queries": ["q1 explorer", "q2 explorer", "q3", "q4", "q5 dropped"],
        "closest": [{"key": "doi:10.1/a", "title": "Known closest work"}, {"key": "doi:10.1/b", "title": ""}],
    }
    queries = pipelines.verify_queries(card)
    built = build_queries(
        title=CARD["title"],
        problem=CARD["problem"],
        method=CARD["method"],
        claimed_delta=CARD["claimed_delta"],
        max_queries=pipelines.VERIFY_QUERIES,
    ).queries
    assert queries == ["q1 explorer", "q2 explorer", "q3", "q4", *built, "Known closest work"]
    assert 3 <= len(built) <= pipelines.VERIFY_QUERIES
    assert all(len(q.split()) <= 4 for q in built)


def test_verify_queries_of_a_bare_user_card() -> None:
    queries = pipelines.verify_queries({"title": CARD["title"]})
    assert queries and all(q.split() for q in queries)
    assert pipelines.verify_queries({}) == []


def test_public_helpers_keep_their_private_aliases() -> None:
    for name in ("card_text", "works_text", "work_summary", "n_anchors", "common_settings"):
        assert name in pipelines.__all__
        assert getattr(pipelines, f"_{name}") is getattr(pipelines, name)
    assert "Title: T" in pipelines.card_text({"title": "T"})
    assert pipelines.works_text([]) == "No works were retrieved."
    assert pipelines.n_anchors().startswith("- 0:")


def test_verify_queries_drop_queries_contained_in_an_earlier_one() -> None:
    """An explorer query and its broadened retry (stored by older versions as the point's queries) would
    send OpenAlex — which gets only the first two searches — the same search twice."""
    card = {**CARD, "queries": ["kelp canopy radar backscatter", "kelp canopy radar", "Kelp canopies radar"]}
    queries = pipelines.verify_queries(card)
    assert queries[0] == "kelp canopy radar backscatter"
    assert "kelp canopy radar" not in queries and "Kelp canopies radar" not in queries
    assert len(queries) == len({frozenset(q.lower().split()) for q in queries})


async def test_scan_sends_openalex_at_most_the_metered_searches() -> None:
    from orange_core.literature.testing import FakeLiteratureService

    class _Services:
        literature = FakeLiteratureService([])

    text = "Graph neural networks for materials discovery\nScreening crystal structures with message passing."
    calls: list[str] = []
    original = _Services.literature.search

    async def search(query: str, **kw: object) -> object:
        calls.append(query)
        return await original(query, **kw)  # type: ignore[arg-type]

    _Services.literature.search = search  # type: ignore[method-assign]
    out = await pipelines._scan_literature(_Services(), text, 2020)  # type: ignore[arg-type]
    assert 1 <= len(calls) <= pipelines.METERED_SEARCHES
    assert out["queries"] and out["errors"] == {}


async def test_card_literature_reports_the_sent_queries_without_broadenings() -> None:
    from orange_core.config import LiteratureSection
    from orange_core.literature.model import Work, WorkIds
    from orange_core.literature.testing import FakeLiteratureService

    works = [Work(ids=WorkIds(doi=f"10.5555/k{i}"), title=f"Kelp canopy radar backscatter study {i}",
                  year=2020, sources_seen=["openalex"]) for i in range(3)]
    lit = FakeLiteratureService(works, LiteratureSection(sources=["openalex", "crossref"]))

    class _Services:
        literature = lit

    out = await pipelines._card_literature(_Services(), ["kelp canopy radar backscatter"], 10)  # type: ignore[arg-type]
    # Crossref (a corpus of none) answered nothing: the query was broadened for it
    assert out["outgoing"] == ["kelp canopy radar backscatter", "kelp canopy radar"]
    assert out["queries"] == ["kelp canopy radar backscatter"]
    assert out["works"]


@pytest.mark.parametrize("privacy", ["keywords_only", "full"])
async def test_explore_round_stores_the_sent_queries_not_their_broadenings(workspace, monkeypatch, privacy) -> None:  # type: ignore[no-untyped-def]
    """Pipeline level: a point's ``provenance.search_queries`` (which later verifications reuse) holds
    the explorer's queries as sent — not the broadened retries of a source that found nothing, not the
    lookup's own any-term query and (``external_search = "full"``) not the semantic search's card text:
    a later verification would send those again as all-terms keyword queries."""
    from orange_core.config import LiteratureSection
    from orange_core.events import Actor
    from orange_core.explore.contracts import ExploreParams
    from orange_core.explore.demo import demo_works
    from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
    from orange_core.literature.testing import FakeLiteratureService

    calls = []
    original = pipelines.cheap_novelty_candidates

    async def spy(*args, **kw):  # type: ignore[no-untyped-def]
        res = await original(*args, **kw)
        calls.append((list(args[1]), res))
        return res

    monkeypatch.setattr(pipelines, "cheap_novelty_candidates", spy)
    corpus = [w.model_copy(update={"sources_seen": ["openalex"]}) for w in demo_works()]
    lit = FakeLiteratureService(corpus, LiteratureSection(sources=["openalex", "crossref"], external_search=privacy))
    services = make_demo_services(workspace, literature=lit)
    services.direction.set_text("Retrieval-augmented generation", expected_revision=0, actor=Actor.user())
    job = services.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user("web"))
    ctx = AutoAnswerJobContext(services, job.id, answer=lambda q: "1")
    await pipelines.explore_pipeline(ctx, services, ExploreParams(job_id=job.id, max_rounds=1, depth="quick"))
    results = [res for _, res in calls]
    broadened = {b for res in results for b in res.broadened.values()}
    assert broadened, "the test needs a source that answers nothing"
    wide = {lit.outgoing_query(q) for res in results for q in res.any_queries}
    assert wide, "the test needs the lookup's any-term query"
    semantic = {res.semantic_query for res in results if res.semantic_query}
    assert bool(semantic) == (privacy == "full")
    # what a lookup's own queries look like after the privacy reduction
    asked = {lit.outgoing_query(q) for queries, _ in calls for q in queries}
    agent_points = [p for p in services.points.all() if p.origin.value == "agent"]
    assert agent_points
    for p in agent_points:
        stored = list(p.provenance.search_queries)
        assert stored
        assert not set(stored) & broadened, stored
        assert not set(stored) & wide, stored
        assert not set(stored) & semantic, stored
        assert set(stored) <= asked, stored


async def test_sent_holds_the_all_terms_queries_only() -> None:
    """``NoveltyCandidates.sent`` (what a point keeps as its search queries) lists neither the any-term
    query nor the semantic search's text; ``outgoing_queries`` (the provenance log) has every one."""
    from orange_core.config import LiteratureSection
    from orange_core.literature.model import Work, WorkIds
    from orange_core.literature.queries import cheap_novelty_candidates
    from orange_core.literature.testing import FakeLiteratureService

    works = [Work(ids=WorkIds(doi=f"10.5555/s{i}"), title=f"Kelp canopy radar backscatter study {i}",
                  abstract="Kelp canopy mapping from radar backscatter.", year=2020) for i in range(3)]
    lit = FakeLiteratureService(works, LiteratureSection(sources=["openalex"], external_search="full"))
    res = await cheap_novelty_candidates(
        lit,
        ["kelp canopy radar", "radar backscatter"],
        any_queries=["kelp canopy radar backscatter"],
        semantic_text="Kelp canopy mapping from radar backscatter of coastal waters",
        metered_searches=None,
    )
    assert list(res.sent) == ["kelp canopy radar", "radar backscatter"]
    assert res.semantic_query == "Kelp canopy mapping from radar backscatter of coastal waters"
    assert res.outgoing_queries[0] == res.semantic_query
    assert "kelp canopy radar backscatter" in res.outgoing_queries
