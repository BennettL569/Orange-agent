from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.literature.errors import InvalidQuery
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.model import WorkType
from orange_core.literature.sources.crossref import (
    CrossrefSource,
    is_retraction_notice,
    retraction_from_crossref,
    work_from_crossref,
)
from orange_core.literature.testing import make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
WORKS = "https://api.crossref.org/works"
WAKEFIELD = "10.1016/s0140-6736(97)11096-0"
NOTICE = "10.1016/s0140-6736(10)60175-4"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_mapping_retracted_original() -> None:
    w = work_from_crossref(load("crossref.work.retracted_original.json")["message"])
    assert w is not None
    assert w.key == f"doi:{WAKEFIELD}"
    assert w.title.startswith("RETRACTED: Ileal-lymphoid-nodular hyperplasia")
    assert w.year == 1998 and w.venue == "The Lancet" and w.type is WorkType.JOURNAL_ARTICLE
    assert w.authors[0].family == "Wakefield" and w.authors[0].given == "AJ"
    assert w.cited_by == 2054
    assert w.retracted is True
    assert w.sources_seen == ["crossref"]


def test_retraction_notices_and_concerns() -> None:
    msg = load("crossref.work.retracted_original.json")["message"]
    pulled, concerns = retraction_from_crossref(msg)
    assert len(pulled) == 1  # the correction is not a retraction
    assert pulled[0].notice_doi == NOTICE
    assert pulled[0].source == "retraction-watch"
    assert pulled[0].date == "2010-02-06T00:00:00Z"
    assert concerns == []
    eoc = {"updated-by": [{"type": "expression_of_concern", "DOI": "10.1000/EOC", "source": "publisher"}]}
    pulled, concerns = retraction_from_crossref(eoc)
    assert pulled == [] and concerns[0].notice_doi == "10.1000/eoc"
    for kind in ("withdrawal", "removal"):
        assert retraction_from_crossref({"updated-by": [{"type": kind, "DOI": "10.1000/n"}]})[0]


def test_retraction_notice_is_not_itself_retracted() -> None:
    notice = load("crossref.work.retraction_notice.json")["message"]
    assert is_retraction_notice(notice)
    w = work_from_crossref(notice)
    assert w is not None and w.retracted is False
    assert w.authors[0].family == "The Editors of The Lancet" and w.authors[0].given is None
    # notices titled "RETRACTED: ..." (Elsevier) are not marked retracted either
    listed = load("crossref.works.filter_update-type_retraction.json")["message"]["items"][0]
    assert work_from_crossref(listed).retracted is False  # type: ignore[union-attr]


def test_abstract_jats_is_stripped() -> None:
    w = work_from_crossref(
        {"DOI": "10.1000/x", "title": ["T"], "abstract": "<jats:title>Abstract</jats:title><jats:p>Deep &amp; wide.</jats:p>"}
    )
    assert w is not None and w.abstract == "Deep & wide."
    assert work_from_crossref({"title": ["no doi"]}) is None


@respx.mock
async def test_get_and_404(tmp_path: Path) -> None:
    ok = respx.get(f"{WORKS}/{WAKEFIELD}").mock(return_value=httpx.Response(200, json=load("crossref.work.retracted_original.json")))
    missing_body = (FIXTURES / "crossref.error.404.txt").read_text()
    respx.get(f"{WORKS}/10.1000/missing").mock(return_value=httpx.Response(404, text=missing_body, headers={"content-type": "text/plain"}))
    src = CrossrefSource(make_test_http(tmp_path, mailto="me@uni.edu"))
    w = await src.get(KeyScheme.DOI, WAKEFIELD)
    assert w is not None and w.retracted is True
    # polite pool via the User-Agent only: the address never goes into URLs (they are logged)
    assert "mailto" not in ok.calls.last.request.url.params
    assert ok.calls.last.request.headers["user-agent"].endswith("; mailto:me@uni.edu)")
    assert await src.get(KeyScheme.DOI, "10.1000/missing") is None
    assert await src.get(KeyScheme.ARXIV, "1706.03762") is None


@respx.mock
async def test_retraction_status(tmp_path: Path) -> None:
    respx.get(f"{WORKS}/{WAKEFIELD}").mock(return_value=httpx.Response(200, json=load("crossref.work.retracted_original.json")))
    respx.get(f"{WORKS}/{NOTICE}").mock(return_value=httpx.Response(200, json=load("crossref.work.retraction_notice.json")))
    respx.get(f"{WORKS}/10.1000/missing").mock(return_value=httpx.Response(404, text="Resource not found."))
    src = CrossrefSource(make_test_http(tmp_path))
    st = await src.retraction_status(WAKEFIELD)
    assert st is not None and st.retracted is True and st.checked_via == "crossref"
    assert st.notices[0].notice_doi == NOTICE
    st2 = await src.retraction_status(NOTICE)
    assert st2 is not None and st2.retracted is False
    assert await src.retraction_status("10.1000/missing") is None


@respx.mock
async def test_strict_match_rejects_fake_posted_content_copies(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    src = CrossrefSource(make_test_http(tmp_path))
    m = await src.match("Attention is all you need", authors=["Vaswani, A.", "Shazeer, N."], year=2017)
    params = route.calls.last.request.url.params
    assert params["query.bibliographic"] == "Attention is all you need vaswani shazeer 2017"
    assert "updated-by" in params["select"]
    assert m.best is None and m.accepted == []
    assert [r.work.ids.doi for r in m.rejected] == ["10.65215/r5bs2d54", "10.65215/ysbyhc05"]
    for r in m.rejected:
        assert r.crossref_type == "posted-content"
        assert r.reasons[0] == "type" and "year" in r.reasons
        assert r.check.title_score == 1.0 and r.check.author_overlap == 1.0 and r.check.year_delta == 8


@respx.mock
async def test_posted_content_needs_a_claimed_year(tmp_path: Path) -> None:
    respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    m = await CrossrefSource(make_test_http(tmp_path)).match("Attention is all you need", authors=["Vaswani"])
    assert m.accepted == []
    assert all(r.reasons == ["type"] for r in m.rejected)


@respx.mock
async def test_strict_match_picks_the_genuine_record(tmp_path: Path) -> None:
    respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("handmade.crossref.works.query_bibliographic.mixed.json")))
    m = await CrossrefSource(make_test_http(tmp_path)).match(
        "Deep residual learning for image recognition", authors=["He, K.", "Sun, J."], year=2016
    )
    assert [w.ids.doi for w in m.accepted] == ["10.1109/cvpr.2016.90", "10.48550/preprint-copy"]
    best = m.best
    assert best is not None and best.type is WorkType.CONFERENCE_PAPER
    assert best.authors[0].orcid == "0000-0002-1694-233X"
    assert best.abstract == "Deeper neural networks are more difficult to train."
    assert m.checks[0].passed and m.checks[0].author_overlap == 1.0
    reasons = {r.work.ids.doi: r.reasons for r in m.rejected}
    assert reasons["10.65215/fake0001"][0] == "type" and "year" in reasons["10.65215/fake0001"]
    assert reasons["10.1109/cvpr.2016.90/review"] == ["type"]
    assert reasons["10.5555/someone-else"] == ["authors"]


@respx.mock
async def test_match_requires_authors_on_candidates_when_claimed(tmp_path: Path) -> None:
    item = {"DOI": "10.1000/noauthors", "type": "journal-article", "title": ["Deep residual learning for image recognition"],
            "issued": {"date-parts": [[2016]]}}
    respx.get(WORKS).mock(return_value=httpx.Response(200, json={"message": {"items": [item]}}))
    src = CrossrefSource(make_test_http(tmp_path))
    m = await src.match("Deep residual learning for image recognition", authors=["He"], year=2016)
    assert m.accepted == [] and m.rejected[0].reasons == ["authors"]
    item_no_year = {**item, "issued": {"date-parts": [[None]]}}
    respx.get(WORKS).mock(return_value=httpx.Response(200, json={"message": {"items": [item_no_year]}}))
    m2 = await src.match("Deep residual learning for image recognition", year=2016)
    assert m2.rejected[0].reasons == ["year"]
    with pytest.raises(InvalidQuery):
        await src.match("  ")


@respx.mock
async def test_search(tmp_path: Path) -> None:
    route = respx.get(WORKS).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    res = await CrossrefSource(make_test_http(tmp_path)).search("attention transformer", limit=500, year_from=2020)
    params = route.calls.last.request.url.params
    assert params["query"] == "attention transformer"
    assert params["rows"] == "100"
    assert params["filter"] == "from-pub-date:2020"
    assert res.query == "query=attention transformer&filter=from-pub-date:2020"
    assert res.total == 7349498
    assert [w.type for w in res.works] == [WorkType.PREPRINT, WorkType.PREPRINT]
