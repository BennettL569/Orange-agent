"""Any-term search (``match="any"``) and the OpenAlex citation-graph lookups (identifiers only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core.config import LiteratureSection
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.model import Work, WorkIds
from orange_core.literature.service import LiteratureService
from orange_core.literature.sources.arxiv import ArxivSource, any_terms_search_query
from orange_core.literature.sources.crossref import CrossrefSource
from orange_core.literature.sources.openalex import (
    REFERENCE_FIELDS,
    OpenAlexSource,
    any_terms_query,
)
from orange_core.literature.testing import make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
WORKS = "https://api.openalex.org/works"
ARXIV = "https://export.arxiv.org/api/query"
CROSSREF = "https://api.crossref.org/works"
_OPENALEX_SEARCH = json.loads((FIXTURES / "openalex.works.search.nokey.json").read_text(encoding="utf-8"))
_ARXIV_SEARCH = (FIXTURES / "handmade.arxiv.query.search.atom.xml").read_bytes()
_EMPTY = {"meta": {"count": 0}, "results": []}


def _record(wid: str, title: str, refs: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": None,
        "title": title,
        "publication_year": 2024,
        "type": "article",
        "referenced_works": [f"https://openalex.org/{r}" for r in refs or []],
        **extra,
    }


def test_any_term_query_syntax() -> None:
    assert any_terms_query(["sparse", "long-context", "OR", 'a"b', "sparse"]) == 'sparse OR "long-context" OR "a b"'
    assert any_terms_search_query(["kelp", "sentinel-1", "kelp"]) == 'all:"kelp" OR all:"sentinel-1"'


@respx.mock
async def test_openalex_search_any_sends_one_boolean_or_query(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=_OPENALEX_SEARCH))
    res = await OpenAlexSource(make_test_http(tmp_path)).search_any(["retrieval", "long-context"], limit=50)
    params = route.calls.last.request.url.params
    assert params["search.title_and_abstract"] == 'retrieval OR "long-context"'
    assert params["per_page"] == "50"
    assert res.works and res.query.startswith("search.title_and_abstract=retrieval OR")
    with pytest.raises(InvalidQuery):
        await OpenAlexSource(make_test_http(tmp_path)).search_any(["OR", " "])


@respx.mock
async def test_arxiv_and_crossref_search_any(tmp_path: Path) -> None:
    arxiv = respx.get(ARXIV).mock(return_value=httpx.Response(200, content=_ARXIV_SEARCH))
    crossref = respx.get(CROSSREF).mock(
        return_value=httpx.Response(200, json={"status": "ok", "message": {"items": [], "total-results": 0}})
    )
    http = make_test_http(tmp_path)
    await ArxivSource(http).search_any(["kelp", "radar"], limit=40)
    assert arxiv.calls.last.request.url.params["search_query"] == 'all:"kelp" OR all:"radar"'
    assert arxiv.calls.last.request.url.params["max_results"] == "40"
    await CrossrefSource(http).search_any(["kelp", "radar"], limit=40)
    assert crossref.calls.last.request.url.params["query"] == "kelp radar"


@respx.mock
async def test_service_any_match_reduces_keywords_and_skips_sources_without_it(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=_OPENALEX_SEARCH))
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex", "dblp"]))
    res = await svc.search(
        "the retrieval of long-context evidence", sources=["openalex", "dblp"], match="any", limit=10
    )
    assert res.match == "any" and res.outgoing_query == "retrieval long-context evidence"
    # dblp has no any-term search: it is not asked at all
    assert [r.source for r in res.requests] == ["openalex"]
    assert route.calls.last.request.url.params["search.title_and_abstract"] == 'retrieval OR "long-context" OR evidence'
    with pytest.raises(InvalidQuery):
        await svc.search("kelp radar", sources=["dblp"], match="any")


@respx.mock
async def test_citation_neighbours_send_identifiers_only(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        path = request.url.path
        params = request.url.params
        if path == "/works/W1":
            assert params["select"] == REFERENCE_FIELDS
            return httpx.Response(200, json=_record("W1", "Seed one", ["W10", "W11", "W2"]))
        if path == "/works/doi:10.1000/seed2":
            return httpx.Response(200, json=_record("W2", "Seed two", ["W10", "W11", "W12"]))
        if path == "/works/doi:10.48550/arxiv.2401.00001":
            return httpx.Response(200, json=_record("W3", "Seed three", ["W10"]))
        if path == "/works" and params["filter"].startswith("openalex:"):
            # most shared first: W10 (3 seeds), W11 (2); W12 / W2 are cited once or are seeds
            assert params["filter"] == "openalex:W10|W11"
            return httpx.Response(
                200, json={"results": [_record("W11", "Shared later"), _record("W10", "Shared most")]}
            )
        if path == "/works" and params["filter"].startswith("cites:"):
            assert params["sort"] == "cited_by_count:desc"
            return httpx.Response(200, json={"results": [_record("W99", "Cites both")]})
        return httpx.Response(404, json={})

    respx.route(host="api.openalex.org").mock(side_effect=handler)
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex", "crossref"]))
    seeds = [
        Work(ids=WorkIds(openalex="W1"), title="Seed one"),
        Work(ids=WorkIds(doi="10.1000/seed2"), title="Seed two"),
        Work(ids=WorkIds(arxiv="2401.00001"), title="Seed three"),
        Work(ids=WorkIds(doi="10.1000/none"), title="Not in OpenAlex"),
    ]
    res = await svc.citation_neighbours(seeds, co_citing_pairs=2)
    kinds = [(nl.kind, [w.ids.openalex for w in nl.works]) for nl in res.lists]
    assert kinds == [("co_referenced", ["W10", "W11"]), ("co_citing", ["W99"]), ("co_citing", ["W99"])]
    cites = [r.url.params["filter"] for r in sent if r.url.params.get("filter", "").startswith("cites:")]
    assert cites == ["cites:W1,cites:W2", "cites:W1,cites:W3"]
    # nothing but identifiers and fixed parameters left the machine
    for request in sent:
        assert set(request.url.params) <= {"select", "filter", "per_page", "sort"}
    assert any(q.query == "references:doi:10.1000/none" and q.count == 0 for q in res.requests)


def test_the_co_referenced_request_does_not_depend_on_the_hash_seed(tmp_path: Path) -> None:
    """Ties among the shared references keep their first appearance (never a set's order), so every
    process sends the same list request — a cache hit live, a fixture hit offline."""
    import os
    import subprocess
    import sys

    script = (
        "import asyncio, httpx, respx, sys\n"
        "from pathlib import Path\n"
        "from orange_core.config import LiteratureSection\n"
        "from orange_core.literature.model import Work, WorkIds\n"
        "from orange_core.literature.service import LiteratureService\n"
        "from orange_core.literature.testing import make_test_http\n"
        "refs = {'W1': ['W30', 'W20', 'W10', 'W40'], 'W2': ['W40', 'W10', 'W30', 'W20']}\n"
        "def handler(request):\n"
        "    wid = request.url.path.rsplit('/', 1)[1]\n"
        "    if wid in refs:\n"
        "        return httpx.Response(200, json={'id': 'https://openalex.org/' + wid, 'referenced_works':"
        " ['https://openalex.org/' + r for r in refs[wid]]})\n"
        "    if request.url.params.get('filter', '').startswith('openalex:'):\n"
        "        print(request.url.params['filter'])\n"
        "    return httpx.Response(200, json={'results': []})\n"
        "async def main():\n"
        "    with respx.mock:\n"
        "        respx.route(host='api.openalex.org').mock(side_effect=handler)\n"
        "        svc = LiteratureService(make_test_http(Path(sys.argv[1])), LiteratureSection(sources=['openalex']))\n"
        "        await svc.citation_neighbours([Work(ids=WorkIds(openalex=w), title=w) for w in refs], co_citing_pairs=0)\n"
        "asyncio.run(main())\n"
    )
    outputs = set()
    for seed in ("1", "2", "3", "4"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        run = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path / seed)], capture_output=True, text=True, env=env, check=True
        )
        outputs.add(run.stdout.strip())
    # all four are cited by both seeds: first appearance (W1's reference order) breaks the tie
    assert outputs == {"openalex:W30|W20|W10|W40"}


async def test_citation_neighbours_need_openalex(tmp_path: Path) -> None:
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["crossref"]))
    res = await svc.citation_neighbours([Work(ids=WorkIds(openalex="W1"), title="x")])
    assert res.lists == [] and res.requests == []


@respx.mock
async def test_a_credit_shortage_stops_the_list_calls(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/works/W"):
            wid = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json=_record(wid, wid, ["W10", "W11"]))
        return httpx.Response(429, json={"error": "Rate limit exceeded", "reason": "daily_budget"})

    respx.route(host="api.openalex.org").mock(side_effect=handler)
    svc = LiteratureService(make_test_http(tmp_path, max_retries=0), LiteratureSection(sources=["openalex"]))
    res = await svc.citation_neighbours([Work(ids=WorkIds(openalex=f"W{i}"), title=str(i)) for i in (1, 2, 3)])
    assert res.lists == []
    errors = [q for q in res.requests if q.error]
    assert len(errors) == 1 and errors[0].error == "literature.credits_exhausted"
