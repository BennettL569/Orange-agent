"""The official CCF list downloader (orange_core.venues.ccf). The real PDF is never bundled: the parser is
tested on synthetic positioned text that mimics its layout and on a small recorded excerpt of the real
file's text runs (``fixtures/ccf7-excerpt.json``: the title page and the first rows of two tables);
``ORANGE_CCF_PDF=<path>`` additionally parses a local copy of the official file and checks its totals."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.i18n import t
from orange_core.venues import ccf
from orange_core.venues.ccf import (
    CCF7_PDF_URL,
    CCF_LANDING_URL,
    CcfEntry,
    Chunk,
    check_entries,
    dblp_key,
    download_ccf,
    find_official_pdf,
    find_official_pdf_link,
    import_ccf_file,
    official_edition,
    parse_ccf_official_chunks,
    reconcile,
    report_path,
    title_year,
)
from orange_core.venues.errors import CcfSiteRefused, VenueImportError
from orange_core.venues.importers import (
    CCF_EDITION,
    CCFDDL_ALLCONF_URL,
    OPENALEX_BASE,
    RankRecord,
    imports_dir,
    list_imports,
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
async def test_parse_the_official_pdf():
    """The pinned file (SHA-256 271b630b…) parses to journals 37/113/145 and conferences 58/132/196
    (681 entries), as docs/dev/VENUES.md §4 states; every section is numbered 1..n without a gap.
    ``import_ccf_file`` stores the same 681 records as the official pinned list."""
    from orange_core.venues.ccf import CCF7_PDF_SHA256, _chunks_from_pdf, parse_ccf_official_pdf

    data = _read_bytes(Path(os.environ["ORANGE_CCF_PDF"]))
    entries = parse_ccf_official_pdf(data)
    by = {(e.kind, e.abbr): e for e in entries}
    assert by[("conference", "ICLR")].tier == "A"
    assert by[("conference", "IJCAI")].tier == "B"
    sections: dict[tuple[str, str, str], list[int]] = {}
    for e in entries:
        sections.setdefault((e.field, e.kind, e.tier), []).append(e.number)
    assert all(sorted(n) == list(range(1, len(n) + 1)) for n in sections.values())
    if __import__("hashlib").sha256(data).hexdigest() == CCF7_PDF_SHA256:
        assert title_year(_chunks_from_pdf(data)) == 2026
        assert len(sections) == 60 and len(entries) == 681
        counts = check_entries(entries)
        assert counts == {
            "journal-A": 37,
            "journal-B": 113,
            "journal-C": 145,
            "conference-A": 58,
            "conference-B": 132,
            "conference-C": 196,
        }
        names = {e.abbr: e.name for e in entries}
        assert names["JACM"] == "Journal of the ACM"
        assert names["Proc. IEEE"] == "Proceedings of the IEEE"
        assert names["NAACL"].endswith("Chapter of the Association for Computational Linguistics")
        assert names["TACL"] == "Transactions of the Association for Computational Linguistics"
        assert names["Euro-Par"] == "European Conference on Parallel and Distributed Computing"
        assert names["CAVW"] == "Computer animation & virtual worlds"
        assert "ICSOC" in names  # printed as two runs, ``I`` and ``CSOC``
        outcome = await import_ccf_file(data, client=None)
        assert outcome.report.user_file and outcome.report.checksum_matches_pinned is True
        assert outcome.report.edition == CCF_EDITION
        ccf_result = next(r for r in outcome.results if r.system == "ccf")
        assert ccf_result.count == 681
        assert all((r.extra or {}).get("official") for r in read_records(Path(ccf_result.path)))
        for query in ("Journal of the ACM", "ICSOC", "PACMPL", "JCOMPLEXITY"):
            assert len(lookup_rank(query)) == 1, query


# ----------------------------------------------------------------------------- recorded excerpt

EXCERPT = Path(__file__).resolve().parent / "fixtures" / "ccf7-excerpt.json"


def test_recorded_excerpt_of_the_official_pdf_parses_exactly():
    data = json.loads(EXCERPT.read_text(encoding="utf-8"))
    chunks = [Chunk(page=p, x=x, y=y, size=size, text=text) for p, x, y, size, text in data["chunks"]]
    entries = parse_ccf_official_chunks(chunks)
    assert [e.model_dump() for e in entries] == data["expected"]
    assert title_year(chunks) == 2026
    rows = [(e.kind, e.tier, e.number, e.abbr, e.dblp) for e in entries]
    assert rows[:4] == [
        ("journal", "A", 1, "TOCS", "journals/tocs"),
        ("journal", "A", 2, "TOS", "journals/tos"),
        ("journal", "A", 3, "TCAD", "journals/tcad"),
        ("journal", "A", 4, "TC", "journals/tc"),
    ]
    assert [r[3] for r in rows[4:]] == ["PPoPP", "FAST", "DAC", "HPCA", "MICRO", "SC"]
    by = {e.abbr: e for e in entries}
    # names wrapped over two lines are joined; publishers stay out of the name
    assert by["TCAD"].name == "IEEE Transactions on Computer-Aided Design of Integrated Circuits and Systems"
    assert by["PPoPP"].name == "ACM SIGPLAN Symposium on Principles & Practice of Parallel Programming"
    assert by["MICRO"].publisher == "IEEE/ACM" and by["PPoPP"].dblp == "conf/ppopp"
    assert {e.field for e in entries} == {"计算机体系结构/并行与分布计算/存储系统"}


# ----------------------------------------------------------------------------- edition, hosts


def test_official_edition_label():
    assert official_edition(7, 2026) == "7th-2026"
    assert official_edition(7, None) == "7th-2026"
    assert official_edition(None, 2026) == "7th-2026"
    assert official_edition(8, 2027) == "8th-2027"
    assert official_edition(8, None) == "8th"
    assert official_edition(None, 2028) == "2028"
    assert official_edition(None, None, pinned_file=True) == "7th-2026"
    with pytest.raises(VenueImportError):
        official_edition(None, None)
    page = (
        '<a href="/ccf/contentcore/resource/download?ID=7" title="第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）">7</a>'
        '<a href="/ccf/contentcore/resource/download?ID=8" title="第八版中国计算机学会推荐国际学术会议和期刊目录（正式版）">8</a>'
    )
    url, text = find_official_pdf(page) or ("", "")
    assert url.endswith("ID=8") and "第八版" in text


async def test_a_new_edition_is_stored_under_its_own_label(orange_home, fake_pdf):
    page = '<a href="/ccf/contentcore/resource/download?ID=EIGHT" title="第八版中国计算机学会推荐国际学术会议和期刊目录（正式版）">8</a>'
    pdf_url = "https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=EIGHT"
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text=page))
        mock.get(pdf_url).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert outcome.report.edition == "8th"
    official = next(r for r in outcome.results if r.system == "ccf" and r.edition == "8th")
    assert "ccf_new_edition" in {w.code for w in official.warnings}
    assert all(r.edition == "8th" for r in read_records(Path(official.path)) if (r.extra or {}).get("official"))
    assert report_path(edition="8th").is_file() and not report_path().exists()
    # the 7th edition label is never used for the new list's official entries
    assert [r.edition for r in lookup_rank("PACT", systems=["ccf"])] == ["8th"]


async def test_a_redirect_to_an_unnamed_host_is_refused(orange_home, fake_pdf):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html>moved</html>"))
        mock.get(CCF7_PDF_URL).mock(
            return_value=httpx.Response(302, headers={"Location": "https://files.example.net/ccf.pdf"})
        )
        elsewhere = mock.get("https://files.example.net/ccf.pdf").mock(
            return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic")
        )
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert not elsewhere.called
    assert not outcome.report.official and "files.example.net" in (outcome.report.official_error or "")
    ccf_result = next(r for r in outcome.results if r.system == "ccf")
    assert "ccf_official_unavailable" in {w.code for w in ccf_result.warnings}


async def test_the_contact_email_goes_to_openalex_only(orange_home, fake_pdf):
    with respx.mock() as mock:
        landing = mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        pdf = mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            await download_ccf(client, delay_s=0, mailto="someone@example.org")
        calls = {str(c.request.url).split("?")[0]: c.request.headers["User-Agent"] for c in mock.calls}
    assert "someone@example.org" not in landing.calls.last.request.headers["User-Agent"]
    assert "someone@example.org" not in pdf.calls.last.request.headers["User-Agent"]
    assert "someone@example.org" not in calls[CCFDDL_ALLCONF_URL]
    assert "someone@example.org" in calls[f"{OPENALEX_BASE}/source-lists"]


async def test_openalex_can_be_left_out(orange_home, fake_pdf):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0, openalex=False)
        hosts = {c.request.url.host for c in mock.calls}
    assert "api.openalex.org" not in hosts and "api.openalex.org" not in outcome.report.hosts
    assert outcome.report.official


# ----------------------------------------------------------------------------- refusal and storage


@pytest.mark.parametrize(
    ("status", "content", "cause"),
    [
        (403, b"<html>challenge</html>", "refused"),
        (200, b"<html>not a pdf</html>", "refused"),
        (200, b"\xef\xbb\xbf <html>challenge</html>", "refused"),
        (503, b"busy", "other"),
        (200, b"not a pdf at all", "other"),
    ],
)
async def test_a_refused_download_names_the_cause_and_the_way_out(
    orange_home, fake_pdf, status, content, cause
):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html>moved</html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(status, content=content))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert not outcome.report.official and outcome.report.official_error
    ccf_result = next(r for r in outcome.results if r.system == "ccf")
    warning = next(w for w in ccf_result.warnings if w.code == "ccf_official_unavailable")
    assert warning.params["cause"] == cause
    assert warning.params["url"] == CCF_LANDING_URL
    for locale in ("en", "zh-CN"):
        text = warning.text(locale)
        assert CCF_LANDING_URL in text and "--file" in text


async def test_refused_site_and_open_sources_down_raise_ccf_site_refused(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(403))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        mock.get(f"{OPENALEX_BASE}/source-lists").mock(side_effect=httpx.ConnectError("offline"))
        async with httpx.AsyncClient() as client:
            with pytest.raises(CcfSiteRefused) as exc:
                await download_ccf(client, delay_s=0, ccfddl=False)
    assert exc.value.details == {"url": CCF_LANDING_URL, "status": 403}
    assert exc.value.http_status == 502 and "403" in exc.value.message
    for locale in ("en", "zh-CN"):
        text = t("errors.venues.ccf_site_refused", locale, **exc.value.details)
        assert CCF_LANDING_URL in text and "--file" in text
    assert not imports_dir().exists() or list_imports() == []


async def test_refused_site_and_empty_open_data_raise_ccf_site_refused(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        mock.get(f"{OPENALEX_BASE}/source-lists").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{OPENALEX_BASE}/sources").mock(
            return_value=httpx.Response(200, json={"meta": {"count": 0}, "results": []})
        )
        mock.get(CCFDDL_ALLCONF_URL).mock(return_value=httpx.Response(200, json=[]))
        async with httpx.AsyncClient() as client:
            with pytest.raises(CcfSiteRefused):
                await download_ccf(client, delay_s=0)
    assert not imports_dir().exists() or list_imports() == []


async def test_official_download_replaces_stored_open_entries_without_duplicates(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        _mock_open_sources(mock)
        mock.get(f"{OPENALEX_BASE}/sources").mock(
            return_value=httpx.Response(
                200,
                json={
                    "meta": {"count": 1},
                    "results": [
                        {
                            "id": "https://openalex.org/S1",
                            "display_name": "Machine Learning",
                            "issn_l": "0885-6125",
                            "issn": ["0885-6125", "1573-0565"],
                            "listed_in": ["ccf-a"],
                            "host_organization_name": "Springer",
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as client:
            fallback = await download_ccf(client, delay_s=0)
    assert not fallback.report.official
    path = Path(next(r for r in fallback.results if r.system == "ccf").path)
    stored = read_records(path)
    assert stored and not any((r.extra or {}).get("official") for r in stored)
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert outcome.report.official
    records = read_records(path)
    ccf_records = [r for r in records if r.system == "ccf"]
    # 7 official entries + the one open conference without an official match; nothing stored twice
    assert len(ccf_records) == 8
    sig_tiers = [
        r.tier for r in ccf_records if "sigmetrics" in str((r.extra or {}).get("dblp", "")).lower()
    ]
    assert sig_tiers == ["A"]
    ml = next(r for r in ccf_records if r.name == "Machine Learning")
    assert ml.extra["official"] and ml.tier == "A"
    assert (ml.issn, ml.eissn) == ("0885-6125", "1573-0565")  # the stored open ISSN survived
    xyz = next(r for r in ccf_records if r.abbr == "XYZ")
    assert xyz.extra["unconfirmed"] is True and not xyz.extra.get("official")
    assert any(r.system == "core" for r in outcome.results)
    assert [r.tier for r in lookup_rank("PACT", systems=["ccf"])] == ["A"]


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


async def test_a_refused_download_keeps_the_stored_official_list(orange_home, fake_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            first = await download_ccf(client, delay_s=0)
    assert first.report.official
    path = Path(next(r for r in first.results if r.system == "ccf").path)
    data_before = _read_bytes(path)
    report_before = _read_bytes(report_path())
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(403))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            second = await download_ccf(client, delay_s=0)
    assert _read_bytes(path) == data_before
    assert _read_bytes(report_path()) == report_before
    kept = second.results[0]
    assert kept.system == "ccf" and kept.edition == CCF_EDITION
    assert kept.count == 0 and kept.total == len(read_records(path)) and kept.replaced == 0
    assert kept.retrieved_at == first.report.retrieved_at
    warning = next(w for w in kept.warnings if w.code == "ccf_official_kept")
    assert warning.params["cause"] == "refused"
    assert warning.params["edition"] == CCF_EDITION
    assert warning.params["url"] == CCF_LANDING_URL
    for locale in ("en", "zh-CN"):
        text = warning.text(locale)
        assert CCF_LANDING_URL in text and "--file" in text
    assert second.report.official and second.report.official_error
    assert second.report.edition == CCF_EDITION
    core = next(r for r in second.results if r.system == "core")
    assert core.count > 0 and read_records(Path(core.path))
    assert [r.tier for r in lookup_rank("PACT", systems=["ccf"])] == ["A"]


# ----------------------------------------------------------------------------- dblp matching rules


@pytest.mark.parametrize("conf_dblp", ["conf/www", None])
def test_dblp_matching_is_kind_aware(conf_dblp):
    """A conference dblp key must not match a journal of the same short key (WWW)."""
    journal = CcfEntry(
        kind="journal", tier="B", field="F", number=1, name="World Wide Web", abbr="WWW", dblp="journals/www", page=1
    )
    conference = CcfEntry(
        kind="conference", tier="A", field="F", number=1, name="The Web Conference", abbr="WWW", dblp=conf_dblp, page=1
    )
    open_conf = _rec(
        name="The Web Conference",
        abbr="WWW",
        tier="A",
        source=CCFDDL_ALLCONF_URL,
        venue_type=VenueType.CONFERENCE,
        extra={"dblp": "www"},
    )
    records, report = reconcile([journal, conference], [open_conf], pdf_url=CCF7_PDF_URL, retrieved_at=NOW)
    official = [r for r in records if (r.extra or {}).get("official")]
    enriched = [r for r in official if r.extra.get("enriched_from")]
    assert len(enriched) == 1
    assert enriched[0].name == "The Web Conference" and enriched[0].tier == "A"
    assert report.tier_conflicts == []


def test_an_ambiguous_dblp_key_falls_through_to_abbreviation():
    """CCS (A) and AsiaCCS (C) share conf/ccs: each open record matches its own entry, no conflict."""
    ccs = CcfEntry(
        kind="conference", tier="A", field="F", number=1,
        name="ACM Conference on Computer and Communications Security", abbr="CCS", dblp="conf/ccs", page=1,
    )
    asiaccs = CcfEntry(
        kind="conference", tier="C", field="F", number=2,
        name="ACM Asia Conference on Computer and Communications Security", abbr="AsiaCCS", dblp="conf/ccs", page=1,
    )
    open_ccs = _rec(
        name="CCS", abbr="CCS", tier="A", source=CCFDDL_ALLCONF_URL, venue_type=VenueType.CONFERENCE, extra={"dblp": "ccs"}
    )
    open_asia = _rec(
        name="AsiaCCS", abbr="AsiaCCS", tier="C", source=CCFDDL_ALLCONF_URL, venue_type=VenueType.CONFERENCE, extra={"dblp": "ccs"}
    )
    records, report = reconcile([ccs, asiaccs], [open_ccs, open_asia], pdf_url=CCF7_PDF_URL, retrieved_at=NOW)
    assert report.tier_conflicts == []
    by_abbr = {r.abbr: r for r in records if (r.extra or {}).get("official")}
    assert by_abbr["CCS"].tier == "A" and by_abbr["CCS"].extra.get("enriched_from")
    assert by_abbr["AsiaCCS"].tier == "C" and by_abbr["AsiaCCS"].extra.get("enriched_from")


# ----------------------------------------------------------------------------- parser crash / CORE-only


async def test_a_parser_crash_falls_back_to_the_open_sources(orange_home, monkeypatch):
    monkeypatch.setattr(ccf, "_chunks_from_pdf", lambda data: [Chunk(page=1, x=90.0, y=400.0, size=11.0, text="7" * 5000)])
    monkeypatch.setattr(ccf, "_EXPECTED_MIN", {})
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4 synthetic"))
        _mock_open_sources(mock)
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0)
    assert not outcome.report.official and outcome.report.official_error
    warning = next(
        w for r in outcome.results if r.system == "ccf" for w in r.warnings if w.code == "ccf_official_unavailable"
    )
    assert warning.params["cause"] == "other"


async def test_refusal_warning_is_shown_when_only_core_records_remain(orange_home):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        mock.get(CCFDDL_ALLCONF_URL).mock(
            return_value=httpx.Response(200, json=[{"title": "X", "description": "X", "rank": {"core": "A"}}])
        )
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0, openalex=False)
    assert not outcome.report.official
    assert len(outcome.results) == 1 and outcome.results[0].system == "core"
    assert "ccf_official_unavailable" in {w.code for w in outcome.results[0].warnings}


# ----------------------------------------------------------------------------- names, short names, matching


def _table_row(cells: list[Chunk]) -> CcfEntry:
    """One conference row (number at y = 400) under a header like the official one."""
    head = [
        C(1, 266, 520, "中国计算机学会推荐国际学术会议", 23.0),
        C(1, 71, 480, "一、A 类", 16.0),
        *(
            C(1, x, 450, f" {label}")
            for x, label in ((90, "序号"), (135, "会议简称"), (265, "会议全称"), (470, "出版社"), (560, "网址"))
        ),
        C(1, 95, 400, "1"),
    ]
    (entry,) = parse_ccf_official_chunks([*head, *cells])
    return entry


def test_a_name_that_ends_with_its_publisher_stays_whole():
    row = _table_row(
        [C(1, 140, 400, " JACM"), *_words(1, 250, 400, "Journal of the ACM"), C(1, 475, 400, " ACM")]
    )
    assert (row.name, row.publisher) == ("Journal of the ACM", "ACM")
    # the last word on a line of its own still belongs to an unfinished name
    row = _table_row([*_words(1, 250, 406, "Proceedings of the"), C(1, 280, 394, " IEEE"), C(1, 475, 400, " IEEE")])
    assert row.name == "Proceedings of the IEEE"
    # half of a wrapped publisher is not the publisher
    row = _table_row(
        [
            *_words(1, 230, 406, "Transactions of the Association"),
            C(1, 280, 394, " Linguistics"),
            C(1, 470, 406, " Association"),
            C(1, 470, 394, " Linguistics"),
        ]
    )
    assert row.name == "Transactions of the Association Linguistics"
    # a stray copy of the publisher under a finished name (Euro-Par in the official file)
    row = _table_row(
        [*_words(1, 230, 406, "European Conference on Computing"), C(1, 280, 394, " Springer"), C(1, 475, 400, " Springer")]
    )
    assert (row.name, row.publisher) == ("European Conference on Computing", "Springer")


def test_a_word_printed_as_two_runs_is_joined():
    size = 11.0
    ends = 140.0 + 0.333 * size  # where the glyph "I" ends in Times
    row = _table_row([C(1, 140, 400, " I", size), C(1, ends, 400, "CSOC", size), *_words(1, 250, 400, "A Name")])
    assert row.abbr == "ICSOC"
    row = _table_row([C(1, 140, 400, " I", size), C(1, ends + 2.7, 400, "CSOC", size), *_words(1, 250, 400, "A Name")])
    assert row.abbr == "I CSOC"  # a real space


def _entry(kind: str, abbr: str, name: str, tier: str, **kw) -> CcfEntry:
    return CcfEntry(kind=kind, tier=tier, number=1, abbr=abbr, name=name, page=1, **kw)


COLLISIONS = [
    _entry("journal", "CC", "Computer Communications", "C"),
    _entry("journal", "CC", "Computational Complexity", "B"),
    _entry("conference", "FSE", "Fast Software Encryption", "B"),
    _entry("conference", "FSE", "Foundations of Software Engineering", "A"),
    _entry("journal", "WWW", "World Wide Web", "B"),
    _entry("conference", "WWW", "The Web Conference", "A"),
    _entry("conference", "ICLR", "International Conference on Learning Representations", "A"),
]


@pytest.mark.parametrize(
    ("record", "matched"),
    [
        ({"name": "Computational Complexity", "abbr": "CC"}, "Computational Complexity"),
        ({"name": "Foundations of Software Engineering", "abbr": "FSE"}, "Foundations of Software Engineering"),
        ({"name": "The Web Conference", "abbr": "WWW"}, "The Web Conference"),
        ({"name": "ICLR"}, "International Conference on Learning Representations"),
        ({"name": "Learning Representations", "abbr": "ICLR"}, "International Conference on Learning Representations"),
        ({"name": "FSE", "venue_type": VenueType.CONFERENCE}, None),  # two venues: never a guess
        ({"name": "WWW"}, None),  # a journal and a conference
        ({"name": "WWW", "venue_type": VenueType.CONFERENCE}, "The Web Conference"),
        ({"name": "The Web Conference", "venue_type": VenueType.JOURNAL}, None),
    ],
)
def test_a_shared_short_name_never_gives_another_venues_tier(record, matched):
    base = {"system": "ccf", "tier": "A", "edition": CCF_EDITION, "source": "csv:x", "retrieved_at": NOW}
    rec = RankRecord(**{**base, "issn": "1016-3328", **record})
    records, report = reconcile(COLLISIONS, [rec], pdf_url="u", retrieved_at=NOW)
    assert [r.name for r in records if (r.extra or {}).get("official") and r.issn] == ([matched] if matched else [])
    assert len(report.unconfirmed) == (0 if matched else 1)


def test_a_page_with_thousands_of_rows_is_parsed_quickly():
    chunks = [
        c
        for i in range(5000)
        for c in (C(1, 90, 1e6 - 20 * i, "序号"), C(1, 90, 1e6 - 20 * i - 10, str(i % 90 + 1)))
    ]
    start = time.perf_counter()
    parse_ccf_official_chunks(chunks)
    assert time.perf_counter() - start < 5  # about 0.02 s; the cubic version needed many minutes


async def test_core_ranks_alone_never_touch_a_stored_official_list(orange_home, fake_pdf):
    with respx.mock(assert_all_called=False) as mock:
        _mock_open_sources(mock)
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(404))
        mock.get(url__startswith="https://www.ccf.org.cn/").mock(return_value=httpx.Response(200, content=b"%PDF-1.7"))
        async with httpx.AsyncClient() as client:
            assert (await download_ccf(client, delay_s=0)).report.official
    before = _read_bytes(report_path())
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith="https://www.ccf.org.cn/").mock(return_value=httpx.Response(403))
        mock.get(CCFDDL_ALLCONF_URL).mock(
            return_value=httpx.Response(200, json=[{"title": "X", "description": "X", "rank": {"core": "A"}}])
        )
        async with httpx.AsyncClient() as client:
            outcome = await download_ccf(client, delay_s=0, openalex=False)
    assert outcome.report.official and _read_bytes(report_path()) == before
    codes = {w.code for r in outcome.results for w in r.warnings}
    assert "ccf_official_kept" in codes and "ccf_official_unavailable" not in codes
