from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.literature.errors import InvalidQuery, SourceAuthFailed
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.sources.openalex import SELECT_FIELDS, OpenAlexSource
from orange_core.literature.testing import FakeTimer, make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
WORKS = "https://api.openalex.org/works"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@respx.mock
async def test_search_params_and_mapping(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("openalex.works.search.nokey.json")))
    src = OpenAlexSource(make_test_http(tmp_path))
    res = await src.search("retrieval augmented generation", limit=2, year_from=2023)
    params = route.calls.last.request.url.params
    assert params["search.title_and_abstract"] == "retrieval augmented generation"
    assert params["per_page"] == "2"
    assert params["filter"] == "publication_year:>2022"
    assert params["select"] == SELECT_FIELDS
    assert "authorization" not in route.calls.last.request.headers
    assert [w.key for w in res.works] == ["arxiv:2005.14165", "arxiv:2303.08774"]
    assert res.total == 239619
    assert res.query == "search.title_and_abstract=retrieval augmented generation&filter=publication_year:>2022"
    assert res.source == "openalex" and not res.from_cache
    gpt4 = res.works[1]
    assert gpt4.title == "GPT-4 Technical Report" and gpt4.cited_by == 57302


@respx.mock
async def test_search_limits_and_extra_filters(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json={"meta": {"count": 0}, "results": []}))
    src = OpenAlexSource(make_test_http(tmp_path))
    await src.search("x", limit=500, filters={"primary_location.source.listed_in": "ccf-a", "is_oa": True}, field="title", sort="cited_by_count:desc")
    params = route.calls.last.request.url.params
    assert params["per_page"] == "100"
    assert params["search.title"] == "x"
    assert params["filter"] == "primary_location.source.listed_in:ccf-a,is_oa:true"
    assert params["sort"] == "cited_by_count:desc"
    with pytest.raises(InvalidQuery):
        await src.search("   ")


@respx.mock
async def test_search_falls_back_to_fulltext_search_on_400(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "search.title_and_abstract" in request.url.params:
            return httpx.Response(400, json={"error": "Invalid query parameters error."})
        return httpx.Response(200, json=load("openalex.works.search.nokey.json"))

    route = respx.get(WORKS).mock(side_effect=handler)
    res = await OpenAlexSource(make_test_http(tmp_path)).search("rag")
    assert route.call_count == 2
    assert route.calls.last.request.url.params["search"] == "rag"
    assert res.query.startswith("search=rag")
    assert len(res.works) == 2


@respx.mock
async def test_search_400_on_fallback_raises(tmp_path: Path) -> None:
    respx.get(WORKS).mock(return_value=httpx.Response(400, json={"error": "bad", "message": "nope"}))
    with pytest.raises(InvalidQuery, match="nope"):
        await OpenAlexSource(make_test_http(tmp_path)).search("rag")


@respx.mock
async def test_api_key_is_sent_as_bearer_header_only(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json={"results": []}))
    src = OpenAlexSource(make_test_http(tmp_path), api_key="sekret-key-123")
    await src.search("x")
    req = route.calls.last.request
    assert req.headers["authorization"] == "Bearer sekret-key-123"
    assert "sekret" not in str(req.url)
    assert src.has_key


@respx.mock
async def test_invalid_key_does_not_fall_back(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(401, json=load("openalex.error.401.invalid_key.json")))
    with pytest.raises(SourceAuthFailed):
        await OpenAlexSource(make_test_http(tmp_path), api_key="wrong").search("x")
    assert route.call_count == 1


@respx.mock
async def test_keyword_searches_are_paced_one_per_second(tmp_path: Path) -> None:
    respx.get(WORKS).mock(return_value=httpx.Response(200, json={"results": []}))
    timer = FakeTimer()
    src = OpenAlexSource(make_test_http(tmp_path, timer=timer))
    await src.search("a")
    await src.search("b")
    assert timer.sleeps == [1.0]


@respx.mock
async def test_get_by_doi_arxiv_and_id(tmp_path: Path) -> None:
    by_doi = respx.get(url__regex=r"https://api\.openalex\.org/works/doi:.*").mock(
        return_value=httpx.Response(200, json=load("openalex.work.by_doi.json"))
    )
    by_id = respx.get(f"{WORKS}/W2626778328").mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    src = OpenAlexSource(make_test_http(tmp_path))
    w = await src.get(KeyScheme.ARXIV, "1706.03762")
    assert w is not None and w.key == "arxiv:1706.03762"
    assert by_doi.calls.last.request.url.path == "/works/doi:10.48550/arxiv.1706.03762"
    assert by_doi.calls.last.request.url.params["select"] == SELECT_FIELDS
    w2 = await src.get(KeyScheme.DOI, "10.1016/s0140-6736(97)11096-0")
    assert w2 is not None
    assert by_doi.calls.last.request.url.path == "/works/doi:10.1016/s0140-6736(97)11096-0"
    assert await src.get(KeyScheme.OPENALEX, "W2626778328") is not None
    assert by_id.call_count == 1
    assert await src.get(KeyScheme.DBLP, "conf/a/b") is None


@respx.mock
async def test_get_404_is_none(tmp_path: Path) -> None:
    respx.get(url__regex=r"https://api\.openalex\.org/works/.*").mock(return_value=httpx.Response(404, json={"error": "nf"}))
    assert await OpenAlexSource(make_test_http(tmp_path)).get(KeyScheme.DOI, "10.1000/missing") is None


@respx.mock
async def test_semantic_search(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("openalex.works.semantic.nokey.json")))
    timer = FakeTimer()
    src = OpenAlexSource(make_test_http(tmp_path, timer=timer))
    text = "verifying citations produced by language models " * 100
    res = await src.semantic_search(text, limit=80, year_from=2024, filters={"type": "article"})
    params = route.calls.last.request.url.params
    assert len(params["search.semantic"]) == 2000
    assert params["per_page"] == "50"
    assert params["filter"] == "type:article,publication_year:>2023"
    assert [w.key for w in res.works] == [
        "doi:10.18653/v1/2023.emnlp-main.398",
        "doi:10.1038/s41586-025-10072-4",
        "arxiv:2602.06718",
    ]
    assert res.total == 50
    await src.semantic_search("again")
    assert timer.sleeps == [1.0]  # the semantic bucket allows 1 request per second


async def test_semantic_rejects_unsupported_filters_locally(tmp_path: Path) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(InvalidQuery) as info:
            await OpenAlexSource(make_test_http(tmp_path)).semantic_search("x", filters={"cited_by_count": ">10"})
        assert router.calls.call_count == 0
    assert info.value.details["filters"] == ["cited_by_count"]


@respx.mock
async def test_semantic_400_from_server(tmp_path: Path) -> None:
    respx.get(WORKS).mock(return_value=httpx.Response(400, json=load("openalex.error.400.semantic_filter.json")))
    with pytest.raises(InvalidQuery, match="not supported with semantic search"):
        await OpenAlexSource(make_test_http(tmp_path)).semantic_search("x")


@respx.mock
async def test_get_many_by_doi_batches(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("openalex.works.search.nokey.json")))
    src = OpenAlexSource(make_test_http(tmp_path))
    dois = [f"10.1000/{i}" for i in range(150)] + ["10.1000/0"]
    works = await src.get_many_by_doi(dois)
    assert route.call_count == 2
    first = route.calls[0].request.url.params["filter"]
    assert first.startswith("doi:10.1000/0|10.1000/1|") and first.count("|") == 99
    assert route.calls[1].request.url.params["filter"].count("|") == 49
    assert len(works) == 4
