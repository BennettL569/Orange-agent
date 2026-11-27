from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from orange_core.literature.errors import InvalidIdentifier, InvalidQuery, SourceUnavailable
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.model import WorkType
from orange_core.literature.sources.arxiv import ARXIV_API, ArxivSource, build_search_query, parse_atom
from orange_core.literature.testing import FakeTimer, make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"


def text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_atom_fixture() -> None:
    works, total = parse_atom(text("arxiv.query.id_list_with_doi.atom.xml"))
    assert total == 2
    maldacena, atlas = works
    assert maldacena.ids.arxiv == "hep-th/9711200"
    assert maldacena.key == "doi:10.1023/a:1026654312961"
    assert maldacena.title == "The Large N Limit of Superconformal Field Theories and Supergravity"
    assert maldacena.year == 1997
    assert maldacena.venue == "Adv.Theor.Math.Phys.2:231-252,1998"
    assert maldacena.authors[0].family == "Maldacena"
    assert maldacena.topics == ["hep-th"]
    assert maldacena.type is WorkType.PREPRINT
    assert maldacena.url == "https://arxiv.org/abs/hep-th/9711200"
    assert maldacena.oa_pdf_url == "https://arxiv.org/pdf/hep-th/9711200"
    assert maldacena.abstract and maldacena.abstract.startswith("We show that the large $N$ limit")
    assert atlas.authors[0].family == "The ATLAS Collaboration" and atlas.authors[0].given is None
    assert atlas.key == "doi:10.1016/j.physletb.2012.08.020"
    assert maldacena.sources_seen == ["arxiv"]


def test_parse_atom_refuses_entities() -> None:
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><feed xmlns="http://www.w3.org/2005/Atom"/>'
    with pytest.raises(SourceUnavailable):
        parse_atom(evil)
    with pytest.raises(SourceUnavailable):
        parse_atom("<feed")


@respx.mock
async def test_get_many_reorders_to_requested_order(tmp_path: Path) -> None:
    route = respx.get(ARXIV_API).mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_with_doi.atom.xml")))
    src = ArxivSource(make_test_http(tmp_path))
    works = await src.get_many(["1207.7214", "arXiv:hep-th/9711200v2", "1207.7214v1"])
    params = route.calls.last.request.url.params
    assert params["id_list"] == "1207.7214,hep-th/9711200"
    assert params["max_results"] == "2"
    assert [w.ids.arxiv if w else None for w in works] == ["1207.7214", "hep-th/9711200", "1207.7214"]


@respx.mock
async def test_unknown_id_is_none(tmp_path: Path) -> None:
    respx.get(ARXIV_API).mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_not_found.atom.xml")))
    src = ArxivSource(make_test_http(tmp_path))
    assert await src.get(KeyScheme.ARXIV, "2101.99999") is None
    assert await src.get(KeyScheme.DOI, "10.1000/x") is None


async def test_malformed_id_raises_without_network(tmp_path: Path) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(InvalidIdentifier):
            await ArxivSource(make_test_http(tmp_path)).get_many(["1706.03762", "not_an_id"])
        assert router.calls.call_count == 0
    assert await ArxivSource(make_test_http(tmp_path)).get_many([]) == []


@respx.mock
async def test_server_side_id_error(tmp_path: Path) -> None:
    respx.get(ARXIV_API).mock(return_value=httpx.Response(400, text=text("arxiv.query.error_400.atom.xml")))
    with pytest.raises(InvalidIdentifier, match="incorrect id format"):
        await ArxivSource(make_test_http(tmp_path)).get(KeyScheme.ARXIV, "1706.03762")


@respx.mock
async def test_search(tmp_path: Path) -> None:
    route = respx.get(ARXIV_API).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    src = ArxivSource(make_test_http(tmp_path))
    res = await src.search("retrieval augmented generation", limit=500, year_from=2018)
    params = route.calls.last.request.url.params
    assert params["search_query"] == 'all:"retrieval" AND all:"augmented" AND all:"generation"'
    assert params["max_results"] == "200"
    assert params["sortBy"] == "relevance" and params["sortOrder"] == "descending"
    assert res.query == 'search_query=all:"retrieval" AND all:"augmented" AND all:"generation"'
    assert res.total == 1234
    assert [w.ids.arxiv for w in res.works] == ["2005.11401"]  # the 2017 paper is filtered by year_from
    rag = res.works[0]
    assert rag.title == "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks"
    assert [a.family for a in rag.authors] == ["Lewis", "Perez"]
    assert rag.topics == ["cs.CL", "cs.LG"]
    assert rag.venue == "arXiv"


@respx.mock
async def test_search_title_and_pacing(tmp_path: Path) -> None:
    route = respx.get(ARXIV_API).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    timer = FakeTimer()
    src = ArxivSource(make_test_http(tmp_path, timer=timer))
    works = await src.search_title("Attention: Is All You Need?")
    assert route.calls.last.request.url.params["search_query"] == 'ti:"Attention Is All You Need"'
    assert len(works) == 2
    await src.search("other words")
    assert timer.sleeps == [3.0]  # one request every three seconds
    assert await src.search_title("!!!") == []
    with pytest.raises(InvalidQuery):
        await src.search("   ")


def test_build_search_query() -> None:
    assert build_search_query("gpt-4 graph") == 'all:"gpt-4" AND all:"graph"'
    assert build_search_query('a"b c:d') == 'all:"a b" AND all:"c d"'
    assert build_search_query("one two three four five six seven eight").count("AND") == 5
    assert build_search_query("dup dup") == 'all:"dup"'
    assert build_search_query("") == ""
