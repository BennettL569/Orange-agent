from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.literature.errors import InvalidIdentifier, InvalidQuery, SourceBlocked, SourceUnavailable
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.model import WorkType
from orange_core.literature.sources.dblp import (
    DBLP_SPARQL,
    DBLP_TIMEOUT,
    MAX_DESCRIBE,
    DblpSource,
    describe_query,
    keyword_query,
    record_query,
    title_needle,
    title_query,
    works_from_description,
    works_from_sparql,
)
from orange_core.literature.testing import FakeTimer, make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
EMPTY = {"head": {"vars": []}, "results": {"bindings": []}}


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def two_step(find: str | dict, describe: str | dict | int = "dblp.sparql.details.json"):  # type: ignore[no-untyped-def]
    """respx side effect: find queries get ``find``, describe queries (``VALUES ?p``) get ``describe``."""

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        if "VALUES ?p" in query:
            if isinstance(describe, int):
                return httpx.Response(describe)
            return httpx.Response(200, json=load(describe) if isinstance(describe, str) else describe)
        return httpx.Response(200, json=load(find) if isinstance(find, str) else find)

    return handler


# --- mapping --------------------------------------------------------------------------------


def test_find_fixture_mapping() -> None:
    [w] = works_from_sparql(load("dblp.sparql.title_lookup.json"))
    assert w.key == "dblp:conf/nips/VaswaniSPUJGKP17"
    assert w.title == "Attention is All you Need"  # trailing period stripped
    assert w.year == 2017
    assert w.url == "https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17"
    assert w.sources_seen == ["dblp"] and w.authors == []


def test_find_rows_with_optional_columns() -> None:
    works = works_from_sparql(load("dblp.sparql.keyword_filter.json"))
    assert [w.key for w in works] == [
        "doi:10.1609/aaai.v38i16.29728",
        "doi:10.1609/aaai.v40i48.42182",
        "doi:10.1609/aaai.v40i48.42194",
    ]
    assert works[0].ids.dblp == "conf/aaai/0011LH024"
    assert works[0].venue == "AAAI"
    assert works[0].title == "Benchmarking Large Language Models in Retrieval-Augmented Generation"


def test_find_rows_are_deduplicated() -> None:
    data = load("dblp.sparql.title_search.json")
    data["results"]["bindings"] *= 2
    assert [w.ids.dblp for w in works_from_sparql(data)] == [
        "conf/nips/VaswaniSPUJGKP17",
        "journals/corr/VaswaniSPUJGKP17",
    ]


def test_recorded_description_mapping() -> None:
    nips, corr = sorted(works_from_description(load("dblp.sparql.details.json")), key=lambda w: w.ids.dblp or "")
    assert nips.key == "dblp:conf/nips/VaswaniSPUJGKP17"
    assert nips.title == "Attention is All you Need" and nips.year == 2017 and nips.venue == "NIPS"
    assert nips.type is WorkType.CONFERENCE_PAPER
    assert [a.family for a in nips.authors] == [
        "Vaswani", "Shazeer", "Parmar", "Uszkoreit", "Jones", "Gomez", "Kaiser", "Polosukhin"
    ]
    assert nips.url and nips.url.startswith("https://proceedings.neurips.cc/")
    assert corr.type is WorkType.PREPRINT
    assert corr.key == "arxiv:1706.03762" and corr.ids.doi == "10.48550/arxiv.1706.03762"
    assert corr.ids.dblp == "journals/corr/VaswaniSPUJGKP17"


def test_handmade_description_edge_cases() -> None:
    nips, corr, gpt3 = works_from_description(load("handmade.dblp.sparql.describe.json"))
    assert [a.family for a in nips.authors][:3] == ["Vaswani", "Shazeer", "Parmar"]  # sorted by ordinal
    assert nips.authors[-1].family == "Polosukhin"
    assert corr.authors[1].family == "Shazeer"  # homonym number "0001" dropped
    assert corr.key == "arxiv:1706.03762"
    assert gpt3.ids.arxiv == "2005.14165"  # from the CoRR key abs-2005-14165
    assert gpt3.authors == [] and gpt3.type is WorkType.JOURNAL_ARTICLE


def test_description_rows_without_key_or_title_are_skipped() -> None:
    data = {
        "results": {
            "bindings": [
                {"pred": {"value": "https://dblp.org/rdf/schema#title"}, "o": {"value": "x"}},
                {"p": {"value": "https://dblp.org/rec/conf/x/Y20"}, "pred": {"value": "https://dblp.org/rdf/schema#doi"}, "o": {"value": "https://doi.org/10.1/x"}},
                {"p": {"value": "https://dblp.org/rec/conf/x/Y20"}, "pred": {"value": "https://dblp.org/rdf/schema#signatureDblpName"}, "o": {"value": "A B"}, "ord": {"value": "?"}},
            ]
        }
    }
    assert works_from_description(data) == []  # no title row
    assert works_from_sparql({"results": {"bindings": [{"title": {"value": "x"}}]}}) == []
    assert works_from_sparql({}) == [] and works_from_description({}) == []


# --- query builders -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "needle"),
    [
        ("Attention Is All You Need", "attention is all you need"),
        ("BERT: Pre-training of Deep Bidirectional Transformers", "training of deep bidirectional transformers"),
        ("Schölkopf's kernel methods for machine learning", "s kernel methods for machine learning"),
        ("!!!", ""),
    ],
)
def test_title_needle(title: str, needle: str) -> None:
    assert title_needle(title) == needle


def test_find_queries_avoid_what_times_out() -> None:
    """Live finding (2026-11-27): STR(?year) comparisons, ORDER BY and GROUP BY + OPTIONAL signature
    joins make QLever time out (HTTP 429); typed gYear comparisons and a bare LIMIT are fast."""
    q = title_query('Say "hi" \\ there', year=2017)
    assert 'CONTAINS(LCASE(?title), "there")' in q
    assert '?year >= "2016"^^xsd:gYear && ?year <= "2018"^^xsd:gYear' in q
    assert q.rstrip().endswith("LIMIT 10")
    kq = keyword_query(["Retrieval", "augmented", "generation", "benchmark", "fifth"], year_from=2024, limit=7)
    assert kq.count("CONTAINS(LCASE(?title)") == 4
    assert '"retrieval"' in kq and '"fifth"' not in kq
    assert '?year >= "2024"^^xsd:gYear' in kq and kq.rstrip().endswith("LIMIT 7")
    for query in (q, kq, title_query("Attention")):
        assert "STR(" not in query and "ORDER BY" not in query and "GROUP BY" not in query
        assert "OPTIONAL" not in query
    assert "?year" not in title_query("Attention").split("WHERE", 1)[1].split("FILTER", 1)[1]


def test_describe_query() -> None:
    q = describe_query(["https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17", "journals/corr/abs-2005-14165", "conf/nips/VaswaniSPUJGKP17"])
    assert q.count("VALUES ?p { <https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17> <https://dblp.org/rec/journals/corr/abs-2005-14165> }") == 2
    assert "dblp:signatureOrdinal ?ord" in q and "UNION" in q
    assert "GROUP BY" not in q and "OPTIONAL" not in q
    assert record_query("conf/nips/VaswaniSPUJGKP17") == describe_query(["conf/nips/VaswaniSPUJGKP17"])
    with pytest.raises(InvalidIdentifier):
        record_query("conf/x/<evil>")
    with pytest.raises(InvalidQuery):
        describe_query([])
    with pytest.raises(InvalidQuery):
        keyword_query([])
    with pytest.raises(InvalidQuery):
        title_query("???")


def test_literals_are_escaped() -> None:
    q = keyword_query(['a"b', "c\\d"])
    assert r'"a\"b"' in q and r'"c\\d"' in q


# --- connector ------------------------------------------------------------------------------


@respx.mock
async def test_lookup_title_finds_then_describes(tmp_path: Path) -> None:
    route = respx.get(DBLP_SPARQL).mock(side_effect=two_step("dblp.sparql.title_search.json"))
    timer = FakeTimer()
    src = DblpSource(make_test_http(tmp_path, timer=timer))
    works = await src.lookup_title("Attention Is All You Need", year=2017)
    find, describe = (c.request for c in route.calls)
    assert find.headers["accept"] == "application/sparql-results+json"
    assert 'CONTAINS(LCASE(?title), "attention is all you need")' in find.url.params["query"]
    assert "journals/corr/VaswaniSPUJGKP17" in describe.url.params["query"]
    assert [w.ids.dblp for w in works] == ["conf/nips/VaswaniSPUJGKP17", "journals/corr/VaswaniSPUJGKP17"]
    assert works[0].authors[0].family == "Vaswani" and len(works[0].authors) == 8
    assert timer.sleeps == [1.0]  # the two requests are paced 1/s


@respx.mock
async def test_nothing_found_needs_one_request(tmp_path: Path) -> None:
    route = respx.get(DBLP_SPARQL).mock(side_effect=two_step(EMPTY))
    assert await DblpSource(make_test_http(tmp_path)).lookup_title("No such paper") == []
    assert route.call_count == 1


@respx.mock
async def test_failed_description_keeps_bare_records_in_search(tmp_path: Path) -> None:
    respx.get(DBLP_SPARQL).mock(side_effect=two_step("dblp.sparql.title_search.json", describe=500))
    res = await DblpSource(make_test_http(tmp_path, max_retries=0)).search("attention need")
    assert [w.ids.dblp for w in res.works] == ["conf/nips/VaswaniSPUJGKP17", "journals/corr/VaswaniSPUJGKP17"]
    assert all(w.authors == [] for w in res.works)


@respx.mock
async def test_failed_description_fails_title_lookup(tmp_path: Path) -> None:
    """Verification needs authors: records without them would silently switch the author check off."""
    respx.get(DBLP_SPARQL).mock(side_effect=two_step("dblp.sparql.title_search.json", describe=500))
    with pytest.raises(SourceUnavailable):
        await DblpSource(make_test_http(tmp_path, max_retries=0)).lookup_title("Attention is all you need")


@respx.mock
async def test_search_request(tmp_path: Path) -> None:
    route = respx.get(DBLP_SPARQL).mock(side_effect=two_step("handmade.dblp.sparql.find.json", "handmade.dblp.sparql.describe.json"))
    timer = FakeTimer()
    src = DblpSource(make_test_http(tmp_path, timer=timer))
    res = await src.search("retrieval-augmented generation", year_from=2024)
    sparql = route.calls[0].request.url.params["query"]
    assert '"retrieval-augmented"' in sparql and '"generation"' in sparql
    assert res.query == "title contains: retrieval-augmented, generation; year >= 2024"
    assert [w.year for w in res.works] == [2020, 2017, 2017]  # newest first
    await src.search("other")
    # find #2 waits for its slot; describing the same records again is a cache hit (no request)
    assert timer.sleeps == [1.0, 1.0] and route.call_count == 3


@respx.mock
async def test_recorded_keyword_search(tmp_path: Path) -> None:
    respx.get(DBLP_SPARQL).mock(side_effect=two_step("dblp.sparql.keyword_search.json", EMPTY))
    res = await DblpSource(make_test_http(tmp_path)).search("retrieval-augmented benchmark", year_from=2024)
    assert len(res.works) == 20
    assert all(w.year and w.year >= 2024 for w in res.works)
    assert "conf/aaai/0011LH024" in {w.ids.dblp for w in res.works}


@respx.mock
async def test_describe_batches(tmp_path: Path) -> None:
    route = respx.get(DBLP_SPARQL).mock(return_value=httpx.Response(200, json=EMPTY))
    keys = [f"conf/x/K{i}" for i in range(MAX_DESCRIBE + 3)]
    assert await DblpSource(make_test_http(tmp_path)).describe(keys) == []
    assert route.call_count == 2


@respx.mock
async def test_get_by_key(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "VaswaniSPUJGKP17" in request.url.params["query"]:
            return httpx.Response(200, json=load("dblp.sparql.details.json"))
        return httpx.Response(200, json=EMPTY)

    respx.get(DBLP_SPARQL).mock(side_effect=handler)
    src = DblpSource(make_test_http(tmp_path))
    w = await src.get(KeyScheme.DBLP, "conf/nips/VaswaniSPUJGKP17")
    assert w is not None and w.title == "Attention is All you Need" and w.ids.dblp == "conf/nips/VaswaniSPUJGKP17"
    assert await src.get(KeyScheme.DBLP, "conf/nips/Nobody99") is None
    assert await src.get(KeyScheme.DOI, "10.1000/x") is None


@respx.mock
async def test_anubis_wall_is_reported_not_solved(tmp_path: Path) -> None:
    page = "<html><title>Making sure you&#39;re not a bot!</title>Protected by Anubis</html>"
    route = respx.get(DBLP_SPARQL).mock(return_value=httpx.Response(202, text=page, headers={"content-type": "text/html"}))
    with pytest.raises(SourceBlocked):
        await DblpSource(make_test_http(tmp_path)).lookup_title("Attention")
    assert route.call_count == 1


@respx.mock
async def test_server_timeout_429_fails_at_once_without_retries(tmp_path: Path) -> None:
    """QLever answers a query it could not finish with 429 "Operation timed out" after ~30 s: that is a
    timeout, not a rate limit, and retrying it only multiplies the wait (finding 4 of the v0 evals)."""
    body = {"exception": "Operation timed out. Last operation: Sort (internal order) on ?p ?title ?year"}
    route = respx.get(DBLP_SPARQL).mock(return_value=httpx.Response(429, json=body))
    with pytest.raises(SourceUnavailable) as err:
        await DblpSource(make_test_http(tmp_path, max_retries=3)).lookup_title("Attention")
    assert route.call_count == 1
    assert err.value.details["timeout"] is True and err.value.code == "literature.source_unavailable"


@respx.mock
async def test_client_timeout_is_not_retried_and_requests_carry_a_short_timeout(tmp_path: Path) -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions.get("timeout") or {})
        raise httpx.ReadTimeout("slow", request=request)

    route = respx.get(DBLP_SPARQL).mock(side_effect=handler)
    with pytest.raises(SourceUnavailable) as err:
        await DblpSource(make_test_http(tmp_path, max_retries=3)).lookup_title("Attention")
    assert route.call_count == 1
    assert err.value.details == {**err.value.details, "timeout": True, "error": "ReadTimeout"}
    assert seen[0].get("read") == DBLP_TIMEOUT == 10.0


@respx.mock
async def test_connection_errors_are_still_retried(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("reset", request=request)
        return two_step("dblp.sparql.title_lookup.json")(request)

    respx.get(DBLP_SPARQL).mock(side_effect=handler)
    works = await DblpSource(make_test_http(tmp_path, max_retries=3)).lookup_title("Attention is all you need")
    assert works and calls["n"] == 3  # failed find, retried find, describe


@respx.mock
async def test_rate_limit_with_retry_after_is_still_a_rate_limit(tmp_path: Path) -> None:
    from orange_core.literature.errors import SourceRateLimited

    route = respx.get(DBLP_SPARQL).mock(
        return_value=httpx.Response(429, headers={"Retry-After": "120"}, text="slow down, timeout")
    )
    with pytest.raises(SourceRateLimited):
        await DblpSource(make_test_http(tmp_path, max_retries=3)).lookup_title("Attention")
    assert route.call_count == 1  # Retry-After beyond max_retry_after: not waited for


@respx.mock
async def test_non_json_answer(tmp_path: Path) -> None:
    respx.get(DBLP_SPARQL).mock(return_value=httpx.Response(200, text="<html>oops</html>"))
    with pytest.raises(SourceUnavailable):
        await DblpSource(make_test_http(tmp_path)).lookup_title("Attention")
