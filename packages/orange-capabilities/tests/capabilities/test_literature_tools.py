"""Literature tools on the real LiteratureService with respx-mocked OpenAlex / Crossref."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_capabilities import CapabilityUnavailable, ToolServices
from orange_capabilities.testing import assert_json_safe, tool_context
from orange_capabilities.tools import literature as tools
from orange_core.literature import InvalidIdentifier, LiteratureService, keywords_only
from orange_core.literature.testing import make_test_http
from orange_core.runtime_api import ToolContext
from orange_core.workspace import Workspace

IDEA = "We propose a novel method for retrieval augmented generation with large language models"


async def test_search_sends_only_keywords_by_default(
    ctx: ToolContext, lit_mock: respx.MockRouter, tmp_path: Path
) -> None:
    out = await tools.search_literature(ctx, IDEA, limit=3)
    dump = assert_json_safe(out, tmp_path)
    assert out["privacy_mode"] == "keywords_only"
    assert out["query_sent"] == keywords_only(IDEA) != IDEA
    sent = [call.request.url.params for call in lit_mock.calls]
    assert sent and all(IDEA not in str(p) for p in sent)  # the idea itself never left the machine
    assert len(out["items"]) == 3 and out["total"] == 3
    first = out["items"][0]
    assert first["key"].startswith(("doi:", "arxiv:", "openalex:")) and first["title"]
    assert len(first["authors"]) <= 3
    assert all(len(item.get("abstract", "")) <= 500 for item in out["items"])
    assert out["note"].startswith("Titles, abstracts")
    assert "api-keys" not in dump  # the response's meta block (an instruction to agents) is not passed on
    assert "source_errors" not in out
    # regression: the agent must know which sources ran (novelty-check reports "no close work in X, Y")
    assert [r["source"] for r in out["sources"]] == ["openalex", "crossref"]  # the enabled ones only
    assert all(r["count"] > 0 and "error" not in r for r in out["sources"])
    assert all(item["sources"] and set(item["sources"]) <= {"openalex", "crossref"} for item in out["items"])


async def test_search_limit_is_bounded_and_year_filter_applies(
    ctx: ToolContext, lit_mock: respx.MockRouter
) -> None:
    out = await tools.search_literature(ctx, "retrieval augmented generation", limit=500)
    assert len(out["items"]) <= 20
    recent = await tools.search_literature(ctx, "retrieval augmented generation", year_from=2024)
    assert all(item.get("year") is None or item["year"] >= 2024 for item in recent["items"])


async def test_search_full_mode_and_source_errors(
    ws: Workspace,
    services: ToolServices,
    configure: Callable[..., None],
    tmp_path: Path,
    load_fixture: Callable[[str], Any],
) -> None:
    configure(ws, {"literature": {"external_search": "full"}})
    full = LiteratureService(make_test_http(tmp_path / "full", max_retries=0), ws.config.literature)
    ctx = tool_context(ToolServices.wrap(services, literature=full))
    with respx.mock() as router:
        oa = router.get("https://api.openalex.org/works").mock(
            return_value=httpx.Response(200, json=load_fixture("openalex.works.search.nokey.json"))
        )
        router.get("https://api.crossref.org/works").mock(return_value=httpx.Response(500))
        out = await tools.search_literature(ctx, "retrieval augmented generation")
    assert out["privacy_mode"] == "full" and out["query_sent"] == "retrieval augmented generation"
    assert oa.called and out["items"]
    assert out["source_errors"] == {"crossref": "literature.source_unavailable"}
    assert out["sources"][1] == {"source": "crossref", "count": 0, "error": "literature.source_unavailable"}
    assert out["sources"][0]["source"] == "openalex" and out["sources"][0]["count"] == len(out["items"])
    assert all(item["sources"] == ["openalex"] for item in out["items"])


async def test_search_reports_cache_hits(ctx: ToolContext, lit_mock: respx.MockRouter) -> None:
    await tools.search_literature(ctx, "retrieval augmented generation", limit=3)
    again = await tools.search_literature(ctx, "retrieval augmented generation", limit=3)
    assert {r["source"] for r in again["sources"]} == {"openalex", "crossref"}
    assert all(r.get("from_cache") is True for r in again["sources"])


def test_search_description_names_no_fixed_sources() -> None:
    from orange_capabilities import TOOLS_BY_NAME

    description = TOOLS_BY_NAME["search_literature"].description + (tools.search_literature.__doc__ or "")
    assert "dblp" not in description and "enabled" in description and '"sources"' in description


async def test_verify_reference_by_doi(
    ctx: ToolContext, cvpr_message: dict[str, Any], tmp_path: Path
) -> None:
    with respx.mock() as router:
        router.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(404))
        router.get(url__regex=r"https://api\.crossref\.org/works/10\.1109/cvpr\.2016\.90").mock(
            return_value=httpx.Response(200, json=cvpr_message)
        )
        router.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(
            return_value=httpx.Response(404, text="Resource not found.")
        )
        # a DOI neither service knows: doi.org says which registration agency holds it (none here)
        router.get(url__regex=r"https://doi\.org/ra/.+").mock(
            return_value=httpx.Response(200, json=[{"DOI": "10.9999/hallucinated", "status": "DOI does not exist"}])
        )
        ok = await tools.verify_reference(
            ctx,
            title="Deep residual learning for image recognition",
            doi="10.1109/CVPR.2016.90",
            authors=["He, K.", "Ren, S."],
            year=2016,
        )
        wrong_year = await tools.verify_reference(ctx, doi="10.1109/CVPR.2016.90", year=2012)
        missing = await tools.verify_reference(ctx, doi="10.9999/hallucinated")
        empty = await tools.verify_reference(ctx)
    assert_json_safe(ok, tmp_path)
    assert ok["verified"] and ok["exists"] and ok["method"] == "doi" and ok["issues"] == []
    assert ok["title_similarity"] == 1.0
    assert ok["work"]["key"] == "doi:10.1109/cvpr.2016.90" and "abstract" not in ok["work"]
    assert wrong_year["exists"] and not wrong_year["verified"]
    assert [(i["code"], i["blocking"]) for i in wrong_year["issues"]] == [("year_mismatch", True)]
    assert "2012" in wrong_year["issues"][0]["message"]
    assert not missing["verified"] and not missing["exists"] and "work" not in missing
    assert [i["code"] for i in missing["issues"]] == ["not_found"]
    assert [i["code"] for i in empty["issues"]] == ["insufficient_input"]


async def test_get_work(ctx: ToolContext, load_fixture: Callable[[str], Any], tmp_path: Path) -> None:
    with respx.mock() as router:
        router.get("https://api.openalex.org/works/W2626778328").mock(
            return_value=httpx.Response(200, json=load_fixture("openalex.work.by_doi.json"))
        )
        router.get("https://api.openalex.org/works/W1").mock(return_value=httpx.Response(404))
        found = await tools.get_work(ctx, " openalex:W2626778328 ")
        missing = await tools.get_work(ctx, "openalex:W1")
    assert_json_safe(found, tmp_path)
    assert found["found"] is True
    work = found["work"]
    assert work["key"] == "arxiv:1706.03762" and work["title"] == "Attention Is All You Need"
    assert work["ids"]["openalex"] == "W2626778328" and len(work["authors"]) <= 10
    assert missing == {"found": False, "key": "openalex:W1"}
    with pytest.raises(InvalidIdentifier):
        await tools.get_work(ctx, "not an identifier")


async def test_literature_tools_need_the_service(services: ToolServices) -> None:
    ctx = tool_context(ToolServices.wrap(services, literature=None))
    with pytest.raises(CapabilityUnavailable) as err:
        await tools.search_literature(ctx, "graphs")
    assert err.value.details == {"service": "literature"}


async def test_outages_are_reported_not_raised(ctx: ToolContext) -> None:
    with respx.mock() as router:
        router.get("https://api.openalex.org/works").mock(return_value=httpx.Response(503))
        router.get("https://api.crossref.org/works").mock(return_value=httpx.Response(503))
        router.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(503))
        out = await tools.search_literature(ctx, IDEA)
        work = await tools.get_work(ctx, "openalex:W2626778328")
    assert out["items"] == [] and out["error"] == "literature.source_unavailable"
    assert out["query_sent"] == keywords_only(IDEA) and "cannot be reached" in out["note"]
    assert work["found"] is False and work["error"] == "literature.source_unavailable"



# --- PubMed ids and OpenReview ids (p07a) ---------------------------------------------------------

EPMC_ARTICLE = "https://www.ebi.ac.uk/europepmc/webservices/rest/article/MED/32015507"
ZHOU_DOI = "10.1038/s41586-020-2012-7"
ZHOU_TITLE = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"


def epmc_article() -> dict[str, Any]:
    """Europe PMC's ``/article/MED/<pmid>`` answer, trimmed (handmade after the recorded one)."""
    return {
        "hitCount": 1,
        "result": {
            "id": "32015507",
            "source": "MED",
            "pmid": "32015507",
            "doi": ZHOU_DOI,
            "title": ZHOU_TITLE + ".",
            "pubYear": "2020",
            "authorList": {"author": [{"lastName": "Zhou", "firstName": "Peng"}]},
            "journalInfo": {"journal": {"title": "Nature"}},
            "pubTypeList": {"pubType": ["Journal Article"]},
        },
    }


def crossref_zhou() -> dict[str, Any]:
    return {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": ZHOU_DOI,
            "title": [ZHOU_TITLE],
            "author": [{"family": "Zhou", "given": "Peng"}],
            "issued": {"date-parts": [[2020]]},
            "published": {"date-parts": [[2020]]},
            "type": "journal-article",
            "container-title": ["Nature"],
        },
    }


def pubmed_literature(tmp_path: Path) -> LiteratureService:
    from orange_core.config import LiteratureSection

    section = LiteratureSection(sources=["crossref", "europepmc"])
    return LiteratureService(make_test_http(tmp_path / "pubmed", max_retries=0), section)


async def test_verify_reference_by_pmid_and_get_work_of_an_openreview_id(
    services: ToolServices, tmp_path: Path
) -> None:
    ctx = tool_context(ToolServices.wrap(services, literature=pubmed_literature(tmp_path)))
    with respx.mock() as router:
        router.get(EPMC_ARTICLE).mock(return_value=httpx.Response(200, json=epmc_article()))
        router.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(
            return_value=httpx.Response(200, json=crossref_zhou())
        )
        ok = await tools.verify_reference(ctx, pmid="32015507", title=ZHOU_TITLE, authors=["Zhou"], year=2020)
        unsupported = await tools.get_work(ctx, "openreview:gbxhesw4UH")
        uncheckable = await tools.verify_reference(ctx, openreview="gbxhesw4UH")
    assert_json_safe(ok, tmp_path)
    assert ok["verified"] and ok["method"] == "pmid" and ok["work"]["key"] == f"doi:{ZHOU_DOI}"
    assert unsupported["found"] is False and unsupported["error"] == "literature.lookup_unsupported"
    assert "title" in unsupported["note"]
    assert not uncheckable["verified"]
    assert [i["code"] for i in uncheckable["issues"]] == ["identifier_uncheckable"]
