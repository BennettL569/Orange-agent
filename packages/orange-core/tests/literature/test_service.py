from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core.config import ApiConfig, AppConfig, LiteratureSection
from orange_core.literature.errors import (
    InvalidIdentifier,
    InvalidQuery,
    PrivacyRestricted,
    SourceUnavailable,
)
from orange_core.literature.http import CORE_SOURCES, DEFAULT_SOURCES
from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.keywords import keywords_only
from orange_core.literature.model import Work
from orange_core.literature.service import (
    IssueCode,
    LiteratureService,
    LiteratureSettings,
    SearchResults,
    VerificationMethod,
)
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.testing import make_test_http
from orange_core.secrets import SecretStore

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
OA = "https://api.openalex.org/works"
OA_ONE = r"https://api\.openalex\.org/works/.+"
CR = "https://api.crossref.org/works"
CR_ONE = r"https://api\.crossref\.org/works/.+"
RA = r"https://doi\.org/ra/.+"
AX = "https://export.arxiv.org/api/query"
DB = "https://sparql.dblp.org/sparql"


def _ra(agency: str | None = None) -> httpx.Response:
    """doi.org's registration-agency answer: the agency, or "DOI does not exist"."""
    entry = {"DOI": "10.x/y", "RA": agency} if agency else {"DOI": "10.x/y", "status": "DOI does not exist"}
    return httpx.Response(200, json=[entry])

IDEA = "We propose a novel method for retrieval augmented generation with large language models"
CVPR = "10.1109/cvpr.2016.90"
WAKEFIELD = "10.1016/s0140-6736(97)11096-0"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def cvpr_message(**updates: Any) -> dict[str, Any]:
    items = load("handmade.crossref.works.query_bibliographic.mixed.json")["message"]["items"]
    item = next(i for i in items if i["DOI"] == "10.1109/CVPR.2016.90")
    return {"status": "ok", "message-type": "work", "message": {**item, **updates}}


def service(
    tmp_path: Path, mode: str = "keywords_only", sources: list[str] | None = None, *, dblp_search: bool = False, **kw: Any
) -> LiteratureService:
    # the four sources these tests mock (a new project also lists openreview and europepmc)
    extra: dict[str, Any] = {"sources": sources or list(CORE_SOURCES)}
    if dblp_search:
        extra["dblp_keyword_search"] = True  # an orange.toml key of [literature] (extra keys are kept)
    section = LiteratureSection(external_search=mode, **extra)  # type: ignore[arg-type]
    return LiteratureService(make_test_http(tmp_path, max_retries=kw.pop("max_retries", 0), **kw), section)


def dblp_handler(find: str = "handmade.dblp.sparql.find.json", describe: str = "handmade.dblp.sparql.describe.json"):  # type: ignore[no-untyped-def]
    """dblp answers find queries with ``find`` and describe queries (``VALUES ?p``) with ``describe``."""

    def handler(request: httpx.Request) -> httpx.Response:
        name = describe if "VALUES ?p" in request.url.params["query"] else find
        return httpx.Response(200, json=load(name))

    return handler


def mock_search_endpoints(router: respx.MockRouter) -> dict[str, respx.Route]:
    return {
        "openalex": router.get(OA).mock(return_value=httpx.Response(200, json=load("openalex.works.search.nokey.json"))),
        "crossref": router.get(CR).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json"))),
        "arxiv": router.get(AX).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml"))),
        "dblp": router.get(DB).mock(side_effect=dblp_handler()),
    }


# ============================================================================================
# settings
# ============================================================================================


def test_settings_resolution() -> None:
    app = AppConfig(
        apis={
            "oa": ApiConfig(kind="openalex", key_ref="openalex-key", mailto="app@uni.edu"),
            "cr": ApiConfig(kind="crossref", enabled=False),
        }
    )
    s = LiteratureSettings.resolve(
        LiteratureSection(sources=["openalex", "openreview", "crossref", "arxiv", "scopus", "semantic_scholar"]), app
    )
    # crossref is disabled app-wide, scopus is unknown, Semantic Scholar is not opted in
    assert s.sources == ["openalex", "openreview", "arxiv"]
    assert s.openalex_key_ref == "openalex-key"
    assert s.mailto == "app@uni.edu"
    assert s.external_search == "keywords_only"
    assert s.helpers == ["doi", "datacite", "opencitations", "unpaywall"]  # unpaywall: a contact e-mail exists
    assert s.doi_cross_check is True
    s2 = LiteratureSettings.resolve(LiteratureSection(mailto="me@lab.org", external_search="full"), app)
    assert s2.mailto == "me@lab.org" and s2.external_search == "full"
    default = LiteratureSettings.resolve()
    assert default.sources == list(DEFAULT_SOURCES) == ["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc"]
    assert LiteratureSection().sources == list(DEFAULT_SOURCES)
    assert default.helpers == ["doi", "datacite", "opencitations"]  # no e-mail: no Unpaywall


def test_settings_semantic_scholar_opt_in_and_helpers() -> None:
    section = LiteratureSection(sources=["openalex", "semantic_scholar"], doi_cross_check="no")  # type: ignore[arg-type]
    opted = AppConfig(
        apis={
            "s2": ApiConfig(kind="semantic_scholar", key_ref="api.s2"),
            "oc": ApiConfig(kind="opencitations", enabled=False),
            "dc": ApiConfig(kind="datacite", enabled=False),
        }
    )
    s = LiteratureSettings.resolve(section, opted)
    assert s.sources == ["openalex", "semantic_scholar"]
    assert s.semantic_scholar_key_ref == "api.s2"
    assert s.helpers == ["doi"]
    assert s.doi_cross_check is False
    # listed in the project but not opted in on this machine, or switched off: never used
    assert LiteratureSettings.resolve(section, AppConfig()).sources == ["openalex"]
    off = AppConfig(apis={"s2": ApiConfig(kind="semantic_scholar", enabled=False)})
    assert LiteratureSettings.resolve(section, off).sources == ["openalex"]
    # opted in on this machine, not listed in the project: not used either
    assert "semantic_scholar" not in LiteratureSettings.resolve(LiteratureSection(), opted).sources


def test_settings_an_enabled_entry_wins_over_a_switched_off_one_of_the_same_kind() -> None:
    """``orange api add s2 --kind semantic_scholar --key-stdin`` (starts off) next to an enabled
    ``[apis.semantic_scholar]``: Semantic Scholar is on, with the key stored under ``s2``."""
    section = LiteratureSection(sources=["openalex", "semantic_scholar", "crossref"])
    app = AppConfig(
        apis={
            "s2": ApiConfig(kind="semantic_scholar", key_ref="api.s2", enabled=False),
            "semantic_scholar": ApiConfig(kind="semantic_scholar", enabled=True),
            "cr-off": ApiConfig(kind="crossref", enabled=False),
            "cr": ApiConfig(kind="crossref"),
        }
    )
    s = LiteratureSettings.resolve(section, app)
    assert s.sources == ["openalex", "semantic_scholar", "crossref"]
    assert s.semantic_scholar_key_ref == "api.s2"
    # every entry of a kind switched off: the kind is off, and its key is not used
    only_off = AppConfig(apis={"oa-off": ApiConfig(kind="openalex", key_ref="api.oa", enabled=False)})
    off = LiteratureSettings.resolve(LiteratureSection(sources=["openalex", "crossref"]), only_off)
    assert off.sources == ["crossref"] and off.openalex_key_ref is None
    s2_only = AppConfig(apis={"s2": ApiConfig(kind="semantic_scholar", key_ref="api.s2", enabled=False)})
    s2_off = LiteratureSettings.resolve(section, s2_only)
    assert "semantic_scholar" not in s2_off.sources and s2_off.semantic_scholar_key_ref is None


@respx.mock
async def test_api_key_and_mailto_are_wired(tmp_path: Path) -> None:
    route = respx.get(OA).mock(return_value=httpx.Response(200, json={"results": []}))
    store = SecretStore(env_override=False)
    store.set("openalex-key", "the-openalex-key-1")
    app = AppConfig(apis={"oa": ApiConfig(kind="openalex", key_ref="openalex-key", mailto="me@uni.edu")})
    http = make_test_http(tmp_path)
    svc = LiteratureService(http, LiteratureSection(sources=["openalex"]), store, app_config=app)
    await svc.search("transformers")
    assert route.calls.last.request.headers["authorization"] == "Bearer the-openalex-key-1"
    assert http.mailto == "me@uni.edu"
    assert "mailto:me@uni.edu" in route.calls.last.request.headers["user-agent"]


@respx.mock
async def test_unreadable_key_falls_back_to_keyless(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from orange_core.secrets import SecretsUnavailable

    class LockedStore(SecretStore):
        def get(self, key_ref: str) -> str | None:
            raise SecretsUnavailable("keyring is locked")

    route = respx.get(OA).mock(return_value=httpx.Response(200, json={"results": []}))
    app = AppConfig(apis={"oa": ApiConfig(kind="openalex", key_ref="openalex-key")})
    svc = LiteratureService(
        make_test_http(tmp_path), LiteratureSection(sources=["openalex"]), LockedStore(), app_config=app
    )
    await svc.search("transformers")
    assert "authorization" not in route.calls.last.request.headers
    assert "keyless" in caplog.text


def test_create_for_workspace(workspace, secret_store) -> None:  # type: ignore[no-untyped-def]
    svc = LiteratureService.create(workspace=workspace, secrets=secret_store)
    assert svc.http.cache is not None
    assert svc.http.cache.directory == workspace.paths.http_cache
    assert svc.settings.external_search == "keywords_only"
    assert svc.enabled_sources == list(DEFAULT_SOURCES)
    plain = LiteratureService.create(config=LiteratureSection(external_search="off"), app_config=AppConfig())
    assert plain.settings.external_search == "off"


# ============================================================================================
# search
# ============================================================================================


@respx.mock
async def test_search_merges_and_deduplicates_across_sources(tmp_path: Path) -> None:
    mock_search_endpoints(respx.mock)
    res = await service(tmp_path, dblp_search=True).search(IDEA, limit=20)
    keys = [w.key for w in res]
    assert len(res) == 6 and len(set(keys)) == 6
    assert set(keys) == {
        "arxiv:2005.14165",  # OpenAlex GPT-3 + dblp CoRR record
        "arxiv:2303.08774",
        "arxiv:2005.11401",
        "arxiv:1706.03762",  # arXiv + dblp NeurIPS + dblp CoRR
        "doi:10.65215/r5bs2d54",  # Crossref re-deposits stay separate (year 2025, distinct DOIs)
        "doi:10.65215/ysbyhc05",
    }
    by_key = {w.key: w for w in res}
    attention = by_key["arxiv:1706.03762"]
    assert set(attention.sources_seen) == {"arxiv", "dblp"}
    assert attention.ids.dblp in {"conf/nips/VaswaniSPUJGKP17", "journals/corr/VaswaniSPUJGKP17"}
    assert attention.venue == "NIPS"
    gpt3 = by_key["arxiv:2005.14165"]
    assert set(gpt3.sources_seen) == {"openalex", "dblp"} and gpt3.ids.openalex == "W3030163527"
    # ranked by best position in any source; multi-source works first among equally ranked results
    # (GPT-3 is first in OpenAlex and in dblp, whose results are sorted newest first)
    assert res[0].key == "arxiv:2005.14165" and len(res[0].sources_seen) == 2
    assert [w.key for w in res[1:4]] == ["doi:10.65215/r5bs2d54", "arxiv:2005.11401", "arxiv:1706.03762"]
    assert res.source_errors == {}
    assert [r.source for r in res.requests] == ["openalex", "crossref", "arxiv", "dblp"]


@respx.mock
async def test_keywords_only_reduces_query_before_sending(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    res = await service(tmp_path, dblp_search=True).search(IDEA)
    expected = keywords_only(IDEA)
    assert expected == "method retrieval augmented generation large language models"
    assert res.outgoing_query == expected and res.privacy_mode == "keywords_only"
    assert res.query == IDEA
    oa = routes["openalex"].calls.last.request.url.params
    assert oa["search.title_and_abstract"] == expected
    assert routes["crossref"].calls.last.request.url.params["query"] == expected
    assert routes["arxiv"].calls.last.request.url.params["search_query"].startswith('all:"method" AND all:"retrieval"')
    for route in routes.values():
        sent = str(route.calls.last.request.url).lower()
        for private in ("propose", "novel", "we+", "with+"):
            assert private not in sent
    queries = {r.source: r.query for r in res.requests}
    assert queries["openalex"] == f"search.title_and_abstract={expected}"
    assert queries["crossref"] == f"query={expected}"
    assert queries["dblp"] == "title contains: method, retrieval, augmented, generation"
    prov = res.provenance()
    assert prov["outgoing_query"] == expected and len(prov["results"]) == len(res)


@respx.mock
async def test_full_mode_sends_text_as_typed(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    res = await service(tmp_path, "full", sources=["openalex"]).search(f'  "{IDEA}"  ')
    assert res.outgoing_query == IDEA
    assert routes["openalex"].calls.last.request.url.params["search.title_and_abstract"] == IDEA


@respx.mock
async def test_semantic_search_requires_full_mode(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    with pytest.raises(PrivacyRestricted):
        await service(tmp_path).search(IDEA, semantic=True)
    assert routes["openalex"].call_count == 0
    routes["openalex"].mock(return_value=httpx.Response(200, json=load("openalex.works.semantic.nokey.json")))
    res = await service(tmp_path, "full").search(IDEA, semantic=True)
    assert res.semantic and [r.source for r in res.requests] == ["openalex"]
    assert routes["openalex"].calls.last.request.url.params["search.semantic"] == IDEA
    assert routes["crossref"].call_count == 0 and routes["arxiv"].call_count == 0
    assert len(res) == 3


@respx.mock
async def test_off_mode_never_touches_the_network(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    res = await service(tmp_path, "off").search(IDEA)
    assert len(res) == 0
    assert set(res.source_errors.values()) == {"literature.offline_miss"}
    assert all(r.call_count == 0 for r in routes.values())
    # a keywords_only search fills the cache; "off" then answers from it without new requests
    await service(tmp_path, dblp_search=True).search(IDEA)
    calls = sum(r.call_count for r in routes.values())
    res2 = await service(tmp_path, "off", dblp_search=True).search(IDEA)
    assert len(res2) == 6 and sum(r.call_count for r in routes.values()) == calls
    assert all(r.from_cache for r in res2.requests)


async def test_empty_queries_are_rejected(tmp_path: Path) -> None:
    svc = service(tmp_path)
    with pytest.raises(InvalidQuery):
        await svc.search("   ")
    with pytest.raises(InvalidQuery):
        await svc.search("we propose a novel approach for the")  # nothing left after reduction
    with pytest.raises(InvalidQuery):
        await svc.search("graphs", sources=["scholar"])


@respx.mock
async def test_failing_source_is_reported_not_fatal(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    routes["crossref"].mock(return_value=httpx.Response(500))
    res = await service(tmp_path).search(IDEA)
    assert res.source_errors == {"crossref": "literature.source_unavailable"}
    assert len(res) == 4


@respx.mock
async def test_all_sources_failing_raises(tmp_path: Path) -> None:
    for route in mock_search_endpoints(respx.mock).values():
        route.mock(return_value=httpx.Response(503))
    with pytest.raises(SourceUnavailable) as info:
        await service(tmp_path).search(IDEA)
    assert set(info.value.details["errors"]) == {"openalex", "crossref", "arxiv"}  # dblp: not searched


@respx.mock
async def test_dblp_keyword_search_is_off_by_default_but_configurable(tmp_path: Path) -> None:
    """dblp's SPARQL endpoint times out on multi-term title scans (finding 4): keyword searches leave
    it out unless ``[literature] dblp_keyword_search = true``; title lookups still use it."""
    routes = mock_search_endpoints(respx.mock)
    svc = service(tmp_path)
    assert svc.enabled_sources == ["openalex", "crossref", "arxiv", "dblp"]
    assert svc.keyword_sources == ["openalex", "crossref", "arxiv"]
    res = await svc.search(IDEA)
    assert {r.source for r in res.requests} == {"openalex", "crossref", "arxiv"}
    assert routes["dblp"].call_count == 0
    on = service(tmp_path / "on", dblp_search=True)
    assert on.settings.dblp_keyword_search and "dblp" in on.keyword_sources
    explicit = await svc.search(IDEA, sources=["dblp"])  # a caller may still ask for dblp
    assert [r.source for r in explicit.requests] == ["dblp"] and routes["dblp"].call_count > 0
    assert LiteratureSettings.resolve(LiteratureSection()).dblp_keyword_search is False


class _BrokenSource:
    name = "openalex"
    schemes = frozenset({KeyScheme.DOI})

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        raise RuntimeError("bug")

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        raise RuntimeError("bug")


async def test_programming_errors_propagate(tmp_path: Path) -> None:
    svc = LiteratureService(make_test_http(tmp_path), LiteratureSection(sources=["openalex"]), sources={"openalex": _BrokenSource()})
    with pytest.raises(RuntimeError):
        await svc.search("graphs")


@respx.mock
async def test_year_from_and_limit(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    res = await service(tmp_path).search(IDEA, year_from=2020, limit=3)
    assert len(res) == 3
    assert all(w.year is None or w.year >= 2020 for w in res)
    assert routes["openalex"].calls.last.request.url.params["filter"] == "publication_year:>2019"
    sub = await service(tmp_path / "b").search(IDEA, sources=["arxiv", "dblp"])
    assert {r.source for r in sub.requests} == {"arxiv", "dblp"}


def test_search_results_behave_like_a_list() -> None:
    works = [Work.model_validate({"ids": {"arxiv": "1706.03762"}, "title": "A"})]
    res = SearchResults(query="q", outgoing_query="q", privacy_mode="full", works=works)
    assert len(res) == 1 and res[0].title == "A" and [w.key for w in res] == ["arxiv:1706.03762"]
    dumped = res.model_dump(mode="json")
    assert dumped["works"][0]["key"] == "arxiv:1706.03762"
    assert SearchResults.model_validate(dumped) == res
    assert "works" in repr(res)


# ============================================================================================
# get
# ============================================================================================


@respx.mock
async def test_get_doi_falls_back_from_openalex_to_crossref(tmp_path: Path) -> None:
    oa = respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    cr = respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    svc = service(tmp_path)
    w = await svc.get("https://doi.org/10.1109/CVPR.2016.90")
    assert w is not None and w.key == f"doi:{CVPR}" and w.sources_seen == ["crossref"]
    assert oa.call_count == 1 and cr.call_count == 1
    cr.mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=_ra())  # doi.org: "DOI does not exist"
    assert await svc.get("doi:10.1000/unknown") is None
    assert ra.call_count == 1


@respx.mock
async def test_get_doi_from_openalex_skips_crossref(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.retracted.select.json")))
    cr = respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json={}))
    w = await service(tmp_path).get(f"doi:{WAKEFIELD}")
    assert w is not None and w.retracted is True and cr.call_count == 0


@respx.mock
async def test_get_arxiv_is_authoritative(tmp_path: Path) -> None:
    ax = respx.get(AX).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    oa = respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    svc = service(tmp_path)
    w = await svc.get("arxiv:1706.03762v7")
    assert w is not None and w.key == "arxiv:1706.03762" and w.sources_seen == ["arxiv"]
    assert oa.call_count == 0
    ax.mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_not_found.atom.xml")))
    assert await svc.get("arxiv:2101.99999") is None
    assert oa.call_count == 0
    # arXiv down: OpenAlex resolves the DataCite DOI instead
    ax.mock(return_value=httpx.Response(503))
    w2 = await service(tmp_path / "fresh-cache").get("10.48550/arXiv.1706.03762")
    assert w2 is not None and w2.sources_seen == ["openalex"]


@respx.mock
async def test_get_other_schemes_and_errors(tmp_path: Path) -> None:
    respx.get(f"{OA}/W2626778328").mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    respx.get(DB).mock(return_value=httpx.Response(200, json=load("dblp.sparql.details.json")))
    svc = service(tmp_path)
    assert (await svc.get("openalex:W2626778328")).ids.openalex == "W2626778328"  # type: ignore[union-attr]
    assert (await svc.get("dblp:conf/nips/VaswaniSPUJGKP17")).ids.dblp == "conf/nips/VaswaniSPUJGKP17"  # type: ignore[union-attr]
    with pytest.raises(InvalidIdentifier):
        await svc.get("Attention is all you need")
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(503))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(503))
    with pytest.raises(SourceUnavailable):
        await svc.get("doi:10.1000/x")


@respx.mock
async def test_get_with_enrich_merges_other_sources(tmp_path: Path) -> None:
    respx.get(AX).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    w = await service(tmp_path).get("arxiv:1706.03762", enrich=True)
    assert w is not None
    assert set(w.sources_seen) == {"arxiv", "openalex"}
    assert w.ids.openalex == "W2626778328" and w.cited_by == 128030


# ============================================================================================
# verification
# ============================================================================================


@respx.mock
async def test_verify_by_doi_ok(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    cr = respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    r = await service(tmp_path).verify_reference(
        title="Deep residual learning for image recognition", doi="10.1109/CVPR.2016.90", authors=["He, K.", "Ren, S."], year=2016
    )
    assert r.exists and r.verified
    assert r.method is VerificationMethod.DOI and r.score == 1.0
    assert r.issues == []
    assert r.work is not None and r.work.retracted is False
    assert cr.call_count == 1  # the retraction check reuses the fresh cached record
    assert r.reference["doi"] == "10.1109/CVPR.2016.90"
    rec = r.record()
    assert rec.verified and rec.work_key == f"doi:{CVPR}"


@pytest.mark.parametrize(
    ("claim", "code", "details"),
    [
        ({"title": "Attention is all you need"}, IssueCode.TITLE_MISMATCH, {"found": "Deep Residual Learning for Image Recognition"}),
        ({"authors": ["Vaswani", "Shazeer"]}, IssueCode.AUTHOR_MISMATCH, {"overlap": 0}),
        ({"year": 2012}, IssueCode.YEAR_MISMATCH, {"claimed": 2012, "found": 2016}),
    ],
)
@respx.mock
async def test_verify_by_doi_metadata_mismatch(tmp_path: Path, claim: dict, code: IssueCode, details: dict) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    r = await service(tmp_path).verify_reference(doi=CVPR, **claim)
    assert r.exists and not r.verified
    assert [i.code for i in r.issues] == [code]
    assert r.issues[0].blocking
    for k, v in details.items():
        assert r.issues[0].details[k] == v


@respx.mock
async def test_verify_doi_not_found_or_invalid(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=RA).mock(return_value=_ra())
    svc = service(tmp_path)
    r = await svc.verify_reference(doi="10.9999/hallucinated")
    assert not r.exists and not r.verified
    assert [(i.code, i.details) for i in r.issues] == [(IssueCode.NOT_FOUND, {"identifier": "doi:10.9999/hallucinated"})]
    r2 = await svc.verify_reference(doi="not-a-doi")
    assert [i.code for i in r2.issues] == [IssueCode.INVALID_IDENTIFIER]
    r3 = await svc.verify_reference()
    assert [i.code for i in r3.issues] == [IssueCode.INSUFFICIENT_INPUT]


@respx.mock
async def test_verify_wrong_doi_but_real_title_is_still_blocked(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=RA).mock(return_value=_ra())
    respx.get(DB).mock(side_effect=dblp_handler())
    r = await service(tmp_path).verify_reference(
        title="Attention is all you need", doi="10.9999/wrong", authors=["Vaswani"], year=2017
    )
    assert r.exists and not r.verified
    assert r.method is VerificationMethod.DBLP and r.work is not None
    assert r.work.ids.dblp == "conf/nips/VaswaniSPUJGKP17"
    assert [i.code for i in r.issues] == [IssueCode.NOT_FOUND]


@respx.mock
async def test_verify_by_arxiv(tmp_path: Path) -> None:
    respx.get(AX).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    svc = service(tmp_path)
    r = await svc.verify_reference(title="Attention is all you need", arxiv="1706.03762v3", authors=["Vaswani, A."], year=2017)
    assert r.verified and r.method is VerificationMethod.ARXIV
    r2 = await svc.verify_reference(arxiv="not_an_id")
    assert [i.code for i in r2.issues] == [IssueCode.INVALID_IDENTIFIER]


@respx.mock
async def test_verify_by_dblp_key(tmp_path: Path) -> None:
    respx.get(DB).mock(side_effect=dblp_handler())
    r = await service(tmp_path).verify_reference(dblp="conf/nips/VaswaniSPUJGKP17", authors=["Vaswani"], year=2017)
    assert r.verified and r.method is VerificationMethod.DBLP and r.score is None


@respx.mock
async def test_verify_title_only_prefers_dblp(tmp_path: Path) -> None:
    db = respx.get(DB).mock(side_effect=dblp_handler())
    cr = respx.get(CR).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    r = await service(tmp_path).verify_reference(title="Attention Is All You Need", authors=["Vaswani, A.", "Shazeer, N."], year=2017)
    assert r.verified and r.method is VerificationMethod.DBLP
    assert r.work is not None and r.work.ids.dblp == "conf/nips/VaswaniSPUJGKP17"
    assert db.call_count == 2 and cr.call_count == 0  # dblp: find + describe
    find_query = db.calls[0].request.url.params["query"]
    assert '?year >= "2016"^^xsd:gYear' in find_query  # the claimed year narrows the dblp lookup


@respx.mock
async def test_verify_title_only_rejects_crossref_copies_then_uses_openalex(tmp_path: Path) -> None:
    respx.get(CR).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    oa = respx.get(OA).mock(return_value=httpx.Response(200, json={"results": [load("openalex.work.by_doi.json")]}))
    svc = service(tmp_path, sources=["crossref", "openalex"])
    r = await svc.verify_reference(title="Attention is all you need", authors=["Vaswani"], year=2017)
    assert r.verified and r.method is VerificationMethod.OPENALEX
    assert r.work is not None and r.work.key == "arxiv:1706.03762"
    # keywords_only: only the title's keywords leave the machine; the hit is checked against the full title
    assert oa.calls.last.request.url.params["search.title"] == "attention need"
    assert r.score == 1.0
    # without a year the posted-content copies are still rejected
    r2 = await svc.verify_reference(title="Attention is all you need", authors=["Vaswani"])
    assert r2.method is VerificationMethod.OPENALEX
    # "full" mode sends the exact title
    full = service(tmp_path / "full", mode="full", sources=["crossref", "openalex"])
    r3 = await full.verify_reference(title="Attention is all you need", authors=["Vaswani"], year=2017)
    assert r3.verified and oa.calls.last.request.url.params["search.title"] == "Attention is all you need"


@respx.mock
async def test_verify_title_only_crossref_strict_match(tmp_path: Path) -> None:
    respx.get(DB).mock(return_value=httpx.Response(500))
    respx.get(CR).mock(return_value=httpx.Response(200, json=load("handmade.crossref.works.query_bibliographic.mixed.json")))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    r = await service(tmp_path).verify_reference(title="Deep Residual Learning for Image Recognition", authors=["Kaiming He"], year=2016)
    assert r.verified and r.method is VerificationMethod.CROSSREF
    assert r.work is not None and r.work.key == f"doi:{CVPR}"
    assert r.issues == []  # the dblp failure does not matter once a match is found


@respx.mock
async def test_verify_title_not_found_lists_candidates(tmp_path: Path) -> None:
    respx.get(DB).mock(side_effect=dblp_handler())
    respx.get(CR).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    respx.get(OA).mock(return_value=httpx.Response(200, json={"results": []}))
    respx.get(AX).mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_not_found.atom.xml")))
    r = await service(tmp_path).verify_reference(title="Attention is all you need", authors=["Smith"], year=2017)
    assert not r.exists and not r.verified and r.work is None
    assert [i.code for i in r.issues] == [IssueCode.NOT_FOUND]
    assert r.candidates and r.candidates[0].ids.dblp == "conf/nips/VaswaniSPUJGKP17"


@respx.mock
async def test_verify_title_sources_down(tmp_path: Path) -> None:
    for url in (DB, CR, OA, AX):
        respx.get(url).mock(return_value=httpx.Response(503))
    r = await service(tmp_path).verify_reference(title="Attention is all you need")
    codes = [i.code for i in r.issues]
    assert codes.count(IssueCode.SOURCE_ERROR) == 4 and codes[-1] is IssueCode.NOT_FOUND
    assert {i.details.get("source") for i in r.issues if i.code is IssueCode.SOURCE_ERROR} == {"dblp", "crossref", "openalex", "arxiv"}


@respx.mock
async def test_verify_identifier_conflict(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    respx.get(AX).mock(return_value=httpx.Response(200, text=text("handmade.arxiv.query.search.atom.xml")))
    r = await service(tmp_path).verify_reference(doi=CVPR, arxiv="1706.03762")
    assert not r.verified
    assert [i.code for i in r.issues] == [IssueCode.IDENTIFIER_CONFLICT]
    assert r.issues[0].details["keys"] == f"doi:{CVPR}, arxiv:1706.03762"


@respx.mock
async def test_verify_retracted_work_is_blocked(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=load("crossref.work.retracted_original.json")))
    r = await service(tmp_path).verify_reference(doi=WAKEFIELD, authors=["Wakefield"], year=1998)
    assert r.exists and not r.verified
    assert [i.code for i in r.issues] == [IssueCode.RETRACTED]
    assert r.issues[0].details["notice"] == "10.1016/s0140-6736(10)60175-4"
    assert r.work is not None and r.work.retracted is True


@respx.mock
async def test_verify_expression_of_concern_is_a_warning(tmp_path: Path) -> None:
    eoc = [{"DOI": "10.1109/eoc.1", "type": "expression_of_concern", "source": "publisher"}]
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message(**{"updated-by": eoc})))
    r = await service(tmp_path).verify_reference(doi=CVPR)
    assert r.verified
    assert [(i.code, i.blocking) for i in r.issues] == [(IssueCode.EXPRESSION_OF_CONCERN, False)]


@respx.mock
async def test_verify_skips_retraction_check_when_asked(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=load("crossref.work.retracted_original.json")))
    r = await service(tmp_path).verify_reference(doi=WAKEFIELD, check_retraction=False)
    assert r.verified  # metadata matched; the caller opted out of the retraction rule


async def test_verify_offline_without_cache(tmp_path: Path) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        r = await service(tmp_path, "off").verify_reference(doi=CVPR)
        assert router.calls.call_count == 0
    assert not r.exists
    assert [i.code for i in r.issues] == [IssueCode.OFFLINE]


@respx.mock
async def test_issue_messages_are_localized(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    r = await service(tmp_path).verify_reference(doi=CVPR, year=2012)
    issue = r.issues[0]
    assert issue.message_key == "literature.issue.year_mismatch"
    assert issue.message("en") == "The year does not match: cited 2012, published 2016."
    assert issue.message("zh-CN") == "年份不符：引用写的是 2012，实际发表于 2016。"


# ============================================================================================
# retraction
# ============================================================================================


@respx.mock
async def test_check_retraction(tmp_path: Path) -> None:
    def crossref(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "97)11096-0" in path:
            return httpx.Response(200, json=load("crossref.work.retracted_original.json"))
        if "10)60175-4" in path:
            return httpx.Response(200, json=load("crossref.work.retraction_notice.json"))
        if "openalex-only" in path:
            return httpx.Response(404, text="Resource not found.")
        return httpx.Response(503)

    def openalex(request: httpx.Request) -> httpx.Response:
        if "openalex-only" in request.url.path:
            return httpx.Response(200, json={**load("openalex.work.retracted.select.json"), "doi": "https://doi.org/10.1000/openalex-only"})
        if "arxiv" in request.url.path:
            return httpx.Response(200, json=load("openalex.work.by_doi.json"))
        return httpx.Response(404)

    respx.get(url__regex=CR_ONE).mock(side_effect=crossref)
    respx.get(url__regex=OA_ONE).mock(side_effect=openalex)
    svc = service(tmp_path)
    assert await svc.check_retraction(WAKEFIELD) is True
    assert await svc.check_retraction("https://doi.org/10.1016/S0140-6736(10)60175-4") is False
    st = await svc.retraction_status("10.1000/openalex-only")
    assert st.retracted is True and st.checked_via == "openalex"
    assert await svc.check_retraction("10.48550/arXiv.1706.03762") is False  # OpenAlex knows arXiv DOIs
    unknown = await svc.retraction_status("10.1000/down")
    assert unknown.retracted is None and unknown.error == "literature.source_unavailable"
    with pytest.raises(InvalidIdentifier):
        await svc.check_retraction("nope")


@respx.mock
async def test_verify_records_every_lookup_for_provenance(tmp_path: Path) -> None:
    respx.get(DB).mock(return_value=httpx.Response(500))
    respx.get(CR).mock(return_value=httpx.Response(200, json=load("handmade.crossref.works.query_bibliographic.mixed.json")))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    r = await service(tmp_path).verify_reference(title="Deep Residual Learning for Image Recognition", authors=["Kaiming He"], year=2016)
    assert r.verified
    assert [(q.source, q.query, q.error) for q in r.lookups] == [
        ("dblp", "title contains: recognition, residual, learning, image; year 2015-2017", "literature.source_unavailable"),
        ("crossref", "query.bibliographic=deep residual learning image recognition he 2016", None),
        ("crossref", f"doi:{CVPR}", None),  # retraction check ...
        ("openalex", f"doi:{CVPR}", None),  # ... cross-checked with OpenAlex
    ]
    assert r.lookups[1].count == 5 and r.lookups[2].count == 1  # five hits checked, one accepted
    full = await service(tmp_path / "full", mode="full").verify_reference(
        title="Deep Residual Learning for Image Recognition", authors=["Kaiming He"], year=2016
    )
    assert [(q.source, q.query) for q in full.lookups][:2] == [
        ("dblp", "title contains: deep residual learning for image recognition; year 2015-2017"),
        ("crossref", "query.bibliographic=Deep Residual Learning for Image Recognition he 2016"),
    ]
    assert r.model_dump(mode="json")["lookups"][0]["source"] == "dblp"


@respx.mock
async def test_verify_identifier_lookups_are_recorded(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    ra = respx.get(url__regex=RA).mock(return_value=_ra())
    r = await service(tmp_path).verify_reference(doi="10.9999/hallucinated")
    assert [(q.source, q.query, q.count) for q in r.lookups] == [
        ("openalex", "doi:10.9999/hallucinated", 0),
        ("crossref", "doi:10.9999/hallucinated", 0),
        ("doi", "ra:10.9999/hallucinated", 0),  # only because neither service knows the DOI
    ]
    assert ra.calls[0].request.headers["user-agent"].startswith("Orange-research-agent/")
    assert "mailto" not in ra.calls[0].request.headers["user-agent"]


@respx.mock
async def test_a_doi_of_another_registration_agency_is_unverifiable_not_fabricated(tmp_path: Path) -> None:
    """A DOI that neither Crossref nor OpenAlex knows but doi.org resolves (CNKI, JaLC, mEDRA …) is not
    evidence of a fabrication: a distinct blocking issue, which the evals count as inconclusive."""
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=RA).mock(return_value=_ra("CNKI"))
    r = await service(tmp_path).verify_reference(doi="10.12345/j.issn.1000-0000.2020.01.001", year=2020)
    assert not r.exists and not r.verified
    assert [(i.code, i.blocking, i.details.get("agency")) for i in r.issues] == [
        (IssueCode.UNVERIFIABLE_REGISTRY, True, "CNKI")
    ]
    assert "CNKI" in r.issues[0].message("en") and "CNKI" in r.issues[0].message("zh-CN")
    # Crossref itself as the agency (or a failing lookup) leaves the answer at "not found"
    respx.get(url__regex=RA).mock(return_value=_ra("Crossref"))
    r2 = await service(tmp_path / "2").verify_reference(doi="10.12345/other")
    assert [i.code for i in r2.issues] == [IssueCode.NOT_FOUND]
    respx.get(url__regex=RA).mock(return_value=httpx.Response(503))
    r3 = await service(tmp_path / "3").verify_reference(doi="10.12345/third")
    assert [i.code for i in r3.issues] == [IssueCode.NOT_FOUND]
    assert r3.lookups[-1].source == "doi" and r3.lookups[-1].error


@respx.mock
async def test_verify_openalex_retraction_flag_counts_when_crossref_does_not_know(tmp_path: Path) -> None:
    """A work found in dblp whose DOI Crossref does not know: OpenAlex' is_retracted still blocks it."""
    describe = {
        "results": {
            "bindings": [
                {"p": {"value": "https://dblp.org/rec/journals/x/W98"}, "pred": {"value": "https://dblp.org/rdf/schema#title"}, "o": {"value": "Ileal-lymphoid-nodular hyperplasia."}},
                {"p": {"value": "https://dblp.org/rec/journals/x/W98"}, "pred": {"value": "https://dblp.org/rdf/schema#doi"}, "o": {"value": f"https://doi.org/{WAKEFIELD.upper()}"}},
            ]
        }
    }
    respx.get(DB).mock(return_value=httpx.Response(200, json=describe))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.retracted.select.json")))
    respx.get(url__regex=RA).mock(return_value=_ra("Crossref"))  # the DOI cross-check: registered
    r = await service(tmp_path, sources=["dblp", "crossref", "openalex"]).verify_reference(dblp="journals/x/W98")
    assert r.exists and not r.verified
    assert r.work is not None and r.work.retracted is True
    assert [i.code for i in r.issues] == [IssueCode.RETRACTED]
    # dblp, the DOI cross-check (Crossref, doi.org), the retraction check (Crossref from the cache, OpenAlex)
    assert [q.source for q in r.lookups] == ["dblp", "crossref", "doi", "crossref", "openalex"]


# ============================================================================================
# regressions (review of 2026-11-27)
# ============================================================================================

SCHEMA = "https://dblp.org/rdf/schema#"


def dblp_record(key: str = "journals/x/Foo20", *, title: str = "Some Paper on Graphs.", doi: str | None = "10.1234/PAPER.1",
                year: str = "2020", author: str = "Ada Lovelace") -> dict[str, Any]:
    """A dblp describe answer for one record (title, year, DOI, one author)."""
    rec = {"value": f"https://dblp.org/rec/{key}"}
    rows = [
        {"p": rec, "pred": {"value": SCHEMA + "title"}, "o": {"value": title}},
        {"p": rec, "pred": {"value": SCHEMA + "yearOfPublication"}, "o": {"value": year}},
        {"p": rec, "pred": {"value": SCHEMA + "signatureDblpName"}, "o": {"value": author}, "ord": {"value": "1"}},
    ]
    if doi:
        rows.append({"p": rec, "pred": {"value": SCHEMA + "doi"}, "o": {"value": f"https://doi.org/{doi}"}})
    return {"results": {"bindings": rows}}


def openalex_record(doi: str, **updates: Any) -> dict[str, Any]:
    rec = dict(load("openalex.work.by_doi.json"))
    rec.update({"doi": f"https://doi.org/{doi}", "ids": {"openalex": rec["id"], "doi": f"https://doi.org/{doi}"}}, **updates)
    return rec


@respx.mock
async def test_retraction_unchecked_blocks_when_crossref_and_openalex_fail(tmp_path: Path) -> None:
    """Plan §5.11: a work whose retraction status could not be checked must not pass the gate."""
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record()))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(503))
    respx.get(url__regex=OA_ONE).mock(side_effect=httpx.ConnectError("offline"))
    respx.get(url__regex=RA).mock(side_effect=httpx.ConnectError("offline"))
    svc = service(tmp_path, sources=["dblp", "crossref", "openalex"])
    r = await svc.verify_reference(dblp="journals/x/Foo20", title="Some Paper on Graphs", authors=["Lovelace"], year=2020)
    assert r.exists and not r.verified
    assert r.work is not None and r.work.retracted is None
    # the DOI cross-check could not ask a registry either: the (unclaimed) DOI is kept, no extra issue
    assert r.work.ids.doi == "10.1234/paper.1"
    assert [(i.code, i.blocking) for i in r.issues] == [(IssueCode.RETRACTION_UNCHECKED, True)]
    assert r.issues[0].details == {"reason": "error", "code": "literature.source_unavailable"}
    assert [(q.source, q.error) for q in r.lookups][1:] == [
        ("crossref", "literature.source_unavailable"),
        ("doi", "literature.source_unavailable"),
        ("crossref", "literature.source_unavailable"),
        ("openalex", "literature.source_unavailable"),
    ]
    record = r.record()
    assert not record.verified and [i.code for i in record.issues] == [IssueCode.RETRACTION_UNCHECKED]
    assert r.issues[0].message("en") == (
        "Retraction status could not be checked (literature.source_unavailable); verify again when online."
    )
    assert r.issues[0].message("zh-CN") == "暂时无法核查是否已撤稿（literature.source_unavailable），请联网后重新核验。"


@respx.mock
async def test_retraction_unchecked_when_no_retraction_source_is_enabled(tmp_path: Path) -> None:
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record()))
    respx.get(url__regex=RA).mock(return_value=_ra("Crossref"))  # the DOI cross-check: registered
    r = await service(tmp_path, sources=["dblp", "arxiv"]).verify_reference(dblp="journals/x/Foo20")
    assert r.exists and not r.verified
    assert [(i.code, i.details) for i in r.issues] == [(IssueCode.RETRACTION_UNCHECKED, {"reason": "no_source", "code": ""})]
    assert "Crossref and OpenAlex" in r.issues[0].message("en")
    assert "Crossref 和 OpenAlex" in r.issues[0].message("zh-CN")
    # a work without a DOI has nothing to check
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record(doi=None)))
    r2 = await service(tmp_path / "b", sources=["dblp"]).verify_reference(dblp="journals/x/Foo20")
    assert r2.verified and r2.issues == []


@respx.mock
async def test_retraction_is_checked_via_openalex_when_crossref_is_disabled(tmp_path: Path) -> None:
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record(doi="10.1234/RETRACTED.1")))
    oa = respx.get(url__regex=OA_ONE).mock(
        return_value=httpx.Response(200, json=openalex_record("10.1234/retracted.1", is_retracted=True))
    )
    respx.get(url__regex=RA).mock(return_value=_ra("Crossref"))  # the DOI cross-check: registered
    svc = service(tmp_path, sources=["dblp", "openalex"])
    r = await svc.verify_reference(dblp="journals/x/Foo20")
    assert not r.verified and [i.code for i in r.issues] == [IssueCode.RETRACTED]
    assert r.work is not None and r.work.retracted is True and oa.call_count == 1
    assert await svc.check_retraction("10.1234/retracted.1") is True


@respx.mock
async def test_check_retraction_agrees_with_verify_when_only_openalex_knows(tmp_path: Path) -> None:
    """Crossref has no ``updated-by`` but OpenAlex says retracted: both APIs answer "retracted"."""
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=openalex_record(CVPR, is_retracted=True)))
    svc = service(tmp_path)
    r = await svc.verify_reference(doi=CVPR)
    assert IssueCode.RETRACTED in [i.code for i in r.issues]
    status = await svc.retraction_status(CVPR)
    assert status.retracted is True and status.checked_via == "openalex"
    assert [n.source for n in status.notices] == ["openalex"]
    assert await svc.check_retraction(CVPR) is True


@respx.mock
async def test_crossref_answer_stands_when_the_openalex_cross_check_fails(tmp_path: Path) -> None:
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(503))
    status = await service(tmp_path).retraction_status(CVPR)
    assert status.retracted is False and status.checked_via == "crossref" and status.error is None


@respx.mock
async def test_datacite_doi_is_a_source_error_not_not_found_when_openalex_is_down(tmp_path: Path) -> None:
    """Crossref does not hold DataCite DOIs (Zenodo): its 404 cannot prove the DOI does not exist."""
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(503))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    svc = service(tmp_path)
    r = await svc.verify_reference(doi="10.5281/zenodo.1234567")
    assert [i.code for i in r.issues] == [IssueCode.SOURCE_ERROR]
    assert r.issues[0].details == {"source": "openalex", "code": "literature.source_unavailable"}
    with pytest.raises(SourceUnavailable):
        await svc.get("doi:10.5281/zenodo.1234567")


UNPUBLISHED = "Using our unpublished trick of entropy-gated retrieval to halve hallucinations in medical LLMs"


def mock_empty_title_lookups(router: respx.MockRouter) -> None:
    router.get(DB).mock(return_value=httpx.Response(200, json={"results": {"bindings": []}}))
    router.get(CR).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    router.get(OA).mock(return_value=httpx.Response(200, json={"results": []}))
    router.get(AX).mock(return_value=httpx.Response(200, text=text("arxiv.query.id_list_not_found.atom.xml")))


@respx.mock
async def test_keywords_only_never_sends_a_claimed_title_verbatim(tmp_path: Path) -> None:
    """A hallucinated citation title is often a paraphrase of the user's unpublished idea."""
    from urllib.parse import unquote_plus

    from orange_core.literature.keywords import extract_keywords

    mock_empty_title_lookups(respx.mock)
    r = await service(tmp_path).verify_reference(title=UNPUBLISHED, authors=["Zhang"], year=2026)
    assert not r.exists and [i.code for i in r.issues] == [IssueCode.NOT_FOUND]
    sent = [unquote_plus(str(c.request.url)).casefold() for c in respx.calls]
    assert {c.request.url.host for c in respx.calls} == {"sparql.dblp.org", "api.crossref.org", "api.openalex.org", "export.arxiv.org"}
    for url in sent:
        assert UNPUBLISHED.casefold() not in url
        assert "our unpublished" not in url and "trick of entropy" not in url and "to halve" not in url
    keywords = keywords_only(UNPUBLISHED)
    assert keywords == "unpublished trick entropy-gated retrieval halve hallucinations medical llms"
    params = {c.request.url.host: c.request.url.params for c in respx.calls}
    assert params["api.crossref.org"]["query.bibliographic"] == f"{keywords} zhang 2026"
    assert params["api.openalex.org"]["search.title"] == keywords
    assert params["export.arxiv.org"]["search_query"] == " AND ".join(f'ti:"{t}"' for t in extract_keywords(UNPUBLISHED)[:8])
    sparql = params["sparql.dblp.org"]["query"]
    assert '"hallucinations"' in sparql and '"unpublished"' in sparql and "using" not in sparql
    # the provenance log shows exactly that
    assert [q.query for q in r.lookups] == [
        "title contains: hallucinations, unpublished, retrieval, entropy; year 2025-2027",
        f"query.bibliographic={keywords} zhang 2026",
        f"search.title={keywords}",
        "search_query=" + " AND ".join(f'ti:"{t}"' for t in extract_keywords(UNPUBLISHED)[:8]),
    ]


@respx.mock
async def test_full_mode_sends_the_claimed_title(tmp_path: Path) -> None:
    mock_empty_title_lookups(respx.mock)
    await service(tmp_path, mode="full").verify_reference(title=UNPUBLISHED, year=2026)
    params = {c.request.url.host: c.request.url.params for c in respx.calls}
    assert params["api.openalex.org"]["search.title"] == UNPUBLISHED
    assert params["api.crossref.org"]["query.bibliographic"] == f"{UNPUBLISHED} 2026"


@respx.mock
async def test_dblp_records_without_authors_cannot_verify_claimed_authors(tmp_path: Path) -> None:
    """dblp's describe query fails: the bare records must not switch the author check off."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "VALUES ?p" in request.url.params["query"]:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json=load("handmade.dblp.sparql.find.json"))

    respx.get(DB).mock(side_effect=handler)
    svc = service(tmp_path, sources=["dblp"])
    r = await svc.verify_reference(title="Attention Is All You Need", authors=["Hinton", "LeCun", "Bengio"], year=2017)
    assert not r.verified and not r.exists
    assert [i.code for i in r.issues] == [IssueCode.SOURCE_ERROR, IssueCode.NOT_FOUND]
    assert r.lookups[0].source == "dblp" and r.lookups[0].error == "literature.source_unavailable"


@respx.mock
async def test_title_match_without_authors_is_not_accepted_when_authors_are_claimed(tmp_path: Path) -> None:
    record = {**load("openalex.work.by_doi.json"), "authorships": []}
    respx.get(OA).mock(return_value=httpx.Response(200, json={"results": [record]}))
    svc = service(tmp_path, sources=["openalex"])
    r = await svc.verify_reference(title="Attention is all you need", authors=["Hinton", "LeCun"], year=2017)
    assert not r.exists and [i.code for i in r.issues] == [IssueCode.NOT_FOUND]
    assert [w.key for w in r.candidates] == ["arxiv:1706.03762"]  # shown as a near miss
    # without claimed authors there is nothing to check: title + year are enough
    r2 = await svc.verify_reference(title="Attention is all you need", year=2017)
    assert r2.verified and r2.method is VerificationMethod.OPENALEX


@respx.mock
async def test_html_page_from_a_source_is_a_source_error(tmp_path: Path) -> None:
    """A captive portal (200 text/html) is a failed source, not a crash (no raw JSONDecodeError)."""
    portal = httpx.Response(200, text="<html>Please log in</html>", headers={"content-type": "text/html"})
    respx.get(OA).mock(return_value=portal)
    respx.get(CR).mock(return_value=httpx.Response(200, json=load("crossref.works.query_bibliographic.polite.json")))
    svc = service(tmp_path, sources=["openalex", "crossref"])
    res = await svc.search("attention transformer")
    assert res.source_errors == {"openalex": "literature.source_unavailable"} and len(res) > 0
    respx.get(url__regex=OA_ONE).mock(return_value=portal)
    respx.get(url__regex=CR_ONE).mock(return_value=portal)
    with pytest.raises(SourceUnavailable):
        await svc.get(f"doi:{CVPR}")
    r = await svc.verify_reference(doi=CVPR)
    assert [i.code for i in r.issues] == [IssueCode.SOURCE_ERROR]
    assert await svc.check_retraction(CVPR) is None


@respx.mock
async def test_truncated_json_is_a_source_error(tmp_path: Path) -> None:
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404, json={}))
    respx.get(url__regex=CR_ONE).mock(
        return_value=httpx.Response(200, content=b'{"status":"ok","message":{', headers={"content-type": "application/json"})
    )
    r = await service(tmp_path).verify_reference(doi=CVPR)
    assert not r.verified and [i.code for i in r.issues] == [IssueCode.SOURCE_ERROR]
    assert r.issues[0].details == {"source": "crossref", "code": "literature.source_unavailable"}


@respx.mock
async def test_failed_search_sources_keep_the_outgoing_query(tmp_path: Path) -> None:
    routes = mock_search_endpoints(respx.mock)
    routes["crossref"].mock(return_value=httpx.Response(500))
    res = await service(tmp_path).search(IDEA)
    failed = next(r for r in res.requests if r.source == "crossref")
    assert failed.query == res.outgoing_query == keywords_only(IDEA) and failed.error == "literature.source_unavailable"
    for route in routes.values():
        route.mock(return_value=httpx.Response(503))
    with pytest.raises(SourceUnavailable) as info:
        await service(tmp_path / "b").search(IDEA)
    assert info.value.details["outgoing_query"] == keywords_only(IDEA)


@respx.mock
async def test_failed_title_lookups_keep_the_outgoing_query(tmp_path: Path) -> None:
    for url in (CR, OA):
        respx.get(url).mock(return_value=httpx.Response(503))
    r = await service(tmp_path, sources=["crossref", "openalex"]).verify_reference(
        title="Deep Residual Learning for Image Recognition", authors=["He"], year=2016
    )
    assert [(q.source, q.query, q.error) for q in r.lookups] == [
        ("crossref", "query.bibliographic=deep residual learning image recognition he 2016", "literature.source_unavailable"),
        ("openalex", "search.title=deep residual learning image recognition", "literature.source_unavailable"),
    ]


@respx.mock
async def test_novelty_provenance_includes_queries_whose_sources_all_failed(tmp_path: Path) -> None:
    from orange_core.literature.queries import cheap_novelty_candidates

    respx.get(OA).mock(return_value=httpx.Response(503, text="down"))
    respx.get(CR).mock(return_value=httpx.Response(503, text="down"))
    svc = service(tmp_path, sources=["openalex", "crossref"])
    res = await cheap_novelty_candidates(svc, ["retrieval augmented generation"])
    assert respx.calls.call_count == 2  # the query did leave the machine ...
    assert res.outgoing_queries == ["retrieval augmented generation"]  # ... and the log says so
    assert res.errors == {"retrieval augmented generation": "literature.source_unavailable"}


@respx.mock
async def test_cached_records_keep_their_retrieval_time(tmp_path: Path) -> None:
    """Provenance: a record served from a 5-day-old cache entry was retrieved 5 days ago, not now."""
    from datetime import UTC, datetime, timedelta

    from orange_core.clock import frozen_clock

    oa = respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    cr = respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    t0 = datetime(2026, 11, 20, 9, tzinfo=UTC)
    with frozen_clock(t0) as clock:
        svc = service(tmp_path, mode="full", sources=["openalex"])
        first = await svc.get("arxiv:1706.03762")
        cr_svc = service(tmp_path / "cr", mode="full", sources=["crossref"])
        cr_first = await cr_svc.get(f"doi:{CVPR}")
        clock.advance(timedelta(days=5))
        second = await svc.get("arxiv:1706.03762")
        cr_second = await cr_svc.get(f"doi:{CVPR}")
    assert oa.call_count == 1 and cr.call_count == 1  # cache hits
    assert first is not None and second is not None and second.retrieved_at == first.retrieved_at == t0
    assert cr_first is not None and cr_second is not None and cr_second.retrieved_at == t0


@respx.mock
async def test_retraction_status_unknown_to_every_registry_is_a_warning(tmp_path: Path) -> None:
    """Both services answered and neither knows the DOI (no Retraction Watch data can exist)."""
    respx.get(DB).mock(return_value=httpx.Response(200, json=dblp_record(doi="10.5281/zenodo.42")))
    respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(404, text="Resource not found."))
    respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(404))
    # the DOI cross-check: doi.org names DataCite, whose API does not hold the record (yet): registered
    respx.get(url__regex=RA).mock(return_value=_ra("DataCite"))
    dc = respx.get(url__regex=r"https://api\.datacite\.org/dois/.+").mock(
        return_value=httpx.Response(404, json=load("datacite.dois.404.json"))
    )
    r = await service(tmp_path, sources=["dblp", "crossref", "openalex"]).verify_reference(dblp="journals/x/Foo20")
    assert r.verified and dc.call_count == 1
    assert [(i.code, i.blocking, i.details["reason"]) for i in r.issues] == [(IssueCode.RETRACTION_UNCHECKED, False, "unknown")]
    assert "Neither Crossref nor OpenAlex" in r.issues[0].message("en")
    assert "都没有收录" in r.issues[0].message("zh-CN")


@respx.mock
async def test_recheck_retraction_can_refuse_cached_answers(tmp_path: Path) -> None:
    """A forced re-check (``max_age=timedelta(0)``) asks Crossref and OpenAlex again; otherwise cached
    answers are used, and ``fetched_at`` is when the (oldest) answer was given. Offline the cache still
    answers."""
    from datetime import UTC, datetime, timedelta

    from orange_core.clock import frozen_clock

    cr = respx.get(url__regex=CR_ONE).mock(return_value=httpx.Response(200, json=cvpr_message()))
    oa = respx.get(url__regex=OA_ONE).mock(return_value=httpx.Response(200, json=load("openalex.work.by_doi.json")))
    t0 = datetime(2026, 11, 20, 9, tzinfo=UTC)
    with frozen_clock(t0) as clock:
        svc = service(tmp_path)
        first, _ = await svc.recheck_retraction(CVPR)
        assert first.retracted is False and first.fetched_at == t0
        assert (cr.call_count, oa.call_count) == (1, 1)
        clock.advance(timedelta(hours=3))
        cached, _ = await svc.recheck_retraction(CVPR)
        assert (cr.call_count, oa.call_count) == (1, 1)  # both from the cache
        assert cached.retracted is False and cached.fetched_at == t0
        clock.advance(timedelta(hours=1))
        fresh, _ = await svc.recheck_retraction(CVPR, max_age=timedelta(0))
        assert (cr.call_count, oa.call_count) == (2, 2)  # asked again
        assert fresh.retracted is False and fresh.fetched_at == t0 + timedelta(hours=4)
        # OpenAlex fails: the Crossref answer alone, and its time
        clock.advance(timedelta(hours=1))
        oa.mock(return_value=httpx.Response(503))
        cr_fresh, _ = await svc.recheck_retraction(CVPR, max_age=timedelta(hours=0.5))
        assert (cr.call_count, oa.call_count) == (3, 3) and cr_fresh.fetched_at == t0 + timedelta(hours=5)
        # offline: the cache answers whatever its age; the older (OpenAlex) answer dates the status
        offline, _ = await service(tmp_path, "off").recheck_retraction(CVPR, max_age=timedelta(0))
        assert (cr.call_count, oa.call_count) == (3, 3)
        assert offline.retracted is False and offline.fetched_at == t0 + timedelta(hours=4)
