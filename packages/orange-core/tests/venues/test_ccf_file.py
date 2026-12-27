"""Importing the official CCF list from a PDF the user saved (orange_core.venues.ccf.import_ccf_file).

The parser runs on a real synthetic PDF built by :func:`ccf_pdf` (320 rows laid out like the official
list; never the real file, which is not bundled). ``ORANGE_CCF_PDF`` additionally exercises the real
file in ``test_ccf.py``."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.venues import ccf
from orange_core.venues.ccf import (
    CCF7_PDF_URL,
    CCF_LANDING_URL,
    download_ccf,
    import_ccf_file,
    report_path,
)
from orange_core.venues.errors import CcfFileRejected
from orange_core.venues.importers import (
    CCF_EDITION,
    CCFDDL_ALLCONF_URL,
    OPENALEX_BASE,
    imports_dir,
    list_imports,
    read_records,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"

COLUMNS = (90.0, 135.0, 250.0, 480.0, 530.0)
CMAP = (
    b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapName /X def\n"
    b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
    b"1 beginbfrange\n<0000> <FFFF> <0000>\nendbfrange\nendcmap\nend\nend\n"
)


def ccf_pdf(
    *,
    year: str = "2026",
    counts: dict[tuple[str, str], int] | None = None,
    extra_pages: int = 0,
) -> bytes:
    """A real (small) PDF laid out like the official list: a title page, then one table per kind and tier.
    Rows are synthetic: abbr ``JA1`` / ``CB2``, name ``Synthetic journal A 1``, dblp ``journals/ja1``."""
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
    )

    name = NameObject
    counts = dict(ccf._EXPECTED_MIN) if counts is None else counts
    writer = PdfWriter()
    cmap = DecodedStreamObject()
    cmap.set_data(CMAP)
    descendant = DictionaryObject(
        {
            name("/Type"): name("/Font"),
            name("/Subtype"): name("/CIDFontType2"),
            name("/BaseFont"): name("/Synthetic"),
            name("/CIDSystemInfo"): DictionaryObject({}),
            name("/DW"): NumberObject(500),
        }
    )
    font = writer._add_object(
        DictionaryObject(
            {
                name("/Type"): name("/Font"),
                name("/Subtype"): name("/Type0"),
                name("/BaseFont"): name("/Synthetic"),
                name("/Encoding"): name("/Identity-H"),
                name("/DescendantFonts"): ArrayObject([writer._add_object(descendant)]),
                name("/ToUnicode"): writer._add_object(cmap),
            }
        )
    )

    def add_page(runs: list[tuple[float, float, float, str]]) -> None:
        page = writer.add_blank_page(842, 595)
        page[name("/Resources")] = DictionaryObject({name("/Font"): DictionaryObject({name("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(
            "\n".join(
                f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm <{text.encode('utf-16-be').hex()}> Tj ET"
                for x, y, size, text in runs
            ).encode()
        )
        page[name("/Contents")] = writer._add_object(stream)

    title = [(200.0, 400.0, 23.0, "中国计算机学会推荐国际学术会议和期刊目录")]
    if year:
        title.append((380.0, 360.0, 16.0, f"（{year}年）"))
    add_page(title)
    for kind, word, dblp in (("journal", "期刊", "journals"), ("conference", "会议", "conf")):
        titled = False
        for index, tier in enumerate("ABC"):
            total, row = counts.get((kind, tier), 0), 0
            while row < total:
                runs: list[tuple[float, float, float, str]] = []
                if row == 0:
                    if not titled:
                        titled = True
                        runs.append((266.0, 520.0, 23.0, f"中国计算机学会推荐国际学术{word}"))
                    runs.append((71.0, 480.0, 16.0, f"{'一二三'[index]}、{tier} 类"))
                    labels = ("序号", f"{word}简称", f"{word}全称", "出版社", "网址")
                    runs += [(x, 450.0, 11.0, f" {text}") for x, text in zip(COLUMNS, labels, strict=True)]
                for line in range(min(18, total - row)):
                    row += 1
                    abbr = f"{kind[0].upper()}{tier}{row}"
                    cells = (
                        str(row),
                        f" {abbr}",
                        f" Synthetic {kind} {tier} {row}",
                        " ACM",
                        f" http://dblp.uni-trier.de/db/{dblp}/{abbr.lower()}/",
                    )
                    y = 425.0 - 20 * line
                    runs += [(x, y, 11.0, text) for x, text in zip(COLUMNS, cells, strict=True)]
                add_page(runs)
    for _ in range(extra_pages):
        writer.add_blank_page(842, 595)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture(scope="module")
def full_pdf() -> bytes:
    """The 320-row synthetic list (about 1 s to parse; built once for the module)."""
    return ccf_pdf()


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _mock_open_sources(mock: respx.MockRouter, *, with_data: bool = False) -> None:
    lists_payload = json.loads((FIXTURES / "openalex.source-lists.ccf.json").read_text(encoding="utf-8"))
    mock.get(f"{OPENALEX_BASE}/source-lists").mock(return_value=httpx.Response(200, json=lists_payload))
    sources: dict = {"meta": {"count": 0}, "results": []}
    allconf = [
        {
            "title": "SIGMETRICS",
            "description": "SIGMETRICS",
            "rank": {"ccf": "B", "core": "A"},
            "dblp": "sigmetrics",
        },
        {"title": "XYZ", "description": "Unofficial Conference", "rank": {"ccf": "C"}, "dblp": "xyz"},
    ]
    if with_data:
        sources = {
            "meta": {"count": 1},
            "results": [
                {
                    "id": "https://openalex.org/S1",
                    "display_name": "Synthetic journal A 1",
                    "issn_l": "0018-9448",
                    "issn": ["0018-9448", "1557-9654"],
                    "listed_in": ["ccf-a"],
                    "host_organization_name": "ACM",
                }
            ],
        }
        allconf = [
            {
                "title": "CB1",
                "description": "Synthetic conference B 1",
                "rank": {"ccf": "C", "core": "A"},
                "dblp": "cb1",
            },
            {"title": "XY", "description": "Unofficial Workshop", "rank": {"ccf": "C"}, "dblp": "xy"},
        ]
    mock.get(f"{OPENALEX_BASE}/sources").mock(return_value=httpx.Response(200, json=sources))
    mock.get(CCFDDL_ALLCONF_URL).mock(return_value=httpx.Response(200, json=allconf))


def _ccf_result(outcome):
    return next(r for r in outcome.results if r.system == "ccf")


# ----------------------------------------------------------------------------- the file itself


async def test_file_without_network_stores_the_official_list(orange_home, full_pdf):
    outcome = await import_ccf_file(full_pdf, client=None)
    report = outcome.report
    assert report.official and report.user_file and report.edition == CCF_EDITION
    assert report.hosts == [] and report.pdf_url is None
    assert report.pdf_bytes == len(full_pdf)
    sha = hashlib.sha256(full_pdf).hexdigest()
    assert report.pdf_sha256 == sha and report.checksum_matches_pinned is False
    result = _ccf_result(outcome)
    assert result.count == 320
    records = read_records(Path(result.path))
    assert len(records) == 320 and all((r.extra or {}).get("official") for r in records)
    assert all(r.source.startswith("pdf:sha256-") for r in records)
    assert all(r.extra.get("user_file") is True and r.extra.get("pdf_sha256") == sha for r in records)
    assert [w.code for w in result.warnings] == [
        "ccf_from_file",
        "ccf_pdf_changed",
        "ccf_enrichment_skipped",
    ]
    assert result.warnings[0].params == {"edition": CCF_EDITION, "sha256": sha, "pinned": "no"}
    assert all(w.text("zh-CN") for w in result.warnings)
    assert report_path().is_file()
    assert json.loads(report_path().read_text(encoding="utf-8"))["user_file"] is True


async def test_the_pinned_file_is_accepted_as_the_official_file(orange_home, full_pdf, monkeypatch):
    sha = hashlib.sha256(full_pdf).hexdigest()
    monkeypatch.setattr(ccf, "CCF7_PDF_SHA256", sha)
    outcome = await import_ccf_file(full_pdf, client=None)
    assert outcome.report.checksum_matches_pinned is True
    assert outcome.report.pdf_url == CCF7_PDF_URL
    result = _ccf_result(outcome)
    assert all(r.source == CCF7_PDF_URL for r in read_records(Path(result.path)))
    assert [w.code for w in result.warnings] == ["ccf_from_file", "ccf_enrichment_skipped"]
    warning = result.warnings[0]
    assert warning.params["pinned"] == "yes"
    assert "official 7th-edition file" in warning.text("en")
    assert "第七版官方文件" in warning.text("zh-CN")


async def test_file_with_a_client_asks_only_the_open_hosts(orange_home, full_pdf):
    with respx.mock(assert_all_called=True) as mock:
        _mock_open_sources(mock, with_data=True)
        async with httpx.AsyncClient() as client:
            outcome = await import_ccf_file(full_pdf, client=client, delay_s=0)
        hosts = {c.request.url.host for c in mock.calls}
    assert hosts <= {"api.openalex.org", "ccfddl.com"}
    assert "www.ccf.org.cn" not in hosts
    assert outcome.report.official and outcome.report.user_file
    assert set(outcome.report.hosts) == {"api.openalex.org", "ccfddl.com"}
    result = _ccf_result(outcome)
    records = read_records(Path(result.path))
    ja1 = next(r for r in records if r.abbr == "JA1")
    assert ja1.extra["official"] and (ja1.issn, ja1.eissn) == ("0018-9448", "1557-9654")
    cb1 = next(r for r in records if r.abbr == "CB1")
    assert cb1.tier == "B"  # the official tier wins over ccf-deadlines' C
    codes = {w.code for w in result.warnings}
    assert {"ccf_from_file", "ccf_pdf_changed", "ccf_tier_conflicts", "ccf_unconfirmed"} <= codes

    with respx.mock() as mock:
        mock.get(f"{OPENALEX_BASE}/source-lists").mock(side_effect=httpx.ConnectError("offline"))
        async with httpx.AsyncClient() as client:
            outcome = await import_ccf_file(full_pdf, client=client, delay_s=0, ccfddl=False)
    assert outcome.report.official
    result = _ccf_result(outcome)
    assert "ccf_enrichment_unavailable" in {w.code for w in result.warnings}
    records = read_records(Path(result.path))
    assert sum(1 for r in records if (r.extra or {}).get("official")) == 320


# ----------------------------------------------------------------------------- storage rules


async def test_file_after_a_refused_download_merges_without_duplicates(orange_home, full_pdf):
    with respx.mock() as mock:
        mock.get(CCF_LANDING_URL).mock(return_value=httpx.Response(403))
        mock.get(CCF7_PDF_URL).mock(return_value=httpx.Response(403))
        _mock_open_sources(mock, with_data=True)
        async with httpx.AsyncClient() as client:
            fallback = await download_ccf(client, delay_s=0)
    assert not fallback.report.official
    path = Path(_ccf_result(fallback).path)
    outcome = await import_ccf_file(full_pdf, client=None)
    assert outcome.report.official
    records = read_records(path)
    ccf_records = [r for r in records if r.system == "ccf"]
    # 320 official entries + the one open conference without an official match; nothing twice
    assert len(ccf_records) == 321
    keys = [str((r.extra or {}).get("dblp") or r.name) for r in ccf_records]
    assert len(keys) == len(set(keys))
    ja1 = next(r for r in ccf_records if r.abbr == "JA1")
    assert ja1.extra["official"] and ja1.issn == "0018-9448"  # the stored open ISSN survived
    cb1 = next(r for r in ccf_records if r.abbr == "CB1")
    assert cb1.tier == "B" and cb1.extra["dblp"] == "conf/cb1"  # one tier per venue
    xy = next(r for r in ccf_records if r.abbr == "XY")
    assert xy.extra["unconfirmed"] is True and not xy.extra.get("official")


async def test_a_refused_download_after_a_file_keeps_everything(orange_home, full_pdf):
    first = await import_ccf_file(full_pdf, client=None)
    path = Path(_ccf_result(first).path)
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
    assert kept.count == 0 and kept.total == 320 and kept.replaced == 0
    assert "ccf_official_kept" in {w.code for w in kept.warnings}
    assert second.report.official and second.report.official_error
    core = next(r for r in second.results if r.system == "core")
    assert core.count > 0 and read_records(Path(core.path))


async def test_an_older_edition_is_stored_as_its_own_list(orange_home, full_pdf, monkeypatch):
    monkeypatch.setattr(ccf, "_EXPECTED_MIN", {})
    first = await import_ccf_file(full_pdf, client=None)
    seventh_path = Path(_ccf_result(first).path)
    data_before = _read_bytes(seventh_path)
    report_before = _read_bytes(report_path())
    older = ccf_pdf(year="2022", counts={("journal", "A"): 2, ("conference", "B"): 1})
    with respx.mock(assert_all_called=False) as mock:
        async with httpx.AsyncClient() as client:
            outcome = await import_ccf_file(older, client=client, delay_s=0)
        assert not mock.calls  # no enrichment: the open data describes the 7th edition
    assert outcome.report.edition == "2022" and outcome.report.user_file
    result = _ccf_result(outcome)
    assert result.edition == "2022" and Path(result.path).name == "ccf-2022.jsonl"
    assert result.count == 3
    assert [w.code for w in result.warnings] == ["ccf_from_file", "ccf_file_edition"]
    assert _read_bytes(seventh_path) == data_before
    assert _read_bytes(report_path()) == report_before
    assert report_path(edition="2022").is_file()


# ----------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("too_large", "too_large"),
        ("not_pdf", "not_pdf"),
        ("encrypted", "encrypted"),
        ("unreadable", "unreadable"),
        ("unknown_edition", "unknown_edition"),
        ("layout", "not_ccf_list"),
        ("too_many_pages", "not_ccf_list"),
        ("digits", "not_ccf_list"),
    ],
)
async def test_a_file_that_is_not_the_list_is_refused(orange_home, monkeypatch, full_pdf, case, reason):
    if case == "too_large":
        data = b"%PDF-1.4\n" + b"x" * ccf.MAX_PDF_BYTES
    elif case == "not_pdf":
        data = b"<html>a page saved as .pdf</html>"
    elif case == "encrypted":
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(full_pdf)))
        writer.encrypt("secret", algorithm="RC4-128")
        buf = io.BytesIO()
        writer.write(buf)
        data = buf.getvalue()
    elif case == "unreadable":
        data = b"%PDF-1.4\nthis is not a real pdf body"
    elif case == "unknown_edition":
        monkeypatch.setattr(ccf, "_EXPECTED_MIN", {})
        data = ccf_pdf(year="", counts={("journal", "A"): 1})
    elif case == "layout":
        data = ccf_pdf(counts={})  # a title page, no tables: the sanity check refuses it
    elif case == "too_many_pages":
        monkeypatch.setattr(ccf, "MAX_PDF_PAGES", 1)
        data = full_pdf
    else:  # digits: a 5000-digit run in the number column crashes int() inside the table parser
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(842, 595)
        font = writer._add_object(
            DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 11 Tf 1 0 0 1 90 400 Tm (" + b"7" * 5000 + b") Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        buf = io.BytesIO()
        writer.write(buf)
        data = buf.getvalue()
    with pytest.raises(CcfFileRejected) as exc:
        await import_ccf_file(data, client=None)
    assert exc.value.http_status == 422
    assert exc.value.details == {
        "reason": reason,
        "url": CCF_LANDING_URL,
        "expected_edition": CCF_EDITION,
    }
    assert reason in exc.value.message
    assert "pypdf" not in exc.value.message.lower()
    assert "File has not been decrypted" not in exc.value.message
    assert "a page saved" not in exc.value.message
    assert not imports_dir().exists() or list_imports() == []
    assert not report_path().exists()


# ----------------------------------------------------------------------------- repeated loads


async def test_second_load_without_network_keeps_the_issns(orange_home, full_pdf):
    from orange_core.venues.ranks import attributions_for

    with respx.mock() as mock:
        _mock_open_sources(mock, with_data=True)
        async with httpx.AsyncClient() as client:
            first = await import_ccf_file(full_pdf, client=client, delay_s=0)
    path = Path(_ccf_result(first).path)
    ja1 = next(r for r in read_records(path) if r.abbr == "JA1")
    assert (ja1.issn, ja1.eissn) == ("0018-9448", "1557-9654")

    second = await import_ccf_file(full_pdf, client=None)
    records = read_records(path)
    assert len(records) == 321
    ja1 = next(r for r in records if r.abbr == "JA1")
    assert (ja1.issn, ja1.eissn) == ("0018-9448", "1557-9654")
    assert ja1.extra.get("enriched_from")
    cb1 = next(r for r in records if r.abbr == "CB1")
    assert cb1.extra.get("enriched_from")
    assert "openalex" in attributions_for(ja1)
    assert second.report.matched == first.report.matched
    assert "ccf_enrichment_skipped" in {w.code for w in _ccf_result(second).warnings}


async def test_second_load_with_open_sources_down_keeps_the_issns(orange_home, full_pdf):
    with respx.mock() as mock:
        _mock_open_sources(mock, with_data=True)
        async with httpx.AsyncClient() as client:
            first = await import_ccf_file(full_pdf, client=client, delay_s=0)
    path = Path(_ccf_result(first).path)
    with respx.mock() as mock:
        mock.get(f"{OPENALEX_BASE}/source-lists").mock(side_effect=httpx.ConnectError("offline"))
        async with httpx.AsyncClient() as client:
            second = await import_ccf_file(full_pdf, client=client, delay_s=0, ccfddl=False)
    ja1 = next(r for r in read_records(path) if r.abbr == "JA1")
    assert (ja1.issn, ja1.eissn) == ("0018-9448", "1557-9654")
    assert ja1.extra.get("enriched_from")
    assert second.report.matched == first.report.matched
    assert "ccf_enrichment_unavailable" in {w.code for w in _ccf_result(second).warnings}


async def test_second_load_with_fresh_open_data_uses_the_new_issn(orange_home, full_pdf):
    with respx.mock() as mock:
        _mock_open_sources(mock, with_data=True)
        async with httpx.AsyncClient() as client:
            await import_ccf_file(full_pdf, client=client, delay_s=0)
    # the first load stored the list; read its path back from the imports folder
    from orange_core.venues.importers import imports_dir as _idir

    path = _idir() / "ccf-7th-2026.jsonl"
    with respx.mock() as mock:
        _mock_open_sources(mock, with_data=True)
        mock.get(f"{OPENALEX_BASE}/sources").mock(
            return_value=httpx.Response(
                200,
                json={
                    "meta": {"count": 1},
                    "results": [
                        {
                            "id": "https://openalex.org/S1",
                            "display_name": "Synthetic journal A 1",
                            "issn_l": "0021-9991",
                            "issn": ["0021-9991"],
                            "listed_in": ["ccf-a"],
                            "host_organization_name": "ACM",
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as client:
            await import_ccf_file(full_pdf, client=client, delay_s=0)
    ja1 = next(r for r in read_records(path) if r.abbr == "JA1")
    assert ja1.issn == "0021-9991"  # the fresh source was fetched again: its ISSN wins


def test_store_official_drops_removed_entries_and_reports_no_conflict_from_previous(orange_home):
    from datetime import UTC, datetime

    from orange_core.venues.ccf import CcfEntry, _store_official
    from orange_core.venues.importers import RankRecord, write_records
    from orange_core.venues.schema import VenueType

    now = datetime(2026, 12, 4, 8, tzinfo=UTC)
    openalex = "https://api.openalex.org/sources?filter=listed_in:ccf-a"
    previous = [
        RankRecord(
            name="Synthetic journal A 1",
            abbr="JA1",
            system="ccf",
            tier="A",
            edition=CCF_EDITION,
            source=CCF7_PDF_URL,
            retrieved_at=now,
            license="CCF; CC0-1.0",
            venue_type=VenueType.JOURNAL,
            issn="0018-9448",
            extra={"official": True, "field": "AI", "number": 1, "enriched_from": [openalex]},
        ),
        RankRecord(
            name="Removed Journal",
            system="ccf",
            tier="B",
            edition=CCF_EDITION,
            source=CCF7_PDF_URL,
            retrieved_at=now,
            venue_type=VenueType.JOURNAL,
            extra={"official": True, "field": "AI", "number": 2},
        ),
    ]
    write_records(previous)
    entries = [
        CcfEntry(kind="journal", tier="C", field="AI", number=1, name="Synthetic journal A 1", abbr="JA1", page=1)
    ]
    results, merged = _store_official(
        entries, [], source=CCF7_PDF_URL, edition=CCF_EDITION, retrieved_at=now, note=None, home=None
    )
    records = read_records(Path(results[0].path))
    assert [r.name for r in records] == ["Synthetic journal A 1"]  # an erratum may remove an entry
    assert records[0].tier == "C"  # the fresh official tier wins
    assert records[0].issn == "0018-9448"  # its source was not fetched again: carried over
    assert merged.tier_conflicts == []  # never a conflict against a previous official record
    assert merged.matched == 1 and merged.official_only == 0


# ----------------------------------------------------------------------------- a user's CSV of the same edition


async def test_official_file_replaces_matching_csv_entries(orange_home, full_pdf):
    from orange_core.venues.importers import import_csv

    csv = "name,tier\nSynthetic journal A 1,B\nSome Imported Journal,C\n"
    import_csv(csv.encode(), system="ccf", edition=CCF_EDITION)
    outcome = await import_ccf_file(full_pdf, client=None)
    records = [r for r in read_records(Path(_ccf_result(outcome).path)) if r.system == "ccf"]
    assert len(records) == 321
    ja1 = [r for r in records if r.name == "Synthetic journal A 1"]
    assert len(ja1) == 1 and ja1[0].tier == "A" and ja1[0].extra["official"]
    imported = next(r for r in records if r.name == "Some Imported Journal")
    assert imported.extra["unconfirmed"] is True and not imported.extra.get("official")
    warnings = {w.code: w for w in _ccf_result(outcome).warnings}
    assert "a list you imported" in warnings["ccf_tier_conflicts"].message
    assert "a list you imported" in warnings["ccf_unconfirmed"].message
