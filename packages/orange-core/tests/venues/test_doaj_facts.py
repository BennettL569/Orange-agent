"""DOAJ list (orange_core.venues.doaj) and OpenAlex venue facts (orange_core.venues.facts)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.config import LiteratureSection
from orange_core.literature.errors import OfflineCacheMiss
from orange_core.literature.service import LiteratureService
from orange_core.literature.testing import make_test_http
from orange_core.venues.data import list_rank_lists
from orange_core.venues.doaj import DOAJ_CSV_URL, DOAJ_LICENSE, download_doaj, records_from_doaj_csv
from orange_core.venues.errors import VenueHostRefused, VenueImportError
from orange_core.venues.facts import facts_from_openalex, lookup_venue_facts
from orange_core.venues.importers import imports_dir, lookup_rank
from orange_core.venues.ranks import rank_json

HEADER = (
    "Journal title,Journal URL,URL in DOAJ,When did the journal start to publish all content using an open "
    "license?,Alternative title,Journal ISSN (print version),Journal EISSN (online version),Keywords,Languages "
    "in which the journal accepts manuscripts,Publisher,Country of publisher,Other organisation,Country of "
    "other organisation,Journal license,License attributes,URL for license terms,Machine-readable CC licensing "
    "information embedded or displayed in articles,Author holds copyright without restrictions,Copyright "
    "information URL,Review process,Review process information URL,Journal plagiarism screening policy,URL for "
    "journal's aims & scope,URL for the Editorial Board page,URL for journal's instructions for authors,Average "
    "number of weeks between article submission and publication,APC,APC information URL,APC amount\n"
)
ROWS = (
    'Open Physics Journal,https://opj.example.org,https://doaj.org/toc/abc,2020,,1234-5679,,"physics",'
    '"English, French",Example Press,France,,,CC BY,,,Yes,Yes,,Double anonymous peer review,,Yes,,,,12,'
    "Yes,,1500 USD\n"
    "No ISSN Journal,https://x.example.org,https://doaj.org/toc/def,2020,,,,,English,X,France,,,CC BY,,,,,,,"
    ",,,,,,No,,\n"
    'Free Journal,https://f.example.org,https://doaj.org/toc/ghi,2019,,,2345-678X,"cs",English,F Press,Spain,'
    ",,CC BY-SA,,,,,,,,,,,,,No,,\n"
)
NOW = datetime(2026, 12, 4, 8, tzinfo=UTC)


def test_records_from_doaj_csv():
    records = records_from_doaj_csv((HEADER + ROWS).encode("utf-8"), retrieved_at=NOW)
    assert [(r.name, r.issn, r.eissn) for r in records] == [
        ("Open Physics Journal", "1234-5679", None),
        ("Free Journal", None, "2345-678X"),
    ]
    first = records[0]
    assert first.system == "doaj" and first.tier == "listed" and first.edition == "2026-12-04"
    assert first.license == DOAJ_LICENSE and first.source == DOAJ_CSV_URL
    assert first.extra["apc"] is True and first.extra["apc_amount"] == "1500 USD"
    assert first.extra["languages"] == ["English", "French"]
    assert records[1].extra["apc"] is False
    assert rank_json(first)["attribution"] == "doaj"
    with pytest.raises(VenueImportError):
        records_from_doaj_csv(b"Name,Other\nx,y\n")


S3 = "https://doaj-live-journal-csv.s3.amazonaws.com/doaj_journalcsv_20261103_utf8.csv?X-Amz-Signature=x"


async def test_download_doaj_replaces_the_previous_download(orange_home):
    root = imports_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / "doaj-2026-01-01.jsonl").write_text("", encoding="utf-8")
    with respx.mock(assert_all_called=True) as mock:
        mock.get(DOAJ_CSV_URL).mock(return_value=httpx.Response(307, headers={"Location": S3}))
        s3 = mock.get(S3).mock(return_value=httpx.Response(200, content=(HEADER + ROWS).encode("utf-8")))
        async with httpx.AsyncClient() as client:
            results = await download_doaj(client)
    assert [(r.system, r.count) for r in results] == [("doaj", 2)]
    assert [p.name for p in root.glob("doaj-*.jsonl")] == [Path(results[0].path).name]
    assert [r.tier for r in lookup_rank("1234-5679")] == ["listed"]
    lists = list_rank_lists()
    assert lists[0].attributions == ["doaj"]
    # the contact e-mail never goes to DOAJ / Amazon S3
    assert "mailto" not in s3.calls.last.request.headers["User-Agent"]


async def test_download_doaj_refuses_a_redirect_to_an_unnamed_host(orange_home):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(DOAJ_CSV_URL).mock(
            return_value=httpx.Response(307, headers={"Location": "https://doaj-live.example/export.csv"})
        )
        other = mock.get("https://doaj-live.example/export.csv").mock(return_value=httpx.Response(200))
        async with httpx.AsyncClient() as client:
            with pytest.raises(VenueHostRefused) as exc:
                await download_doaj(client)
    assert not other.called  # refused before anything was sent there
    assert exc.value.details["host"] == "doaj-live.example"
    assert exc.value.code == "venues.host_refused"
    assert list_rank_lists() == []


async def test_download_doaj_size_cap(orange_home):
    with respx.mock() as mock:
        mock.get(DOAJ_CSV_URL).mock(return_value=httpx.Response(200, content=b"x" * 2000))
        async with httpx.AsyncClient() as client:
            with pytest.raises(VenueImportError):
                await download_doaj(client, max_bytes=1000)


SOURCE = {
    "id": "https://openalex.org/S123",
    "display_name": "Journal of Computational Physics",
    "issn_l": "0021-9991",
    "issn": ["0021-9991", "1090-2716"],
    "type": "journal",
    "host_organization_name": "Elsevier BV",
    "is_oa": False,
    "is_in_doaj": False,
    "apc_usd": 3690,
    "works_count": 20000,
    "cited_by_count": 900000,
    "summary_stats": {"h_index": 250},
    "homepage_url": "https://www.sciencedirect.com/journal/journal-of-computational-physics",
    "topics": [{"display_name": f"Topic {i}"} for i in range(14)],
}


def test_facts_from_openalex():
    facts = facts_from_openalex(SOURCE, retrieved_at=NOW)
    assert facts is not None
    assert facts.openalex_id == "S123" and facts.h_index == 250 and len(facts.topics) == 10
    assert facts.source_url == "https://openalex.org/S123" and "CC0" in facts.license
    assert facts_from_openalex({"id": "", "display_name": "x"}) is None


def _service(tmp_path: Path, mode: str = "keywords_only") -> LiteratureService:
    section = LiteratureSection(external_search=mode, sources=["openalex"])  # type: ignore[arg-type]
    return LiteratureService(make_test_http(tmp_path, max_retries=0), section)


async def test_lookup_by_issn_and_by_name(tmp_path):
    with respx.mock(assert_all_called=True) as mock:
        by_issn = mock.get(url__regex=r"https://api\.openalex\.org/sources/issn:0021-9991.*").mock(
            return_value=httpx.Response(200, json=SOURCE)
        )
        by_name = mock.get(url__regex=r"https://api\.openalex\.org/sources\?.*").mock(
            return_value=httpx.Response(200, json={"results": [SOURCE]})
        )
        service = _service(tmp_path)
        facts = await lookup_venue_facts(service, "0021-9991")
        assert facts is not None and facts.display_name == "Journal of Computational Physics"
        named = await lookup_venue_facts(service, "Journal of Computational Physics")
        assert named is not None and named.issn_l == "0021-9991"
        await service.aclose()
    assert (
        by_issn.called and by_name.calls[0].request.url.params["search"] == "Journal of Computational Physics"
    )


async def test_lookup_not_found_and_offline(tmp_path):
    with respx.mock() as mock:
        mock.get(url__regex=r"https://api\.openalex\.org/sources/issn:.*").mock(
            return_value=httpx.Response(404)
        )
        service = _service(tmp_path)
        assert await lookup_venue_facts(service, "1234-5679") is None
        await service.aclose()
    with respx.mock(assert_all_mocked=True) as router:
        offline = _service(tmp_path / "off", "off")
        with pytest.raises(OfflineCacheMiss):
            await lookup_venue_facts(offline, "Some Venue")
        assert router.calls.call_count == 0
        await offline.aclose()


def test_doaj_json_attribution_is_stable():
    rec = records_from_doaj_csv((HEADER + ROWS).encode("utf-8"), retrieved_at=NOW)[0]
    assert json.loads(json.dumps(rank_json(rec)))["license"] == DOAJ_LICENSE
