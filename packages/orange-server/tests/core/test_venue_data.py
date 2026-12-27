"""Ranking-list routes: imports, ranks, downloads (CCF / DOAJ) and OpenAlex venue facts (plan D9)."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_core.venues import ccf

JCR_CSV = (
    "Journal name,ISSN,eISSN,JIF Quartile,Edition\n"
    "JOURNAL OF COMPUTATIONAL PHYSICS,0021-9991,1090-2716,Q1,SCIE\n"
    "Some Namesake Journal,1234-5679,,Q3,SCIE\n"
)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _events(ow: Any, kind: str) -> list[Any]:
    return [e for e in ow.workspace.events.read_all() if e.type == kind]


def test_import_list_rank_and_remove(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    body = {"content_base64": _b64(JCR_CSV), "filename": "jcr.csv", "system": "jcr", "edition": "JCR 2025"}
    r = api.post("/api/venues/imports", {**body, "workspace": ws_id}, params={"locale": "zh-CN"})
    assert r.status_code == 201, r.text
    data = r.json()
    (result,) = data["results"]
    assert result["system"] == "jcr" and result["count"] == 2
    assert any(w["code"] == "jcr_year_warning" and "JCR" in w["message"] for w in result["warnings"])
    # the warning carries params so the UI can render venues.import.<code> in its own locale
    jcr_warning = next(w for w in result["warnings"] if w["code"] == "jcr_year_warning")
    assert jcr_warning["params"] == {"system": "jcr", "edition": "JCR 2025"}
    assert [i["key"] for i in data["items"]] == ["jcr-jcr-2025"]
    assert len(_events(ow, "venue.imported")) == 1
    lists = api.get("/api/venues/imports").json()["items"]
    assert lists[0]["label"] and lists[0]["count"] == 2 and lists[0]["sources"] == ["csv:jcr.csv"]
    ranks = api.get("/api/venues/ranks", params={"q": "0021-9991"}).json()["items"]
    assert [(x["system"], x["tier"]) for x in ranks] == [("jcr", "Q1")]
    venues = api.get(f"/api/workspaces/{ws_id}/venues").json()
    jcp = next(p for p in venues["profiles"] if p["id"] == "venue/jcp")
    assert [(x["system"], x["tier"]) for x in jcp["imported_ranks"]] == [("jcr", "Q1")]
    jcr = next(s for s in venues["available_systems"] if s["id"] == "jcr")
    assert jcr["imported"] == 2
    removed = api.delete("/api/venues/imports/jcr-jcr-2025").json()["removed"]
    assert removed["count"] == 2
    assert api.get("/api/venues/imports").json()["items"] == []
    err(api.delete("/api/venues/imports/jcr-jcr-2025"), 404, "venues.import_not_found")


def test_import_by_path_and_bad_requests(api: Any, tmp_path: Path, err: Any) -> None:
    path = tmp_path / "list.csv"
    path.write_text(JCR_CSV, encoding="utf-8")
    r = api.post("/api/venues/imports", {"path": str(path), "system": "jcr", "edition": "JCR 2025"})
    assert r.status_code == 201, r.text
    assert r.json()["results"][0]["sources"] == ["csv:list.csv"]
    both = {"path": str(path), "content_base64": _b64(JCR_CSV)}
    assert api.post("/api/venues/imports", both).status_code == 422
    err(api.post("/api/venues/imports", {"content_base64": "%%%"}), 422, "validation_failed")
    no_edition = "Name,ISSN,Quartile\nA journal,0021-9991,Q1\n"
    e = err(
        api.post("/api/venues/imports", {"content_base64": _b64(no_edition), "system": "jcr"}),
        422,
        "venues.import_failed",
    )
    assert e["details"]["hint"] == "edition"


def test_evaluation_basis_is_validated_and_canonicalised(api: Any, ws_id: str, err: Any) -> None:
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["cas", "sjr", "CAS"]}})
    assert r.status_code == 200, r.text
    assert api.get(f"/api/workspaces/{ws_id}/config").json()["venues"]["systems"] == ["cas2025", "sjr"]
    e = err(
        api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["abdc"]}}),
        422,
        "venues.unknown_system",
    )
    assert e["details"]["system"] == "abdc"
    custom = "Name,System,Tier,Edition\nSome Journal,abdc,A*,2025\n"
    assert api.post("/api/venues/imports", {"content_base64": _b64(custom)}).status_code == 201
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["abdc", "ccf"]}})
    assert r.status_code == 200, r.text


def test_removing_the_last_list_of_a_basis_system_does_not_lock_the_basis(
    api: Any, ws_id: str, err: Any
) -> None:
    custom = "Name,System,Tier,Edition\nSome Journal,abdc,A*,2025\n"
    assert api.post("/api/venues/imports", {"content_base64": _b64(custom)}).status_code == 201
    key = api.get("/api/venues/imports").json()["items"][0]["key"]
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["abdc"]}}).status_code == 200
    assert api.delete(f"/api/venues/imports/{key}").status_code == 200
    venues = api.get(f"/api/workspaces/{ws_id}/venues").json()
    assert venues["systems"] == ["abdc"]
    stale = next(s for s in venues["available_systems"] if s["id"] == "abdc")
    assert stale["missing"] is True and stale["custom"] is True and stale["imported"] == 0
    # the web resends the whole basis: keeping the stale id while adding CCF is accepted …
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["abdc", "ccf"]}})
    assert r.status_code == 200, r.text
    # … and so is taking it out; afterwards it cannot come back without a list
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["ccf"]}})
    assert r.status_code == 200, r.text
    assert all(s["id"] != "abdc" for s in api.get(f"/api/workspaces/{ws_id}/venues").json()["available_systems"])
    err(
        api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"systems": ["ccf", "abdc"]}}),
        422,
        "venues.unknown_system",
    )


def test_import_tier_option_suffixes_and_no_content_echo(api: Any, tmp_path: Path, err: Any) -> None:
    cssci = tmp_path / "cssci.csv"
    cssci.write_text("期刊名称,ISSN\n管理世界,1002-5502\n", encoding="utf-8")
    e = err(
        api.post("/api/venues/imports", {"path": str(cssci), "system": "cssci", "edition": "2025"}),
        422,
        "venues.import_failed",
    )
    assert e["details"]["hint_tier"] == "tier"
    body = {"path": str(cssci), "system": "cssci", "edition": "2025", "tier": "core"}
    r = api.post("/api/venues/imports", body)
    assert r.status_code == 201, r.text
    assert api.get("/api/venues/ranks", params={"q": "1002-5502"}).json()["items"][0]["tier"] == "core"
    secret = tmp_path / "id_token"
    secret.write_text("TOP-SECRET-TOKEN-abc123,second\n", encoding="utf-8")
    e = err(api.post("/api/venues/imports", {"path": str(secret)}), 422, "venues.import_failed")
    assert e["details"]["reason"] == "suffix"
    renamed = tmp_path / "secret.txt"
    renamed.write_text("TOP-SECRET-TOKEN-abc123,second\n", encoding="utf-8")
    r = api.post("/api/venues/imports", {"path": str(renamed), "system": "jcr", "edition": "2025"})
    assert r.status_code == 422 and "TOP-SECRET" not in r.text


def test_imports_lists_name_the_download_hosts(api: Any) -> None:
    data = api.get("/api/venues/imports").json()
    assert data["downloads"]["doaj"] == ["doaj.org", "doaj-live-journal-csv.s3.amazonaws.com"]
    assert data["downloads"]["ccf"] == ["www.ccf.org.cn", "api.openalex.org", "ccfddl.com"]
    assert data["official_pages"] == {"ccf": ccf.CCF_LANDING_URL}


def test_a_busy_imports_folder_is_409(api: Any, err: Any, monkeypatch: Any) -> None:
    import filelock
    from orange_core.venues import importers

    monkeypatch.setattr(importers, "IMPORTS_LOCK_TIMEOUT_S", 0.05)
    importers.imports_dir().mkdir(parents=True, exist_ok=True)
    with filelock.FileLock(str(importers.imports_dir() / ".imports.lock")):
        err(
            api.post("/api/venues/imports", {"content_base64": _b64(JCR_CSV), "system": "jcr", "edition": "1"}),
            409,
            "venues.imports_busy",
        )


def test_venues_view_reports_the_basis_with_canonical_ids(api: Any, ws_id: str, ow: Any) -> None:
    """A hand-written ``systems = ["cas", …]`` matches the ``cas2025`` entry of ``available_systems``."""
    toml = ow.workspace.root / "orange.toml"
    text = toml.read_text(encoding="utf-8")
    line = 'systems = ["cas", "CCF", "cas2025"]'
    if re.search(r"^systems\s*=", text, re.M):
        text = re.sub(r"^systems\s*=.*$", line, text, count=1, flags=re.M)
    else:
        text = text.replace("[venues]", f"[venues]\n{line}", 1)
    toml.write_text(text, encoding="utf-8")
    assert api.post(f"/api/workspaces/{ws_id}/config/reload").status_code == 200
    venues = api.get(f"/api/workspaces/{ws_id}/venues").json()
    assert venues["systems"] == ["cas2025", "ccf"]
    assert {"cas2025", "ccf"} <= {s["id"] for s in venues["available_systems"]}


# ----------------------------------------------------------------------------- downloads


def _ccf_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith(ccf.CCF_LANDING_URL):
        return httpx.Response(200, text="<html>no link</html>")
    if url.startswith(ccf.CCF7_PDF_URL.split("?")[0]):
        return httpx.Response(200, content=b"%PDF-1.4 synthetic")
    if "/source-lists" in url:
        return httpx.Response(200, json={"results": []})
    if "api.openalex.org/sources" in url:
        return httpx.Response(200, json={"meta": {"count": 0}, "results": []})
    if url.startswith("https://ccfddl.com/"):
        allconf = [
            {"title": "XYZ", "description": "Unofficial Conference", "rank": {"ccf": "C"}, "dblp": "xyz"}
        ]
        return httpx.Response(200, json=allconf)
    return httpx.Response(404)


@pytest.fixture
def synthetic_pdf(monkeypatch: Any) -> None:
    from orange_core.venues.ccf import Chunk

    h = 11.05
    chunks = [
        Chunk(1, 380.0, 550.0, 16.0, "（2026年）"),
        Chunk(1, 266.6, 504.3, 23.05, "中国计算机学会推荐国际学术会议"),
        Chunk(1, 70.4, 427.3, 15.95, "一、A 类"),
        Chunk(1, 85.7, 371.6, h, "序号"),
        Chunk(1, 155.8, 371.6, h, " 会议简称"),
        Chunk(1, 343.2, 371.6, h, " 会议全称"),
        Chunk(1, 508.6, 371.6, h, " 出版社"),
        Chunk(1, 656.3, 371.6, h, " 网址"),
        Chunk(1, 93.9, 349.1, h, "1"),
        Chunk(1, 160.0, 349.1, h, " ICLR"),
        Chunk(1, 230.0, 349.1, 10.45, " International"),
        Chunk(1, 300.0, 349.1, 10.45, "Conference"),
        Chunk(1, 360.0, 349.1, 10.45, "on"),
        Chunk(1, 375.0, 349.1, 10.45, "Learning"),
        Chunk(1, 420.0, 349.1, 10.45, "Representations"),
        Chunk(1, 505.0, 349.1, h, " OpenReview"),
        Chunk(1, 559.3, 349.1, 10.45, " http://dblp.uni-trier.de/db/conf/iclr/"),
    ]
    monkeypatch.setattr(ccf, "_chunks_from_pdf", lambda data: chunks)
    monkeypatch.setattr(ccf, "_EXPECTED_MIN", {})


def test_download_ccf(api: Any, state: Any, ws_id: str, ow: Any, synthetic_pdf: None) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ccf_handler(request)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    state.extras["venues.delay_s"] = 0
    r = api.post("/api/venues/downloads/ccf", {"workspace": ws_id})
    assert r.status_code == 201, r.text
    data = r.json()
    lists = {i["key"]: i for i in data["items"]}
    assert lists["ccf-7th-2026"]["attributions"] == ["ccf_official", "ccfddl"]
    assert len(lists["ccf-7th-2026"]["attribution_texts"]) == 2
    assert data["report"]["official"] is True and data["report"]["counts"] == {"conference-A": 1}
    assert data["report"]["pdf_url"] == ccf.CCF7_PDF_URL
    codes = {w["code"] for res in data["results"] for w in res["warnings"]}
    assert {"ccf_pdf_changed", "ccf_unconfirmed"} <= codes
    assert _events(ow, "venue.imported")
    ranks = api.get("/api/venues/ranks", params={"q": "ICLR"}).json()
    assert [(x["system"], x["tier"], x["attribution"]) for x in ranks["items"]] == [
        ("ccf", "A", "ccf_official")
    ]
    assert ranks["attributions"] and "ccf.org.cn" in ranks["attributions"][0]


def test_download_ccf_respects_a_disabled_openalex_and_keeps_the_email_private(
    api: Any, state: Any, ws_id: str, synthetic_pdf: None
) -> None:
    from orange_core.config import ApiConfig

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ccf_handler(request)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    state.extras["venues.delay_s"] = 0
    state.app_config.apis["contact"] = ApiConfig(kind="crossref", mailto="someone@example.org")
    state.app_config.apis["openalex"] = ApiConfig(kind="openalex", enabled=False)
    r = api.post("/api/venues/downloads/ccf", {"workspace": ws_id})
    assert r.status_code == 201, r.text
    assert "api.openalex.org" not in {x.url.host for x in seen}
    assert r.json()["report"]["hosts"] == ["www.ccf.org.cn", "ccfddl.com"]
    assert all("someone@example.org" not in x.headers["User-Agent"] for x in seen)
    # enabled in the app but left out of the project's literature sources: not contacted either
    del state.app_config.apis["openalex"]
    api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"sources": ["crossref", "arxiv"]}})
    seen.clear()
    assert api.post("/api/venues/downloads/ccf", {"workspace": ws_id}).status_code == 201
    assert seen and "api.openalex.org" not in {x.url.host for x in seen}
    # otherwise OpenAlex is asked, with the contact e-mail for its polite pool only
    seen.clear()
    assert api.post("/api/venues/downloads/ccf", {}).status_code == 201
    openalex = [x for x in seen if x.url.host == "api.openalex.org"]
    assert openalex and all("someone@example.org" in x.headers["User-Agent"] for x in openalex)
    assert all("someone@example.org" not in x.headers["User-Agent"] for x in seen if x not in openalex)


def test_downloads_refused_offline_and_in_demo_mode(
    api: Any, state: Any, ws_id: str, err: Any, monkeypatch: Any
) -> None:
    state.extras["venues.http_transport"] = httpx.MockTransport(lambda request: httpx.Response(500))
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"external_search": "off"}})
    assert r.status_code == 200, r.text
    e = err(api.post("/api/venues/downloads/ccf", {"workspace": ws_id}), 409, "venues.offline")
    assert e["details"]["reason"] == "external_search_off"
    err(api.post("/api/venues/downloads/doaj", {"workspace": ws_id}), 409, "venues.offline")
    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    e = err(api.post("/api/venues/downloads/ccf", {}), 409, "venues.offline")
    assert e["details"]["reason"] == "demo"


def test_download_failure_is_502(api: Any, state: Any, err: Any, synthetic_pdf: None) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    state.extras["venues.http_transport"] = httpx.MockTransport(fail)
    state.extras["venues.delay_s"] = 0
    err(api.post("/api/venues/downloads/ccf", {}), 502, "venues.download_failed")
    err(api.post("/api/venues/downloads/doaj", {}), 502, "venues.download_failed")


def test_download_ccf_refused_by_the_site_is_502(api: Any, state: Any, err: Any, synthetic_pdf: None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(ccf.CCF_LANDING_URL) or url.startswith(ccf.CCF7_PDF_URL.split("?")[0]):
            return httpx.Response(403, text="<html>challenge</html>")
        raise httpx.ConnectError("no route", request=request)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    state.extras["venues.delay_s"] = 0
    e = err(api.post("/api/venues/downloads/ccf", {}), 502, "venues.ccf_site_refused")
    # the short landing page survives redaction (the direct PDF URL would not)
    assert e["details"]["url"] == ccf.CCF_LANDING_URL
    assert e["details"]["status"] == 403
    assert api.get("/api/venues/imports").json()["items"] == []


# ----------------------------------------------------------------------------- CCF file import


def _pdf_b64() -> str:
    return base64.b64encode(b"%PDF-1.4 synthetic").decode("ascii")


def test_import_ccf_file_uploads_the_official_list(
    api: Any, state: Any, ws_id: str, ow: Any, synthetic_pdf: None
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ccf_handler(request)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    state.extras["venues.delay_s"] = 0
    r = api.post("/api/venues/imports/ccf", {"content_base64": _pdf_b64(), "workspace": ws_id})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["report"]["official"] is True and data["report"]["user_file"] is True
    assert data["report"]["counts"] == {"conference-A": 1}
    assert data["report"]["hosts"] == ["api.openalex.org", "ccfddl.com"]
    codes = {w["code"] for res in data["results"] for w in res["warnings"]}
    assert {"ccf_from_file", "ccf_pdf_changed", "ccf_unconfirmed"} <= codes
    assert len(_events(ow, "venue.imported")) == 1
    assert seen and "www.ccf.org.cn" not in {x.url.host for x in seen}
    ranks = api.get("/api/venues/ranks", params={"q": "ICLR"}).json()
    assert [(x["system"], x["tier"]) for x in ranks["items"]] == [("ccf", "A")]
    assert ranks["items"][0]["source"].startswith("pdf:sha256-")


def test_import_ccf_file_works_offline(
    api: Any, state: Any, ws_id: str, synthetic_pdf: None, monkeypatch: Any
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    state.extras["venues.delay_s"] = 0
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"external_search": "off"}})
    assert r.status_code == 200, r.text
    r = api.post("/api/venues/imports/ccf", {"content_base64": _pdf_b64(), "workspace": ws_id})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["report"]["official"] is True and data["report"]["hosts"] == []
    codes = {w["code"] for res in data["results"] for w in res["warnings"]}
    assert "ccf_enrichment_skipped" in codes
    assert not seen
    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    r = api.post("/api/venues/imports/ccf", {"content_base64": _pdf_b64()})
    assert r.status_code == 201, r.text
    assert r.json()["report"]["official"] is True
    assert not seen


def test_import_ccf_file_bad_requests(api: Any, err: Any) -> None:
    err(api.post("/api/venues/imports/ccf", {"content_base64": "%%%"}), 422, "validation_failed")
    e = err(
        api.post("/api/venues/imports/ccf", {"content_base64": _b64("<html>a page, not a PDF</html>")}),
        422,
        "venues.ccf_file_rejected",
    )
    assert e["details"]["reason"] == "not_pdf"
    assert e["details"]["url"] == ccf.CCF_LANDING_URL
    empty = err(api.post("/api/venues/imports/ccf", {"content_base64": ""}), 422, "venues.ccf_file_rejected")
    assert empty["details"]["reason"] == "not_pdf"
    assert e["details"]["expected_edition"] == "7th-2026"
    assert "a page, not a PDF" not in json.dumps(e)
    # no path and no file name are accepted: content_base64 is the only source
    err(api.post("/api/venues/imports/ccf", {"path": "/tmp/ccf.pdf"}), 422, "validation_failed")
    err(api.post("/api/venues/imports/ccf", {}), 422, "validation_failed")


def test_download_doaj(api: Any, state: Any, err: Any) -> None:
    csv = (
        "Journal title,URL in DOAJ,Journal ISSN (print version),Journal EISSN (online version),APC\n"
        "Open Physics Journal,https://doaj.org/toc/abc,1234-5679,,Yes\n"
    )
    seen: list[httpx.Request] = []
    target = {"location": "https://doaj-live-journal-csv.s3.amazonaws.com/doaj_journalcsv.csv?X-Amz-Signature=x"}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "doaj.org":
            return httpx.Response(307, headers={"Location": target["location"]})
        return httpx.Response(200, content=csv.encode("utf-8"))

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    r = api.post("/api/venues/downloads/doaj", {}, params={"locale": "en"})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["results"][0]["count"] == 1 and "CC BY-SA 4.0" in data["attribution_text"]
    assert data["items"][0]["attributions"] == ["doaj"]
    assert "CC BY-SA 4.0" in data["items"][0]["attribution_texts"][0]
    assert [x.url.host for x in seen] == ["doaj.org", "doaj-live-journal-csv.s3.amazonaws.com"]
    # a redirect to a host the download does not name is refused before anything is sent there
    seen.clear()
    target["location"] = "https://doaj-live.example/x.csv"
    e = err(api.post("/api/venues/downloads/doaj", {}), 502, "venues.host_refused")
    assert e["details"]["host"] == "doaj-live.example"
    assert [x.url.host for x in seen] == ["doaj.org"]


SOURCE = {
    "id": "https://openalex.org/S123",
    "display_name": "Journal of Computational Physics",
    "issn_l": "0021-9991",
    "issn": ["0021-9991", "1090-2716"],
    "type": "journal",
    "host_organization_name": "Elsevier BV",
}


def test_venue_facts(api: Any, state: Any, ws_id: str, err: Any) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/sources/issn:0021-9991":
            return httpx.Response(200, json=SOURCE)
        return httpx.Response(404)

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    api.post("/api/venues/imports", {"content_base64": _b64(JCR_CSV), "system": "jcr", "edition": "JCR 2025"})
    data = api.get("/api/venues/facts", params={"q": "0021-9991", "workspace": ws_id}).json()
    assert data["facts"]["display_name"] == "Journal of Computational Physics"
    assert [(x["system"], x["tier"]) for x in data["imported_ranks"]] == [("jcr", "Q1")]
    assert any("OpenAlex" in a for a in data["attributions"])
    assert all("0021-9991" in u for u in seen)  # only the ISSN left the machine
    api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"external_search": "off"}})
    err(
        api.get("/api/venues/facts", params={"q": "Some Other Venue", "workspace": ws_id}),
        503,
        "literature.offline_miss",
    )
    json.dumps(data)
