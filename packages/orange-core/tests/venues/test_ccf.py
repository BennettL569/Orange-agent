"""The official CCF list downloader (orange_core.venues.ccf). The real PDF is never bundled: the parser is
tested on synthetic positioned text that mimics its layout; ``ORANGE_CCF_PDF=<path>`` additionally
parses a local copy of the official file."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.venues import ccf
from orange_core.venues.ccf import (
    CCF7_PDF_URL,
    CCF_LANDING_URL,
    CcfEntry,
    Chunk,
    check_entries,
    dblp_key,
    download_ccf,
    find_official_pdf_link,
    parse_ccf_official_chunks,
    reconcile,
    report_path,
)
from orange_core.venues.errors import VenueImportError
from orange_core.venues.importers import (
    CCFDDL_ALLCONF_URL,
    OPENALEX_BASE,
    RankRecord,
    lookup_rank,
    read_records,
)
from orange_core.venues.schema import VenueType

NOW = datetime(2026, 12, 4, 8, tzinfo=UTC)
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"


def C(page: int, x: float, y: float, text: str, size: float = 10.45) -> Chunk:
    return Chunk(page=page, x=x, y=y, size=size, text=text)


def _words(page: int, x: float, y: float, text: str, first_space: bool = True) -> list[Chunk]:
    out = []
    for i, word in enumerate(text.split()):
        out.append(C(page, x, y, (" " if i == 0 and first_space else "") + word))
        x += len(word) * 5.2 + 3
    return out


def synthetic_chunks() -> list[Chunk]:
    h = 11.05
    chunks = [
        C(2, 0.0, 593.8, "+-6****.-", 0.95),  # an invisible artefact
        C(2, 272.4, 499.1, "中国计算机学会推荐国际学术", 23.05),
        C(2, 548.0, 499.1, "期刊", 23.05),
        C(2, 284.3, 470.0, "（", 15.5),
        C(2, 298.0, 470.0, "人工智能", 15.5),
        C(2, 360.0, 470.0, "）", 15.5),
        C(2, 71.9, 405.9, "一、", 15.95),
        C(2, 103.6, 405.9, "A", 15.95),
        C(2, 118.1, 405.9, " 类", 15.95),
        C(2, 80.8, 363.1, "序号", h),
        C(2, 124.3, 363.1, " 期刊简称", h),
        C(2, 299.6, 363.1, " 期刊全称", h),
        C(2, 477.4, 363.1, " 出版社", h),
        C(2, 637.2, 363.1, " 网址", h),
        # 1: wrapped name
        C(2, 89.0, 340.8, "1", h),
        C(2, 132.2, 340.8, " TPAMI", h),
        *_words(2, 220.0, 347.0, "IEEE Transactions on Pattern Analysis"),
        *_words(2, 270.0, 335.0, "and Machine Intelligence"),
        C(2, 481.3, 340.8, " IEEE", h),
        C(2, 526.2, 341.0, " http://dblp.uni-trier.de/db/journals/pami/"),
        # 2: no URL; the name's first word without a leading space
        C(2, 89.0, 316.5, "2", h),
        C(2, 133.0, 316.5, " JMLR", h),
        *_words(2, 250.0, 316.8, "Journal of Machine Learning Research", first_space=False),
        C(2, 478.0, 316.6, " Microtome", h),
        # 3: no short name
        C(2, 89.0, 292.3, "3", h),
        *_words(2, 280.0, 292.5, "Machine Learning"),
        C(2, 478.0, 292.3, " Springer", h),
        C(2, 526.2, 292.5, " http://dblp.uni-trier.de/db/journals/ml/"),
        # page 3 continues the table without a header, then tier B starts
        C(3, 89.0, 470.0, "4", h),
        C(3, 135.6, 470.0, " TON", h),
        *_words(3, 249.7, 476.9, "IEEE Transactions on Networking"),
        *_words(3, 219.2, 464.1, "（原 IEEE/ACM Transactions on Networking）"),
        C(3, 482.0, 470.0, " IEEE", h),
        C(3, 526.2, 470.0, " http://dblp.uni-trier.de/db/journals/ton/"),
        C(3, 71.9, 420.0, "二、", 15.95),
        C(3, 103.6, 420.0, "B", 15.95),
        C(3, 118.1, 420.0, " 类", 15.95),
        C(3, 80.8, 380.0, "序号", h),
        C(3, 124.3, 380.0, " 期刊简称", h),
        C(3, 299.6, 380.0, " 期刊全称", h),
        C(3, 477.4, 380.0, " 出版社", h),
        C(3, 637.2, 380.0, " 网址", h),
        C(3, 89.0, 358.0, "1", h),
        C(3, 133.0, 358.0, " HCC", h),
        *_words(3, 260.0, 358.0, "High-Confidence Computing"),
        C(3, 478.0, 358.0, " Elsevier", h),
        C(3, 526.2, 364.0, " https://www.journals.elsevier.com/high-confidence-"),
        C(3, 526.2, 352.0, " computing"),
        # page 4: conferences; header labels in two runs; a two-run row number; wrapped short name and URL
        C(4, 266.6, 504.3, "中国计算机学会推荐国际学术会议", 23.05),
        C(4, 70.4, 427.3, "一、", 15.95),
        C(4, 102.1, 427.3, "A", 15.95),
        C(4, 116.6, 427.3, " 类", 15.95),
        C(4, 85.7, 371.6, "序号", h),
        C(4, 155.8, 371.6, " 会议", h),
        C(4, 177.7, 371.6, "简称", h),
        C(4, 343.2, 371.6, " 会议", h),
        C(4, 365.3, 371.6, "全称", h),
        C(4, 508.6, 371.6, " 出版社", h),
        C(4, 656.3, 371.6, " 网址", h),
        C(4, 88.7, 349.0, "1", h),
        C(4, 94.2, 349.0, "4", h),
        C(4, 141.6, 355.3, " SIG", h),
        C(4, 159.2, 355.3, "-", h),
        C(4, 128.4, 342.7, " METRICS", h),
        *_words(4, 202.4, 355.2, "International Conference on Measurement"),
        *_words(4, 287.8, 343.2, "of Computer Systems"),
        C(4, 489.2, 349.0, " ACM", h),
        C(4, 539.6, 355.2, " http://dblp.uni-"),
        C(4, 539.6, 343.2, " trier.de/db/conf/sigmetrics/"),
        C(4, 88.7, 323.0, "15", h),
        C(4, 138.2, 323.0, " PACT", h),
        *_words(4, 212.9, 329.5, "International Conference on Parallel Architectures"),
        *_words(4, 275.9, 317.3, "and Compilation Techniques"),
        C(4, 488.4, 329.6, " IEEE/", h),
        C(4, 489.2, 317.0, " ACM", h),
        C(4, 539.6, 323.5, " http://dblp.uni-trier.de/db/conf/IEEEpact/index.html"),
    ]
    return chunks


@pytest.fixture
def entries() -> list[CcfEntry]:
    return parse_ccf_official_chunks(synthetic_chunks())


def test_parse_synthetic_layout(entries):
    got = [(e.kind, e.tier, e.number, e.abbr, e.name, e.publisher, e.dblp) for e in entries]
    assert got == [
        (
            "journal",
            "A",
            1,
            "TPAMI",
            "IEEE Transactions on Pattern Analysis and Machine Intelligence",
            "IEEE",
            "journals/pami",
        ),
        ("journal", "A", 2, "JMLR", "Journal of Machine Learning Research", "Microtome", None),
        ("journal", "A", 3, None, "Machine Learning", "Springer", "journals/ml"),
        ("journal", "A", 4, "TON", "IEEE Transactions on Networking", "IEEE", "journals/ton"),
        ("journal", "B", 1, "HCC", "High-Confidence Computing", "Elsevier", None),
        (
            "conference",
            "A",
            14,
            "SIG-METRICS",
            "International Conference on Measurement of Computer Systems",
            "ACM",
            "conf/sigmetrics",
        ),
        (
            "conference",
            "A",
            15,
            "PACT",
            "International Conference on Parallel Architectures and Compilation Techniques",
            "IEEE/ACM",
            "conf/ieeepact",
        ),
    ]
    assert all(e.field == "人工智能" for e in entries if e.kind == "journal")
    ton = next(e for e in entries if e.abbr == "TON")
    assert ton.former_name == "IEEE/ACM Transactions on Networking"
    hcc = next(e for e in entries if e.abbr == "HCC")
    assert hcc.url == "https://www.journals.elsevier.com/high-confidence-computing"
    assert entries[1].url is None


def test_dblp_key_normalisation():
    assert dblp_key("http://dblp.uni-trier.de/db/conf/iclr/index.html") == "conf/iclr"
    assert dblp_key("https://dblp.org/db/journals/pami/") == "journals/pami"
    assert dblp_key("https://dblp.uni-trier.de/search?q=NCMMSC") is None
    assert dblp_key(None) is None


def test_sanity_check_rejects_a_changed_layout(entries):
    with pytest.raises(VenueImportError) as exc:
        check_entries(entries)
    assert "too_few" in exc.value.details


def test_find_official_pdf_link():
    html = """
    <a href="/other.pdf">Something else</a>
    <a href="https://evil.example.org/x.pdf" title="第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）">x</a>
    <a href="/ccf/contentcore/resource/download?ID=OLD" title="第六版中国计算机学会推荐国际学术会议和期刊目录">6</a>
    <a href="/ccf/contentcore/resource/download?ID=DRAFT" title="第七版中国计算机学会推荐国际学术会议和期刊目录（征求意见稿）">d</a>
    <a href="https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=FINAL"
       title="第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）"><img src="pdf.png">下载</a>
    """
    assert find_official_pdf_link(html) == "https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=FINAL"
    assert find_official_pdf_link("<a href='/x'>nothing</a>") is None
    relative = (
        '<a href="/ccf/contentcore/resource/download?ID=R">第七版中国计算机学会推荐国际学术会议和期刊目录</a>'
    )
    assert find_official_pdf_link(relative, CCF_LANDING_URL) == (
        "https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=R"
    )


def _rec(**kw) -> RankRecord:
    base = {"system": "ccf", "edition": "7th-2026", "retrieved_at": NOW, "license": "MIT"}
    return RankRecord(**{**base, **kw})


def test_reconcile_official_wins_and_enriches(entries):
    others = [
        _rec(  # OpenAlex journal, matched by name: adds the ISSN
            name="IEEE Transactions on Pattern Analysis and Machine Intelligence",
            issn="0162-8828",
            tier="A",
            source="https://api.openalex.org/sources?filter=listed_in:ccf-a",
            license="CC0-1.0",
            venue_type=VenueType.JOURNAL,
        ),
        _rec(  # ccf-deadlines conference with another tier, matched by dblp key
            name="SIGMETRICS",
            abbr="SIGMETRICS",
            tier="B",
            source=CCFDDL_ALLCONF_URL,
            venue_type=VenueType.CONFERENCE,
            extra={"dblp": "sigmetrics"},
        ),
        _rec(
            name="Some Workshop",
            abbr="SW",
            tier="C",
            source=CCFDDL_ALLCONF_URL,
            venue_type=VenueType.CONFERENCE,
        ),
        _rec(
            name="SIGMETRICS",
            abbr="SIGMETRICS",
            system="core",
            edition="ccfddl",
            tier="A",
            source=CCFDDL_ALLCONF_URL,
        ),
    ]
    records, report = reconcile(entries, others, pdf_url=CCF7_PDF_URL, retrieved_at=NOW)
    official = [r for r in records if (r.extra or {}).get("official")]
    assert len(official) == len(entries)
    pami = next(r for r in official if r.abbr == "TPAMI")
    assert pami.issn == "0162-8828" and pami.source == CCF7_PDF_URL and "CC0-1.0" in (pami.license or "")
    sig = next(r for r in official if r.abbr == "SIG-METRICS")
    assert sig.tier == "A" and sig.extra["dblp"] == "conf/sigmetrics"
    assert [(c.official_tier, c.other_tier) for c in report.tier_conflicts] == [("A", "B")]
    assert report.unconfirmed == ["SW"]
    unconfirmed = next(r for r in records if r.abbr == "SW")
    assert unconfirmed.extra["unconfirmed"] is True
    assert any(r.system == "core" for r in records)
    assert report.matched == 2 and report.official_only == len(entries) - 2


def _mock_open_sources(mock: respx.MockRouter) -> None:
    lists_payload = json.loads((FIXTURES / "openalex.source-lists.ccf.json").read_text(encoding="utf-8"))
    mock.get(f"{OPENALEX_BASE}/source-lists").mock(return_value=httpx.Response(200, json=lists_payload))
    mock.get(f"{OPENALEX_BASE}/sources").mock(
        return_value=httpx.Response(200, json={"meta": {"count": 0}, "results": []})
    )
    allconf = [
        {
            "title": "SIGMETRICS",
            "description": "SIGMETRICS",
            "rank": {"ccf": "B", "core": "A"},
            "dblp": "sigmetrics",
        },
        {"title": "XYZ", "description": "Unofficial Conference", "rank": {"ccf": "C"}, "dblp": "xyz"},
    ]
    mock.get(CCFDDL_ALLCONF_URL).mock(return_value=httpx.Response(200, json=allconf))


@pytest.fixture
def fake_pdf(monkeypatch):
    monkeypatch.setattr(ccf, "_chunks_from_pdf", lambda data: synthetic_chunks())
    monkeypatch.setattr(ccf, "_EXPECTED_MIN", {})


async def test_download_ccf_official_with_enrichment(orange_home, fake_pdf):
    page = '<a href="/ccf/contentcore/resource/download?ID=NEW" title="第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）">x</a>'
    pdf_url = "https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=NEW"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text=page))
        mock.get(pdf_url).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    report = outcome.report
    assert report.official and report.link_from_page and report.pdf_url == pdf_url
    assert report.checksum_matches_pinned is False
    assert report.counts == {"journal-A": 4, "journal-B": 1, "conference-A": 2}
    ccf_result = next(r for r in outcome.results if r.system == "ccf")
    codes = {w.code for w in ccf_result.warnings}
    assert {"ccf_pdf_changed", "ccf_tier_conflicts", "ccf_unconfirmed"} <= codes
    assert all(w.text("zh-CN") for w in ccf_result.warnings)
    assert json.loads(report_path().read_text(encoding="utf-8"))["pdf_url"] == pdf_url
    records = read_records(Path(ccf_result.path))
    assert {r.tier for r in records if r.abbr == "SIG-METRICS"} == {"A"}
    assert [r.tier for r in lookup_rank("PACT", systems=["ccf"])] == ["A"]
    assert set(report.hosts) == {"www.ccf.org.cn", "api.openalex.org", "ccfddl.com"}


async def test_download_ccf_uses_the_pinned_url_without_a_link(orange_home, fake_pdf):
    with respx.mock(assert_all_called=True) as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html>moved</html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert outcome.report.pdf_url == CCF7_PDF_URL and not outcome.report.link_from_page


async def test_download_ccf_falls_back_to_open_sources(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(503))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"<html>not a pdf</html>"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert not outcome.report.official and outcome.report.official_error
    ccf_result = next(r for r in outcome.results if r.system == "ccf")
    assert "ccf_official_unavailable" in {w.code for w in ccf_result.warnings}
    assert [r.tier for r in lookup_rank("SIGMETRICS", systems=["ccf"])] == ["B"]


async def test_download_ccf_fails_when_nothing_is_available(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(side_effect=httpx.ConnectError("offline"))
        mock.get(CCF7_PDF_URL).mock(side_effect=httpx.ConnectError("offline"))
        mock.get(f"{OPENALEX_BASE}/source-lists").mock(side_effect=httpx.ConnectError("offline"))
        async with httpx.AsyncClient() as client:
            with pytest.raises(VenueImportError):
                await download_ccf(client, delay_s=0, ccfddl=False)


@pytest.mark.skipif(
    not os.environ.get("ORANGE_CCF_PDF"), reason="set ORANGE_CCF_PDF to a local copy of the list"
)
def test_parse_the_official_pdf():
    from orange_core.venues.ccf import CCF7_PDF_SHA256, parse_ccf_official_pdf

    data = Path(os.environ["ORANGE_CCF_PDF"]).read_bytes()
    entries = parse_ccf_official_pdf(data)
    by = {(e.kind, e.abbr): e for e in entries}
    assert by[("conference", "ICLR")].tier == "A"
    assert by[("conference", "IJCAI")].tier == "B"
    if __import__("hashlib").sha256(data).hexdigest() == CCF7_PDF_SHA256:
        counts = check_entries(entries)
        assert counts == {
            "journal-A": 37,
            "journal-B": 113,
            "journal-C": 145,
            "conference-A": 58,
            "conference-B": 132,
            "conference-C": 196,
        }
