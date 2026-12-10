"""The literature service over the sources and helpers added with p07a (Europe PMC, OpenReview, opt-in
Semantic Scholar, DataCite, OpenCitations, Unpaywall) and the DOI cross-check — respx, recorded fixtures
and small hand-written records only (no network)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import httpx
import pytest
import respx
from orange_core.clock import frozen_clock
from orange_core.config import ApiConfig, AppConfig, LiteratureSection
from orange_core.literature.errors import LookupUnsupported, OfflineCacheMiss
from orange_core.literature.http import DEFAULT_SOURCES
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.keywords import extract_keywords, keywords_only
from orange_core.literature.model import Work, WorkIds
from orange_core.literature.service import (
    IssueCode,
    LiteratureService,
    VerificationIssue,
    VerificationMethod,
    _unchecked_issues,
)
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE, title_query
from orange_core.literature.sources.opencitations import OPENCITATIONS_BASE
from orange_core.literature.sources.openreview import OPENREVIEW_API
from orange_core.literature.sources.semantic_scholar import SEMANTIC_SCHOLAR_BASE
from orange_core.literature.sources.unpaywall import UNPAYWALL_BASE
from orange_core.literature.testing import FakeLiteratureService, make_test_http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
OA = "https://api.openalex.org/works"
OA_ONE = r"https://api\.openalex\.org/works/.+"
CR = "https://api.crossref.org/works"
CR_ONE = r"https://api\.crossref\.org/works/.+"
RA = r"https://doi\.org/ra/.+"
AX = "https://export.arxiv.org/api/query"
DB = "https://sparql.dblp.org/sparql"
DC_ONE = r"https://api\.datacite\.org/dois/.+"
EPMC_SEARCH = f"{EUROPEPMC_BASE}/search"
OR_SEARCH = f"{OPENREVIEW_API}/notes/search"
S2_SEARCH = f"{SEMANTIC_SCHOLAR_BASE}/paper/search"
OC = OPENCITATIONS_BASE

IDEA = "We propose a novel method for retrieval augmented generation with large language models"
GHOST = "10.1234/ghost.2017"
SCIPY = "10.5281/zenodo.595738"
S2_ON = {"s2": ApiConfig(kind="semantic_scholar")}
SCHEMA = "https://dblp.org/rdf/schema#"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def make(
    tmp_path: Path,
    sources: list[str],
    *,
    mode: str = "keywords_only",
    apis: dict[str, ApiConfig] | None = None,
    mailto: str | None = None,
    cross_check: bool = True,
) -> LiteratureService:
    section = LiteratureSection(
        sources=sources,
        external_search=mode,  # type: ignore[arg-type]
        mailto=mailto,
        doi_cross_check=cross_check,
    )
    return LiteratureService(
        make_test_http(tmp_path, max_retries=0), section, app_config=AppConfig(apis=apis or {})
    )


def _ra(agency: str | None = None) -> httpx.Response:
    entry = {"DOI": "10.x/y", "RA": agency} if agency else {"DOI": "10.x/y", "status": "DOI does not exist"}
    return httpx.Response(200, json=[entry])


def openalex_record(doi: str, **updates: Any) -> dict[str, Any]:
    """OpenAlex's record of "Attention Is All You Need" (Vaswani et al. 2017) under ``doi``."""
    rec = dict(load("openalex.work.by_doi.json"))
    rec.update(
        {"doi": f"https://doi.org/{doi}", "ids": {"openalex": rec["id"], "doi": f"https://doi.org/{doi}"}}
    )
    rec.update(updates)
    return rec


def crossref_message(doi: str, title: str, family: str, year: int) -> dict[str, Any]:
    return {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi,
            "title": [title],
            "author": [{"given": "A.", "family": family, "sequence": "first"}],
            "issued": {"date-parts": [[year]]},
            "published": {"date-parts": [[year]]},
            "type": "proceedings-article",
            "container-title": ["Proceedings"],
        },
    }


def epmc_record(
    pmid: str, title: str, *, doi: str | None = None, family: str = "Zhou", year: int = 2020
) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "id": pmid,
        "source": "MED",
        "pmid": pmid,
        "title": title + ".",
        "pubYear": str(year),
        "authorList": {"author": [{"lastName": family, "firstName": "Peng", "initials": "P"}]},
        "journalInfo": {"journal": {"title": "Nature"}, "yearOfPublication": year},
        "pubTypeList": {"pubType": ["Journal Article"]},
    }
    if doi:
        rec["doi"] = doi
    return rec


def epmc_page(*records: dict[str, Any]) -> dict[str, Any]:
    return {"hitCount": len(records), "resultList": {"result": list(records)}}


def s2_paper(
    title: str, *, pmid: str | None = None, doi: str | None = None, family: str = "Zhou", year: int = 2020
) -> dict[str, Any]:
    ext: dict[str, Any] = {}
    if pmid:
        ext["PubMed"] = pmid
    if doi:
        ext["DOI"] = doi
    return {
        "paperId": "0" * 40,
        "externalIds": ext,
        "title": title,
        "year": year,
        "venue": "Nature",
        "authors": [{"authorId": "1", "name": f"Peng {family}"}],
        "publicationTypes": ["JournalArticle"],
    }


def dblp_record(key: str = "journals/x/Foo20", *, doi: str | None = GHOST) -> dict[str, Any]:
    rec = {"value": f"https://dblp.org/rec/{key}"}
    rows = [
        {"p": rec, "pred": {"value": SCHEMA + "title"}, "o": {"value": "Some Paper on Graphs."}},
        {"p": rec, "pred": {"value": SCHEMA + "yearOfPublication"}, "o": {"value": "2020"}},
        {
            "p": rec,
            "pred": {"value": SCHEMA + "signatureDblpName"},
            "o": {"value": "Ada Lovelace"},
            "ord": {"value": "1"},
        },
    ]
    if doi:
        rows.append({"p": rec, "pred": {"value": SCHEMA + "doi"}, "o": {"value": f"https://doi.org/{doi}"}})
    return {"results": {"bindings": rows}}


def _words(query: str) -> set[str]:
    """The words of a Europe PMC / OpenReview / Semantic Scholar query, without its syntax."""
    stripped = re.sub(r"\b(?:TITLE_ABS|TITLE|AND|OR|PUB_YEAR):?", " ", query)
    return {w.lower() for w in re.findall(r"[\w\-]+", stripped)}


# ============================================================================================
# search over the new sources
# ============================================================================================


@respx.mock
async def test_search_over_the_default_sources_merges_and_sends_only_keywords(tmp_path: Path) -> None:
    svc = make(tmp_path, list(DEFAULT_SOURCES), mailto="me@lab.org")
    assert svc.keyword_sources == ["openalex", "crossref", "arxiv", "openreview", "europepmc"]
    oa = respx.get(OA).mock(
        return_value=httpx.Response(
            200, json={"meta": {"count": 1}, "results": [openalex_record("10.1000/shared")]}
        )
    )
    respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {"items": [], "total-results": 0}}))
    respx.get(AX).mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_not_found.atom.xml")))
    epmc = respx.get(EPMC_SEARCH).mock(
        return_value=httpx.Response(
            200,
            json=epmc_page(
                epmc_record(
                    "31234567", "Attention Is All You Need", doi="10.1000/SHARED", family="Vaswani", year=2017
                )
            ),
        )
    )
    openreview = respx.get(OR_SEARCH).mock(
        return_value=httpx.Response(200, json=load("openreview.v2.notes_search.source_forum.json"))
    )
    res = await svc.search(IDEA, limit=10)
    merged = next(w for w in res if w.key == "doi:10.1000/shared")
    assert merged.ids.pmid == "31234567" and {"openalex", "europepmc"} <= set(merged.sources_seen)
    assert len([w for w in res if w.ids.doi == "10.1000/shared"]) == 1  # one work, not two
    assert any(w.key == "openreview:gbxhesw4UH" for w in res)
    assert {q.source for q in res.requests} == {"openalex", "crossref", "arxiv", "openreview", "europepmc"}
    # only the privacy-reduced keywords leave the machine
    allowed = set(keywords_only(IDEA).lower().split())
    epmc_query = epmc.calls.last.request.url.params["query"]
    assert epmc_query.startswith("TITLE_ABS:(") and _words(epmc_query) <= allowed
    assert _words(openreview.calls.last.request.url.params["term"]) <= allowed
    for route in (epmc, openreview):
        sent = unquote_plus(str(route.calls.last.request.url))
        assert "propose" not in sent and "novel" not in sent
        # the contact e-mail goes to the polite pools only
        assert "mailto" not in route.calls.last.request.headers["user-agent"]
    assert oa.calls.last.request.headers["user-agent"].endswith("mailto:me@lab.org)")


@respx.mock
async def test_semantic_scholar_needs_both_opt_ins_and_merges_by_pmid(tmp_path: Path) -> None:
    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    respx.get(EPMC_SEARCH).mock(
        return_value=httpx.Response(200, json=epmc_page(epmc_record("32015507", title)))
    )
    s2 = respx.get(S2_SEARCH).mock(
        return_value=httpx.Response(
            200, json={"total": 1, "offset": 0, "data": [s2_paper(title, pmid="32015507")]}
        )
    )
    # listed in the project, but not turned on for this machine: never asked
    not_opted = make(tmp_path / "a", ["europepmc", "semantic_scholar"])
    assert not_opted.enabled_sources == ["europepmc"]
    await not_opted.search("coronavirus bat origin pneumonia")
    # turned on for this machine, but not listed in the project: not asked either
    unlisted = make(tmp_path / "b", ["europepmc"], apis=S2_ON)
    await unlisted.search("coronavirus bat origin pneumonia")
    assert s2.call_count == 0
    # both: asked, keyless (no key header), and the PMID merges the two records
    opted = make(tmp_path / "c", ["europepmc", "semantic_scholar"], apis=S2_ON, mailto="me@lab.org")
    res = await opted.search("coronavirus bat origin pneumonia")
    assert s2.call_count == 1
    request = s2.calls.last.request
    assert "x-api-key" not in request.headers and "mailto" not in request.headers["user-agent"]
    assert request.url.params["query"] == "coronavirus bat origin pneumonia"
    assert [w.key for w in res] == ["pmid:32015507"]
    assert set(res[0].sources_seen) == {"europepmc", "semantic_scholar"}


@respx.mock
async def test_app_wide_switched_off_helpers_receive_nothing(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=httpx.Response(200, json=load("doi.ra.datacite.json")))
    dc = respx.get(url__regex=DC_ONE).mock(
        return_value=httpx.Response(200, json=load("datacite.dois.zenodo_software.json"))
    )
    off = {"dc": ApiConfig(kind="datacite", enabled=False)}
    r = await make(tmp_path / "a", ["openalex", "crossref"], apis=off).verify_reference(doi=SCIPY)
    assert [(i.code, i.details.get("agency")) for i in r.issues] == [
        (IssueCode.UNVERIFIABLE_REGISTRY, "DataCite")
    ]
    assert dc.call_count == 0 and ra.call_count == 1
    # the registration-agency lookup itself switched off: nothing goes to doi.org
    no_ra = {"doi": ApiConfig(kind="doi", enabled=False)}
    r2 = await make(tmp_path / "b", ["openalex", "crossref"], apis=no_ra).verify_reference(doi=SCIPY)
    assert [i.code for i in r2.issues] == [IssueCode.NOT_FOUND]
    assert ra.call_count == 1 and dc.call_count == 0
    # OpenCitations switched off and OpenAlex not enabled: no citation graph at all
    oc = respx.get(url__startswith=OC).mock(return_value=httpx.Response(200, json=[]))
    seeds = [
        Work(ids=WorkIds(doi="10.1038/nature12373"), title="x"),
        Work(ids=WorkIds(doi="10.1000/b"), title="y"),
    ]
    svc = make(tmp_path / "c", ["crossref"], apis={"oc": ApiConfig(kind="opencitations", enabled=False)})
    assert (await svc.citation_neighbours(seeds)).lists == [] and oc.call_count == 0


# ============================================================================================
# title lookups and identifiers of the new sources
# ============================================================================================


@respx.mock
async def test_title_verification_falls_through_to_europepmc_then_openreview(tmp_path: Path) -> None:
    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    cr = respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    respx.get(OA).mock(return_value=httpx.Response(200, json={"results": []}))
    epmc = respx.get(EPMC_SEARCH).mock(
        return_value=httpx.Response(200, json=epmc_page(epmc_record("32015507", title)))
    )
    openreview = respx.get(OR_SEARCH).mock(
        return_value=httpx.Response(200, json=load("openreview.v2.notes_search.source_forum.json"))
    )
    svc = make(tmp_path, ["crossref", "openalex", "europepmc", "openreview"])
    r = await svc.verify_reference(title=title, authors=["Zhou"], year=2020)
    assert r.verified and r.method is VerificationMethod.EUROPEPMC
    assert r.work is not None and r.work.key == "pmid:32015507"
    # keywords only: the claimed title is not sent verbatim
    assert epmc.calls.last.request.url.params["query"] == title_query(title, terms=extract_keywords(title))
    assert openreview.call_count == 0  # found before OpenReview's turn
    assert [q.source for q in r.lookups][-1] == "europepmc"

    epmc.mock(return_value=httpx.Response(200, json=epmc_page()))
    r2 = await svc.verify_reference(
        title="Syntax-Aware Retrieval Augmented Code Generation", authors=["Zhang"], year=2023
    )
    assert r2.verified and r2.method is VerificationMethod.OPENREVIEW_TITLE
    assert r2.work is not None and r2.work.key == "openreview:wFILOtxmxU"
    assert _words(openreview.calls.last.request.url.params["term"]) <= {
        w.lower() for w in extract_keywords("Syntax-Aware Retrieval Augmented Code Generation")
    } | {"syntax", "aware"}
    assert cr.call_count == 2


@respx.mock
async def test_verify_by_pmid(tmp_path: Path) -> None:
    med = load("europepmc.article.med.json")
    article = respx.get(f"{EUROPEPMC_BASE}/article/MED/32015507").mock(
        return_value=httpx.Response(200, json=med)
    )
    respx.get(f"{EUROPEPMC_BASE}/article/MED/99999999").mock(
        return_value=httpx.Response(200, json=load("europepmc.article.med_missing.json"))
    )
    doi = "10.1038/s41586-020-2012-7"
    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    cr = respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(200, json=crossref_message(doi, title, "Zhou", 2020))
    )
    svc = make(tmp_path, ["crossref", "europepmc"])
    r = await svc.verify_reference(pmid="PMID: 32015507", title=title, authors=["Zhou"], year=2020)
    assert r.verified and r.method is VerificationMethod.PMID, r.issues
    assert r.work is not None and r.work.ids.pmid == "32015507" and r.work.ids.doi == doi
    assert article.call_count == 1
    assert cr.call_count == 1  # the DOI cross-check and the retraction check share Crossref's answer
    r2 = await svc.verify_reference(pmid="99999999")
    assert [(i.code, i.details) for i in r2.issues] == [
        (IssueCode.NOT_FOUND, {"identifier": "pmid:99999999"})
    ]
    r3 = await svc.verify_reference(pmid="0123")
    assert [i.code for i in r3.issues] == [IssueCode.INVALID_IDENTIFIER]
    found = await svc.get("https://pubmed.ncbi.nlm.nih.gov/32015507/")
    assert found is not None and found.key == f"doi:{doi}"


@respx.mock
async def test_verify_by_openreview_id(tmp_path: Path) -> None:
    route = respx.get(OR_SEARCH).mock(
        return_value=httpx.Response(200, json=load("openreview.v2.notes_search.source_forum.json"))
    )
    svc = make(tmp_path, ["openreview"])
    title = "RESCUE: Retrieval Augmented Secure Code Generation"
    r = await svc.verify_reference(
        openreview="https://openreview.net/forum?id=gbxhesw4UH", title=title, authors=["Shi"], year=2026
    )
    assert r.verified and r.method is VerificationMethod.OPENREVIEW
    assert r.work is not None and r.work.key == "openreview:gbxhesw4UH"
    assert _words(route.calls.last.request.url.params["term"]) <= {w.lower() for w in extract_keywords(title)}
    # without a title there is nothing to look the id up by: nothing is sent
    calls = route.call_count
    r2 = await svc.verify_reference(openreview="gbxhesw4UH")
    assert [(i.code, i.blocking, i.details) for i in r2.issues] == [
        (
            IssueCode.IDENTIFIER_UNCHECKABLE,
            True,
            {"identifier": "openreview:gbxhesw4UH", "reason": "needs_title"},
        )
    ]
    assert route.call_count == calls
    assert "OpenReview" in r2.issues[0].message("en") or "title" in r2.issues[0].message("en")
    # an id that the title lookup does not find is not the cited note
    r3 = await svc.verify_reference(openreview="zzzzzzzzzz", title=title, authors=["Shi"], year=2026)
    assert not r3.verified
    assert (IssueCode.NOT_FOUND, {"identifier": "openreview:zzzzzzzzzz"}) in [
        (i.code, i.details) for i in r3.issues
    ]
    # OpenReview not among the project's sources (the title is still looked up where it is enabled)
    respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    r4 = await make(tmp_path / "x", ["crossref"]).verify_reference(openreview="gbxhesw4UH", title=title)
    assert any(
        i.code is IssueCode.IDENTIFIER_UNCHECKABLE and i.details["reason"] == "disabled" for i in r4.issues
    )
    with pytest.raises(LookupUnsupported):
        await svc.get("openreview:gbxhesw4UH")


#: The sources of a project created before Europe PMC and OpenReview were added.
OLD_SOURCES = ["openalex", "crossref", "arxiv", "dblp"]


@respx.mock
async def test_pmid_without_europepmc_is_uncheckable_not_missing(tmp_path: Path) -> None:
    epmc = respx.get(url__startswith=EUROPEPMC_BASE).mock(
        return_value=httpx.Response(200, json=load("europepmc.article.med.json"))
    )
    svc = make(tmp_path, OLD_SOURCES)
    r = await svc.verify_reference(pmid="32015507")
    assert not r.verified and not r.exists and r.lookups == []  # nothing could be asked
    assert [(i.code, i.blocking, i.details) for i in r.issues] == [
        (
            IssueCode.IDENTIFIER_UNCHECKABLE,
            True,
            {"identifier": "pmid:32015507", "reason": "disabled", "source": "europepmc"},
        )
    ]
    for locale in ("en", "zh-CN"):
        message = r.issues[0].message(locale)
        assert "europepmc" in message and "pmid:32015507" in message
    with pytest.raises(LookupUnsupported) as err:
        await svc.get("pmid:32015507")
    assert err.value.details == {"key": "pmid:32015507", "source": "europepmc", "reason": "disabled"}
    assert epmc.call_count == 0
    # the work found by a claimed DOI does not carry the PMID: still unchecked (it may be another paper's)
    doi = "10.1038/s41586-020-2012-7"
    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(200, json=crossref_message(doi, title, "Zhou", 2020))
    )
    both = await make(tmp_path / "b", ["crossref"]).verify_reference(doi=doi, pmid="32015507")
    assert both.exists and not both.verified
    assert [i.code for i in both.blocking_issues] == [IssueCode.IDENTIFIER_UNCHECKABLE]
    # OpenReview ids name their service too; get() says why it cannot look one up
    respx.get(CR).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    r2 = await make(tmp_path / "c", ["crossref"]).verify_reference(openreview="gbxhesw4UH", title=title)
    assert {"reason": "disabled", "source": "openreview"}.items() <= next(
        i.details for i in r2.issues if i.code is IssueCode.IDENTIFIER_UNCHECKABLE
    ).items()
    with pytest.raises(LookupUnsupported) as no_lookup:
        await svc.get("openreview:gbxhesw4UH")
    assert no_lookup.value.details["reason"] == "no_anonymous_lookup"


async def test_an_unchecked_identifier_is_confirmed_by_the_work_found_otherwise() -> None:
    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    doi = "10.1038/s41586-020-2012-7"
    work = Work(
        ids=WorkIds(doi=doi, pmid="32015507"),
        title=title,
        year=2020,
        sources_seen=["openalex"],
    )
    fake = FakeLiteratureService([work])  # no Europe PMC: a PMID cannot be looked up
    alone = await fake.verify_reference(pmid="32015507")
    assert [i.code for i in alone.issues] == [IssueCode.IDENTIFIER_UNCHECKABLE]
    confirmed = await fake.verify_reference(doi=doi, pmid="32015507")
    assert confirmed.verified and confirmed.issues == []
    other = await fake.verify_reference(doi=doi, pmid="11111111")
    assert not other.verified and [i.code for i in other.blocking_issues] == [IssueCode.IDENTIFIER_CONFLICT]
    assert other.blocking_issues[0].details["keys"] == f"pmid:11111111, doi:{doi}"
    assert _unchecked_issues([(KeyScheme.DBLP, "conf/x/Y20")], None)[0].details == {
        "identifier": "dblp:conf/x/Y20",
        "reason": "disabled",
        "source": "dblp",
    }


@respx.mock
async def test_doi_org_does_not_exist_is_cached_for_a_day_only(tmp_path: Path) -> None:
    ra = respx.get(url__regex=RA).mock(
        return_value=httpx.Response(200, json=load("doi.ra.does_not_exist.json"))
    )
    with frozen_clock(datetime(2026, 12, 4, 12, 0, tzinfo=UTC)) as clock:
        svc = make(tmp_path, ["crossref"])
        assert (await svc._doi_registry(SCIPY)).exists is False
        clock.advance(timedelta(hours=23))
        assert (await svc._doi_registry(SCIPY)).exists is False and ra.call_count == 1  # cached
        # a day later the DOI is asked again (a freshly minted DOI gets registered), not after 30 days
        clock.advance(timedelta(hours=2))
        ra.mock(return_value=httpx.Response(200, json=load("doi.ra.datacite.json")))
        assert (await svc._doi_registry(SCIPY)).agency == "DataCite" and ra.call_count == 2
        # a registration keeps doi.org's long freshness
        clock.advance(timedelta(days=29))
        assert (await svc._doi_registry(SCIPY)).agency == "DataCite" and ra.call_count == 2
        await svc.http.aclose()


# ============================================================================================
# DataCite layer
# ============================================================================================


@respx.mock
async def test_datacite_dois_are_verified_against_datacite(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=httpx.Response(200, json=load("doi.ra.datacite.json")))
    dc = respx.get(url__regex=DC_ONE).mock(
        return_value=httpx.Response(200, json=load("datacite.dois.zenodo_software.json"))
    )
    svc = make(tmp_path, ["openalex", "crossref"])
    r = await svc.verify_reference(
        doi=SCIPY, title="scipy/scipy: SciPy 1.18.1", authors=["Gommers"], year=2026
    )
    assert r.exists and r.verified and r.method is VerificationMethod.DATACITE
    assert r.work is not None and r.work.sources_seen == ["datacite"] and r.work.type is not None
    # the retraction check: neither Crossref nor OpenAlex knows a DataCite DOI (a warning, as before)
    assert [(i.code, i.blocking) for i in r.issues] == [(IssueCode.RETRACTION_UNCHECKED, False)]
    assert "datacite" in [q.source for q in r.lookups]
    # a mismatching claim is checked against DataCite's record
    bad = await svc.verify_reference(doi=SCIPY, title="NumPy array programming", authors=["Harris"])
    assert not bad.verified and IssueCode.TITLE_MISMATCH in [i.code for i in bad.issues]
    work = await svc.get(f"doi:{SCIPY}")
    assert work is not None and work.title == "scipy/scipy: SciPy 1.18.1"
    assert ra.call_count >= 1 and dc.call_count >= 1


@respx.mock
async def test_datacite_without_the_record_stays_unverifiable(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=RA).mock(return_value=httpx.Response(200, json=load("doi.ra.datacite.json")))
    respx.get(url__regex=DC_ONE).mock(return_value=httpx.Response(404, json=load("datacite.dois.404.json")))
    r = await make(tmp_path, ["openalex", "crossref"]).verify_reference(doi=SCIPY)
    assert [(i.code, i.blocking, i.details.get("agency")) for i in r.issues] == [
        (IssueCode.UNVERIFIABLE_REGISTRY, True, "DataCite")
    ]
    assert await make(tmp_path / "2", ["openalex", "crossref"]).get(f"doi:{SCIPY}") is None


# ============================================================================================
# DOI cross-check
# ============================================================================================


@respx.mock
async def test_doi_cross_check_confirms_via_crossref_without_an_extra_request(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(GHOST)))
    cr = respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(
            200,
            json=crossref_message(
                GHOST,
                "Attention Is All You Need: Transformers for Sequence Transduction in Translation",
                "Vaswani",
                2017,
            ),
        )
    )
    ra = respx.get(url__regex=RA).mock(return_value=_ra("Crossref"))
    r = await make(tmp_path, ["openalex", "crossref"]).verify_reference(
        doi=GHOST, authors=["Vaswani"], year=2017
    )
    assert r.verified, r.issues
    assert cr.call_count == 1 and ra.call_count == 0  # the retraction check reused Crossref's answer
    # a title with a subtitle is the same work: the registry's record is merged in
    assert r.work is not None and "crossref" in r.work.sources_seen


@respx.mock
async def test_doi_cross_check_refutes_only_another_title_and_other_authors(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(GHOST)))
    cr = respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(
            200, json=crossref_message(GHOST, "Deep Residual Learning for Image Recognition", "He", 2016)
        )
    )
    r = await make(tmp_path / "a", ["openalex", "crossref"]).verify_reference(doi=GHOST)
    assert not r.verified
    issue = next(i for i in r.issues if i.code is IssueCode.DOI_UNCONFIRMED)
    assert issue.blocking and issue.details["reason"] == "other_work" and issue.details["doi"] == GHOST
    assert "Crossref" in issue.message("en") or GHOST in issue.message("en")
    assert issue.message("zh-CN") != issue.message("en")
    # another title, but the same authors: confirmed (a translated or re-titled record), not merged
    cr.mock(
        return_value=httpx.Response(
            200, json=crossref_message(GHOST, "Ein ganz anderer Titel über Übersetzung", "Vaswani", 2017)
        )
    )
    r2 = await make(tmp_path / "b", ["openalex", "crossref"]).verify_reference(doi=GHOST)
    assert r2.verified, r2.issues
    assert r2.work is not None and "crossref" not in r2.work.sources_seen
    # a short title against the registry's full title (BERT vs "BERT: Pre-training of …"): confirmed
    respx.get(url__regex=OA_ONE).mock(
        return_value=httpx.Response(200, json=openalex_record(GHOST, title="BERT", display_name="BERT"))
    )
    cr.mock(
        return_value=httpx.Response(
            200,
            json=crossref_message(
                GHOST,
                "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
                "Devlin",
                2019,
            ),
        )
    )
    r3 = await make(tmp_path / "c", ["openalex", "crossref"]).verify_reference(doi=GHOST)
    assert IssueCode.DOI_UNCONFIRMED not in [i.code for i in r3.issues]


@respx.mock
async def test_unregistered_doi_blocks_when_claimed_and_is_dropped_otherwise(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(GHOST)))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=_ra())  # "DOI does not exist"
    r = await make(tmp_path / "a", ["openalex", "crossref"]).verify_reference(doi=GHOST)
    assert not r.verified
    issue = next(i for i in r.issues if i.code is IssueCode.DOI_UNCONFIRMED)
    assert issue.blocking and issue.details["reason"] == "not_registered"
    assert ra.call_count == 1
    # found by its dblp key, with a DOI no agency registered: the DOI is dropped, with a warning
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record()))
    r2 = await make(tmp_path / "b", ["dblp", "crossref", "openalex"]).verify_reference(
        dblp="journals/x/Foo20"
    )
    assert r2.verified and r2.work is not None
    assert r2.work.ids.doi is None and r2.work.key == "dblp:journals/x/Foo20"
    assert [(i.code, i.blocking, i.details["reason"]) for i in r2.issues] == [
        (IssueCode.DOI_UNCONFIRMED, False, "dropped")
    ]
    assert r2.issues[0].message("en") and r2.issues[0].message("zh-CN")


@respx.mock
async def test_doi_cross_check_errors_block_only_a_claimed_doi(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(GHOST)))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(503))
    respx.get(url__regex=RA).mock(side_effect=httpx.ConnectError("offline"))
    r = await make(tmp_path, ["openalex", "crossref"]).verify_reference(doi=GHOST)
    issue = next(i for i in r.issues if i.code is IssueCode.DOI_UNCONFIRMED)
    assert issue.blocking and issue.details["reason"] == "error"
    assert issue.details["code"] == "literature.source_unavailable"


@respx.mock
async def test_doi_cross_check_off_sends_nothing_more(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(GHOST)))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=_ra())
    r = await make(tmp_path, ["openalex", "crossref"], cross_check=False).verify_reference(doi=GHOST)
    assert r.verified and IssueCode.DOI_UNCONFIRMED not in [i.code for i in r.issues]
    assert ra.call_count == 0 and "doi" not in [q.source for q in r.lookups]


async def test_fake_service_knows_unregistered_dois() -> None:
    work = Work(
        ids=WorkIds(doi=GHOST), title="Attention Is All You Need", year=2017, sources_seen=["openalex"]
    )
    fake = FakeLiteratureService([work], unregistered=[GHOST])
    r = await fake.verify_reference(doi=GHOST)
    assert not r.verified and [i.code for i in r.blocking_issues] == [IssueCode.DOI_UNCONFIRMED]
    ok = await FakeLiteratureService([work]).verify_reference(doi=GHOST)
    assert ok.verified


# ============================================================================================
# OpenCitations: the citation graph when OpenAlex's is not available
# ============================================================================================


def _second_seed_refs() -> list[dict[str, Any]]:
    """References of a second seed: two works the first seed (nature12373) cites, and one more."""
    cited = ["10.1103/physreva.87.032118", "10.1007/s10549-012-2393-x", "10.1000/only.second"]
    return [{"citing": "doi:10.1000/second", "cited": f"doi:{d}"} for d in cited]


def _mock_opencitations(router: respx.MockRouter) -> dict[str, respx.Route]:
    return {
        "refs1": router.get(f"{OC}/index/v2/references/doi:10.1038/nature12373").mock(
            return_value=httpx.Response(200, json=load("opencitations.index_v2.references.json"))
        ),
        "refs2": router.get(f"{OC}/index/v2/references/doi:10.1000/second").mock(
            return_value=httpx.Response(200, json=_second_seed_refs())
        ),
        "cites1": router.get(f"{OC}/index/v2/citations/doi:10.1038/nature12373").mock(
            return_value=httpx.Response(200, json=load("opencitations.index_v2.citations.json"))
        ),
        "cites2": router.get(f"{OC}/index/v2/citations/doi:10.1000/second").mock(
            return_value=httpx.Response(
                200, json=[{"citing": "doi:10.1063/5.0251893", "cited": "doi:10.1000/second"}]
            )
        ),
        "meta": router.get(url__startswith=f"{OC}/meta/v1/metadata/").mock(
            side_effect=lambda request: httpx.Response(
                200,
                json=load("opencitations.meta_v1.metadata.json")
                if "physreva" in str(request.url)
                else [
                    {
                        "id": "doi:10.1063/5.0251893",
                        "title": "Later Work",
                        "author": "Doe, Jane",
                        "pub_date": "2025",
                    }
                ],
            )
        ),
    }


SEEDS = [
    Work(
        ids=WorkIds(doi="10.1038/nature12373"),
        title="Nanometer scale thermometry in a living cell",
        year=2013,
    ),
    Work(ids=WorkIds(doi="10.1000/second"), title="A second seed", year=2014),
]


@respx.mock
async def test_opencitations_when_openalex_is_not_enabled(tmp_path: Path) -> None:
    routes = _mock_opencitations(respx.mock)
    out = await make(tmp_path, ["crossref"]).citation_neighbours(SEEDS)
    kinds = {n.kind: n for n in out.lists}
    assert [w.key for w in kinds["co_referenced"].works] == [
        "doi:10.1103/physreva.87.032118",
        "doi:10.1007/s10549-012-2393-x",
    ]
    assert [w.key for w in kinds["co_citing"].works] == ["doi:10.1063/5.0251893"]
    assert kinds["co_citing"].seeds == ["doi:10.1038/nature12373", "doi:10.1000/second"]
    assert {q.source for q in out.requests} == {"opencitations"}
    assert routes["refs1"].call_count == 1 and routes["cites2"].call_count == 1


@respx.mock
async def test_opencitations_when_openalex_credits_run_out(tmp_path: Path) -> None:
    routes = _mock_opencitations(respx.mock)
    oa = respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(429, json={"reason": "daily_budget"}))
    out = await make(tmp_path, ["openalex"]).citation_neighbours(SEEDS)
    assert oa.call_count == 1  # the first lookup tells: no credits left today
    assert out.requests[0].source == "openalex" and out.requests[0].error == "literature.credits_exhausted"
    assert {n.kind for n in out.lists} == {"co_referenced", "co_citing"}
    assert routes["meta"].call_count == 2


@respx.mock
async def test_no_opencitations_request_while_openalex_answers(tmp_path: Path) -> None:
    oc = respx.get(url__startswith=OC).mock(return_value=httpx.Response(200, json=[]))
    respx.get(url__regex=OA_ONE).mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "id": f"https://openalex.org/W{1 if 'nature12373' in str(request.url) else 2}",
                "referenced_works": [],
            },
        )
    )
    respx.get(OA).mock(return_value=httpx.Response(200, json={"meta": {"count": 0}, "results": []}))
    out = await make(tmp_path, ["openalex"]).citation_neighbours(SEEDS)
    assert oc.call_count == 0
    assert {q.source for q in out.requests} == {"openalex"}


# ============================================================================================
# Unpaywall and the "off" privacy mode
# ============================================================================================


@respx.mock
async def test_unpaywall_fills_a_missing_open_access_copy_only_with_an_email(tmp_path: Path) -> None:
    doi = "10.1109/cvpr.2016.90"
    respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(
            200, json=crossref_message(doi, "Deep Residual Learning for Image Recognition", "He", 2016)
        )
    )
    record = {
        "doi": doi,
        "title": "Deep Residual Learning for Image Recognition",
        "year": 2016,
        "z_authors": [{"given": "Kaiming", "family": "He"}],
        "best_oa_location": {"url_for_pdf": "https://example.org/resnet.pdf"},
    }  # handmade (Unpaywall's /v2/<doi> shape)
    unpaywall = respx.get(url__startswith=UNPAYWALL_BASE).mock(return_value=httpx.Response(200, json=record))
    plain = await make(tmp_path / "a", ["crossref"]).get(f"doi:{doi}", enrich=True)
    assert plain is not None and plain.oa_pdf_url is None and unpaywall.call_count == 0
    svc = make(tmp_path / "b", ["crossref"], mailto="me@lab.org")
    assert svc.settings.helpers == ["doi", "datacite", "opencitations", "unpaywall"]
    work = await svc.get(f"doi:{doi}", enrich=True)
    assert work is not None and work.oa_pdf_url == "https://example.org/resnet.pdf"
    request = unpaywall.calls.last.request
    assert request.url.params["email"] == "me@lab.org"
    assert await svc.get(f"doi:{doi}") is not None and unpaywall.call_count == 1  # only with enrich
    # open_access (the get_work tool): Unpaywall only, one request, only with a contact e-mail
    no_mail = await make(tmp_path / "c", ["crossref"]).get(f"doi:{doi}", open_access=True)
    assert no_mail is not None and no_mail.oa_pdf_url is None and unpaywall.call_count == 1
    with_mail = make(tmp_path / "d", ["crossref"], mailto="me@lab.org")
    oa = await with_mail.get(f"doi:{doi}", open_access=True)
    assert oa is not None and oa.oa_pdf_url == "https://example.org/resnet.pdf" and unpaywall.call_count == 2
    # a failing Unpaywall leaves the work as it is
    unpaywall.mock(return_value=httpx.Response(503))
    kept = await make(tmp_path / "e", ["crossref"], mailto="me@lab.org").get(f"doi:{doi}", open_access=True)
    assert kept is not None and kept.oa_pdf_url is None


@respx.mock
async def test_off_mode_keeps_every_new_service_on_the_cache(tmp_path: Path) -> None:
    router = respx.mock
    routes = [
        router.get(url__startswith=EUROPEPMC_BASE).mock(return_value=httpx.Response(200, json=epmc_page())),
        router.get(url__startswith=OPENREVIEW_API).mock(return_value=httpx.Response(200, json={"notes": []})),
        router.get(url__startswith=SEMANTIC_SCHOLAR_BASE).mock(
            return_value=httpx.Response(200, json={"data": []})
        ),
        router.get(url__startswith=OC).mock(return_value=httpx.Response(200, json=[])),
        router.get(url__regex=DC_ONE).mock(return_value=httpx.Response(404)),
        router.get(url__regex=RA).mock(return_value=_ra()),
        router.get(url__startswith=UNPAYWALL_BASE).mock(return_value=httpx.Response(404)),
    ]
    svc = make(
        tmp_path,
        ["europepmc", "openreview", "semantic_scholar"],
        mode="off",
        apis=S2_ON,
        mailto="me@lab.org",
    )
    res = await svc.search("coronavirus bat origin")
    assert res.works == [] and {q.error for q in res.requests} == {OfflineCacheMiss.code}
    r = await svc.verify_reference(pmid="32015507", title="Some title of a paper", openreview="gbxhesw4UH")
    assert not r.verified and IssueCode.OFFLINE in [i.code for i in r.issues]
    await svc.citation_neighbours(SEEDS)
    # the DataCite layer and the DOI cross-check (doi.org, DataCite) and Unpaywall stay on the cache too
    # (none of these sources looks DOIs up, and doi.org has no cached answer: "cannot check", not "none")
    with pytest.raises(LookupUnsupported) as unsupported:
        await svc.get(f"doi:{SCIPY}", enrich=True)
    assert unsupported.value.details["reason"] == "disabled"
    r2 = await svc.verify_reference(doi=SCIPY)
    assert not r2.verified and IssueCode.NOT_FOUND not in [i.code for i in r2.issues]
    assert all(route.call_count == 0 for route in routes)


# ============================================================================================
# messages of the new issues
# ============================================================================================


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_new_issue_messages_render_for_every_reason(locale: str) -> None:
    seen: set[str] = set()
    for reason in ("not_registered", "other_work", "dropped", "error"):
        issue = VerificationIssue(
            code=IssueCode.DOI_UNCONFIRMED,
            details={"doi": GHOST, "reason": reason, "code": "literature.source_unavailable"},
        )
        message = issue.message(locale)
        assert GHOST in message and "{" not in message
        seen.add(message)
    for reason in ("needs_title", "disabled"):
        issue = VerificationIssue(
            code=IssueCode.IDENTIFIER_UNCHECKABLE,
            details={"identifier": "openreview:gbxhesw4UH", "reason": reason, "source": "openreview"},
        )
        message = issue.message(locale)
        assert "openreview:gbxhesw4UH" in message and "{" not in message
        seen.add(message)
    # ``disabled`` names the service that would check the identifier
    pmid = VerificationIssue(
        code=IssueCode.IDENTIFIER_UNCHECKABLE,
        details={"identifier": "pmid:32015507", "reason": "disabled", "source": "europepmc"},
    ).message(locale)
    assert "pmid:32015507" in pmid and "europepmc" in pmid and "OpenReview" not in pmid and "{" not in pmid
    seen.add(pmid)
    assert len(seen) == 7  # one distinct explanation per reason (and per service)
