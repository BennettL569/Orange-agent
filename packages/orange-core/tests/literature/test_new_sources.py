"""Connectors added with p07a: Europe PMC (PubMed), OpenReview, OpenCitations, DataCite, Semantic Scholar
(opt-in) and Unpaywall — recorded responses only (fixtures from the probes of 2026-11-27 / 2026-12-04)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core.literature.errors import InvalidQuery, SourceBlocked, SourceRateLimited
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.model import WorkType
from orange_core.literature.sources.datacite import DATACITE_BASE, DataCiteSource, work_from_datacite
from orange_core.literature.sources.europepmc import (
    EUROPEPMC_BASE,
    EuropePmcSource,
    any_terms_query,
    keyword_query,
    title_query,
    work_from_europepmc,
)
from orange_core.literature.sources.opencitations import (
    OPENCITATIONS_BASE,
    OpenCitationsSource,
    parse_id_list,
)
from orange_core.literature.sources.openreview import (
    OPENREVIEW_API,
    OpenReviewSource,
    search_term,
    work_from_openreview,
)
from orange_core.literature.sources.semantic_scholar import (
    SEMANTIC_SCHOLAR_BASE,
    SemanticScholarSource,
)
from orange_core.literature.sources.unpaywall import UNPAYWALL_BASE, UnpaywallSource
from orange_core.literature.testing import make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# -- Europe PMC ------------------------------------------------------------------------------------


def test_europepmc_query_builders() -> None:
    assert keyword_query("graph neural transformer", year_from=2024) == (
        "TITLE_ABS:(graph AND neural AND transformer) AND PUB_YEAR:[2024 TO 3000]"
    )
    assert any_terms_query(["graph neural", "transformer"]) == 'TITLE_ABS:("graph neural" OR transformer)'
    assert title_query("A pneumonia outbreak associated with a new coronavirus.").startswith('TITLE:"')
    assert title_query("ignored", terms=["pneumonia", "coronavirus"]) == "TITLE:(pneumonia AND coronavirus)"
    assert keyword_query("   ") == ""


def test_europepmc_mapping_pmid_retraction_and_preprints() -> None:
    med = work_from_europepmc(load("europepmc.article.med.json")["result"])
    assert med is not None and med.key == "doi:10.1038/s41586-020-2012-7"
    assert med.ids.pmid == "32015507" and med.year == 2020 and med.venue == "Nature"
    assert med.type is WorkType.JOURNAL_ARTICLE and med.dated_years == [2020]
    assert med.authors[0].family == "Zhou" and med.sources_seen == ["europepmc"]
    retracted = work_from_europepmc(load("europepmc.article.med_retracted.json")["result"])
    assert retracted is not None and retracted.retracted is True and retracted.ids.pmid == "9500320"
    preprints = load("europepmc.search.title_abs_preprint.json")["resultList"]["result"]
    pre = work_from_europepmc(preprints[0])
    assert pre is not None and pre.type is WorkType.PREPRINT and pre.dated_years == []  # no venue year


@respx.mock
async def test_europepmc_search_and_pmid_lookup(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    src = EuropePmcSource(http)
    search = respx.get(f"{EUROPEPMC_BASE}/search").mock(
        return_value=httpx.Response(200, json=load("europepmc.search.title_abs_year.json"))
    )
    found = await src.search("graph neural transformer", limit=3, year_from=2024)
    params = search.calls.last.request.url.params
    assert params["query"].startswith("TITLE_ABS:(graph AND neural") and params["format"] == "json"
    assert found.total == 26024 and len(found.works) == 3
    assert found.works[0].ids.pmid == "42886592"
    assert found.query.startswith("query=TITLE_ABS:")
    with pytest.raises(InvalidQuery):
        await src.search("  ")

    article = respx.get(f"{EUROPEPMC_BASE}/article/MED/32015507").mock(
        return_value=httpx.Response(200, json=load("europepmc.article.med.json"))
    )
    work = await src.get(KeyScheme.PMID, "32015507")
    assert work is not None and work.ids.doi == "10.1038/s41586-020-2012-7"
    assert article.calls.last.request.url.params["resultType"] == "core"
    respx.get(f"{EUROPEPMC_BASE}/article/MED/99999999").mock(
        return_value=httpx.Response(200, json=load("europepmc.article.med_missing.json"))
    )
    assert await src.get(KeyScheme.PMID, "99999999") is None
    assert await src.get(KeyScheme.DOI, "10.1038/s41586-020-2012-7") is None  # PMIDs only
    assert await src.get(KeyScheme.PMID, "0123") is None  # not a PMID: nothing sent
    await http.aclose()


# -- OpenReview ------------------------------------------------------------------------------------


def test_openreview_mapping() -> None:
    notes = load("openreview.v2.notes_search.source_forum.json")["notes"]
    workshop, findings, iclr = (work_from_openreview(n) for n in notes)
    assert workshop is not None and workshop.key == "openreview:5p7WYSDFMB"
    assert workshop.dated_years == []  # a workshop's year says nothing about a conference version
    assert findings is not None and findings.year == 2023 and findings.type is WorkType.CONFERENCE_PAPER
    assert findings.dated_years == [2023] and findings.venue == "EMNLP 2023 Findings"
    assert iclr is not None and iclr.ids.openreview == "gbxhesw4UH" and iclr.venue == "ICLR 2026 Poster"
    assert iclr.oa_pdf_url == "https://openreview.net/pdf/0005de31032d40ba398e70b1fed63164f41fdaec.pdf"
    assert search_term(["retrieval", "augmented", "generation"]) == "retrieval augmented generation"


@respx.mock
async def test_openreview_search_year_filter_and_no_id_lookup(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    src = OpenReviewSource(http)
    route = respx.get(f"{OPENREVIEW_API}/notes/search").mock(
        return_value=httpx.Response(200, json=load("openreview.v2.notes_search.source_forum.json"))
    )
    found = await src.search("retrieval augmented generation", limit=3, year_from=2025)
    params = route.calls.last.request.url.params
    assert params["term"] == "retrieval augmented generation" and params["source"] == "forum"
    assert [w.year for w in found.works] == [2025, 2026]  # the 2023 note is filtered out client-side
    assert await src.get(KeyScheme.OPENREVIEW, "gbxhesw4UH") is None
    assert route.call_count == 1  # an id lookup sends nothing (anonymous clients get a bot wall)
    await http.aclose()


@respx.mock
async def test_openreview_bot_wall_is_blocked(tmp_path: Path) -> None:
    http = make_test_http(tmp_path, max_retries=0)
    respx.get(f"{OPENREVIEW_API}/notes/search").mock(
        return_value=httpx.Response(403, json=load("openreview.v2.notes.403_challenge.json"))
    )
    with pytest.raises(SourceBlocked):
        await OpenReviewSource(http).search("retrieval augmented generation")
    await http.aclose()


# -- OpenCitations ---------------------------------------------------------------------------------


def test_opencitations_id_lists() -> None:
    ids = parse_id_list("omid:br/06120344846 doi:10.1038/NATURE12373 pmid:23903748 openalex:W2159974629")
    assert ids == {
        "omid": "br/06120344846",
        "doi": "10.1038/NATURE12373",  # as listed: the callers normalise
        "pmid": "23903748",
        "openalex": "W2159974629",
    }


@respx.mock
async def test_opencitations_references_citations_and_metadata(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    src = OpenCitationsSource(http, access_token="oc-token")
    refs = respx.get(f"{OPENCITATIONS_BASE}/index/v2/references/doi:10.1038/nature12373").mock(
        return_value=httpx.Response(200, json=load("opencitations.index_v2.references.json"))
    )
    respx.get(f"{OPENCITATIONS_BASE}/index/v2/citations/doi:10.1038/nature12373").mock(
        return_value=httpx.Response(200, json=load("opencitations.index_v2.citations.json"))
    )
    respx.get(f"{OPENCITATIONS_BASE}/index/v2/references/doi:10.9999/unknown").mock(
        return_value=httpx.Response(200, json=load("opencitations.index_v2.unknown_doi.json"))
    )
    cited = await src.references("10.1038/nature12373")
    assert len(cited) == 6 and "10.1103/physreva.87.032118" in cited
    assert refs.calls.last.request.headers["authorization"] == "oc-token"  # the token in a header only
    assert "oc-token" not in str(refs.calls.last.request.url)
    citing = await src.citations("10.1038/nature12373")
    assert "10.1063/5.0251893" in citing
    assert await src.references("10.9999/unknown") == []
    meta = respx.get(url__startswith=f"{OPENCITATIONS_BASE}/meta/v1/metadata/").mock(
        return_value=httpx.Response(200, json=load("opencitations.meta_v1.metadata.json"))
    )
    found = await src.metadata(["10.1103/physreva.87.032118", "10.1007/s10549-012-2393-x"])
    assert "doi:10.1103/physreva.87.032118__doi:10.1007/s10549-012-2393-x" in str(meta.calls.last.request.url)
    assert [w.key for w in found.works] == ["doi:10.1103/physreva.87.032118", "doi:10.1007/s10549-012-2393-x"]
    assert found.works[1].ids.pmid == "23288346" and found.works[0].venue == "Physical Review A"
    await http.aclose()


# -- DataCite --------------------------------------------------------------------------------------


@respx.mock
async def test_datacite_record_and_missing_doi(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    src = DataCiteSource(http)
    respx.get(f"{DATACITE_BASE}/dois/10.5281/zenodo.595738").mock(
        return_value=httpx.Response(200, json=load("datacite.dois.zenodo_software.json"))
    )
    respx.get(f"{DATACITE_BASE}/dois/10.9999/does-not-exist-xyz").mock(
        return_value=httpx.Response(404, json=load("datacite.dois.404.json"))
    )
    work = await src.get(KeyScheme.DOI, "10.5281/zenodo.595738")
    assert work is not None and work.type is WorkType.SOFTWARE and work.venue == "Zenodo"
    assert work.title == "scipy/scipy: SciPy 1.18.1" and work.authors[0].family == "Gommers"
    assert work.sources_seen == ["datacite"]
    assert await src.get(KeyScheme.DOI, "10.9999/does-not-exist-xyz") is None
    assert await src.get(KeyScheme.ARXIV, "1706.03762") is None
    assert work_from_datacite({}) is None
    await http.aclose()


# -- Semantic Scholar (opt-in) ---------------------------------------------------------------------


@respx.mock
async def test_semantic_scholar_lookup_search_and_buckets(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    keyless = SemanticScholarSource(http)
    keyed = SemanticScholarSource(http, api_key="s2-key")
    assert keyless.bucket == "semantic_scholar_public" and keyed.bucket == "semantic_scholar"
    paper = load("semantic_scholar.paper.by_doi.json")
    lookup = respx.get(f"{SEMANTIC_SCHOLAR_BASE}/paper/DOI:10.1038/nature12373").mock(
        return_value=httpx.Response(200, json=paper)
    )
    work = await keyed.get(KeyScheme.DOI, "10.1038/nature12373")
    assert work is not None and work.ids.arxiv == "1304.1068" and work.ids.pmid == "23903748"
    assert lookup.calls.last.request.headers["x-api-key"] == "s2-key"
    assert "s2-key" not in str(lookup.calls.last.request.url)
    # search: the response shape of /paper/search (one recorded paper record)
    search = respx.get(f"{SEMANTIC_SCHOLAR_BASE}/paper/search").mock(
        return_value=httpx.Response(200, json={"total": 1, "offset": 0, "data": [paper]})
    )
    found = await keyless.search("nanometer thermometry living cell", limit=5, year_from=2010)
    params = search.calls.last.request.url.params
    assert (
        params["year"] == "2010-"
        and params["limit"] == "5"
        and "x-api-key" not in search.calls.last.request.headers
    )
    assert found.total == 1 and found.works[0].key == "doi:10.1038/nature12373"
    assert await keyless.get(KeyScheme.OPENREVIEW, "abc12") is None
    await http.aclose()


@respx.mock
async def test_semantic_scholar_keyless_429(tmp_path: Path) -> None:
    http = make_test_http(tmp_path, max_retries=0)
    respx.get(f"{SEMANTIC_SCHOLAR_BASE}/paper/search").mock(
        return_value=httpx.Response(429, json=load("semantic_scholar.error.429.keyless.json"))
    )
    with pytest.raises(SourceRateLimited):
        await SemanticScholarSource(http).search("transformer")
    await http.aclose()


# -- Unpaywall -------------------------------------------------------------------------------------


@respx.mock
async def test_unpaywall_needs_an_email(tmp_path: Path) -> None:
    http = make_test_http(tmp_path)
    with pytest.raises(ValueError):
        UnpaywallSource(http, email="")
    route = respx.get(f"{UNPAYWALL_BASE}/10.1038/nature14539").mock(
        return_value=httpx.Response(200, json=load("unpaywall.v2.doi.json"))
    )
    work = await UnpaywallSource(http, email="me@example.org").get(KeyScheme.DOI, "10.1038/nature14539")
    assert work is not None and work.title == "Deep learning" and work.oa_pdf_url is None  # closed access
    assert route.calls.last.request.url.params["email"] == "me@example.org"
    await http.aclose()
