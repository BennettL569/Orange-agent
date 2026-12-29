"""REST tests for reference import preview, import and batch verification."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from orange_core.literature import Work, WorkIds
from orange_core.literature.model import Author
from orange_core.literature.testing import FakeLiteratureService


def _b64(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return base64.b64encode(raw).decode("ascii")


def _base(ws_id: str) -> str:
    return f"/api/workspaces/{ws_id}/references"


SAMPLE_RIS = """TY  - JOUR
TI  - 构造样例：服务器导入测试
AU  - 张三
AU  - 李四
T2  - 构造样例学报
PY  - 2024
VL  - 8
IS  - 2
SP  - 1
EP  - 10
DO  - 10.5555/api-imp-01
N1  - secret note
L1  - file:///local.pdf
ER  -

TY  - THES
TI  - 构造样例：硕士论文
AU  - 张三
PB  - 样例大学
M3  - 硕士学位论文
PY  - 2023
ER  -
"""


def test_import_preview_import_and_errors(api: Any, ws_id: str, state: Any, err: Any) -> None:
    # Preview and import must never invoke the literature service factory
    def _boom(_st: Any, _ow: Any) -> Any:
        raise AssertionError("literature service must not be touched by import routes")

    state.extras["references.literature"] = _boom
    base = _base(ws_id)

    # Invalid base64 -> 422 references.import_unreadable (reason = invalid_base64)
    bad64 = err(api.post(f"{base}:import-preview", {"content_base64": "!!!not-base64!!!"}), 422, "references.import_unreadable")
    assert bad64["details"]["reason"] == "invalid_base64"

    # Empty, formatted list, DOCTYPE XML
    assert err(api.post(f"{base}:import-preview", {"content_base64": _b64("")}), 422, "references.import_unreadable")["details"]["reason"] == "empty"
    gbt = "[1] 张三. 构造样例[J]. 样例学报, 2024.\n"
    assert err(api.post(f"{base}:import-preview", {"content_base64": _b64(gbt)}), 422, "references.import_unreadable")["details"]["reason"] == "formatted_list"
    xxe = '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "1">]><xml><records><record><titles><title>&x;</title></titles></record></records></xml>'
    assert err(api.post(f"{base}:import-preview", {"content_base64": _b64(xxe)}), 422, "references.import_unreadable")["details"]["reason"] == "unsafe_xml"

    # Valid preview
    prev_resp = api.post(f"{base}:import-preview", {"content_base64": _b64(SAMPLE_RIS)})
    assert prev_resp.status_code == 200, prev_resp.text
    prev = prev_resp.json()
    assert prev["format"] == "ris"
    assert prev["encoding"] == "utf-8"
    assert prev["counts"] == {"total": 2, "new": 2, "duplicate": 0, "invalid": 0}
    assert prev["ignored"] == {"attachments": 1, "notes": 1}

    # Changed sha256 -> 409 references.import_changed
    err(
        api.post(f"{base}:import", {"content_base64": _b64(SAMPLE_RIS), "sha256": "0" * 64}),
        409,
        "references.import_changed",
    )

    # Unknown entry number -> 422 references.invalid_input
    err(
        api.post(f"{base}:import", {"content_base64": _b64(SAMPLE_RIS), "sha256": prev["sha256"], "entries": [9]}),
        422,
        "references.invalid_input",
    )

    # Import only entry 1
    imp_resp = api.post(
        f"{base}:import",
        {"content_base64": _b64(SAMPLE_RIS), "sha256": prev["sha256"], "entries": [1]},
    )
    assert imp_resp.status_code == 200, imp_resp.text
    imp = imp_resp.json()
    assert imp["added"] == 1
    assert len(imp["items"]) == 1 and imp["items"][0]["outcome"] == "added"
    ck1 = imp["items"][0]["citekey"]

    # Library entry has extended view fields and is unverified
    entry = api.get(f"{base}/{ck1}").json()
    assert entry["verified"] is False and entry["citable"] is False
    assert entry["authors"] == ["张三", "李四"]
    assert entry["volume"] == "8" and entry["issue"] == "2" and entry["pages"] == "1-10"
    assert entry["imported"] == {"format": "ris"}

    # Re-preview now marks #1 duplicate and #2 new
    prev2 = api.post(f"{base}:import-preview", {"content_base64": _b64(SAMPLE_RIS)}).json()
    assert prev2["counts"] == {"total": 2, "new": 1, "duplicate": 1, "invalid": 0}
    assert prev2["items"][0]["duplicate"]["citekey"] == ck1


def test_import_allowed_in_demo_mode_and_read_only_rules(
    api: Any, ws_id: str, ow: Any, state: Any, err: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_server.jobs import runtime_select

    base = _base(ws_id)
    # Allowed in demo mode
    monkeypatch.setattr(runtime_select, "is_demo", lambda _settings: True)
    prev = api.post(f"{base}:import-preview", {"content_base64": _b64(SAMPLE_RIS)})
    assert prev.status_code == 200
    imp = api.post(f"{base}:import", {"content_base64": _b64(SAMPLE_RIS), "sha256": prev.json()["sha256"]})
    assert imp.status_code == 200 and imp.json()["added"] == 2
    monkeypatch.setattr(runtime_select, "is_demo", lambda _settings: False)

    # Read-only workspace: preview works (200), import and verify refused (423)
    ow.workspace.read_only = True
    try:
        assert api.post(f"{base}:import-preview", {"content_base64": _b64(SAMPLE_RIS)}).status_code == 200
        err(
            api.post(f"{base}:import", {"content_base64": _b64(SAMPLE_RIS), "sha256": prev.json()["sha256"]}),
            423,
            "workspace.read_only",
        )
        ck = imp.json()["items"][0]["citekey"]
        err(api.post(f"{base}:verify", {"citekeys": [ck]}), 423, "workspace.read_only")
    finally:
        ow.workspace.read_only = False


def test_verify_route_and_client_header(api: Any, client: Any, ws_id: str, state: Any, err: Any) -> None:
    base = _base(ws_id)
    # Missing X-Orange-Client header refused
    err(
        client.post(f"{base}:import-preview", json={"content_base64": _b64(SAMPLE_RIS)}, headers=api.headers),
        403,
        "security.client_header_missing",
    )

    prev = api.post(f"{base}:import-preview", {"content_base64": _b64(SAMPLE_RIS)}).json()
    imp = api.post(f"{base}:import", {"content_base64": _b64(SAMPLE_RIS), "sha256": prev["sha256"]}).json()
    ck1, ck2 = imp["items"][0]["citekey"], imp["items"][1]["citekey"]

    found_work = Work(
        ids=WorkIds(doi="10.5555/api-imp-01"),
        title="构造样例：服务器导入测试",
        authors=[Author(family="张", given="三"), Author(family="李", given="四")],
        year=2024,
        venue="构造样例学报",
        sources_seen=["crossref"],
    )
    lit = FakeLiteratureService([found_work])
    state.extras["references.literature"] = lambda st, ow: lit

    resp = api.post(f"{base}:verify", {"citekeys": [ck1, ck2, "does_not_exist"]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["offline"] is False
    by_ck = {i["citekey"]: i for i in data["items"]}
    assert by_ck[ck1]["outcome"] == "verified"
    assert by_ck[ck2]["outcome"] == "not_verified"
    assert by_ck["does_not_exist"]["outcome"] == "missing"

    # Empty citekeys list refused (422)
    assert api.post(f"{base}:verify", {"citekeys": []}).status_code == 422
    # > 100 citekeys refused (422)
    assert api.post(f"{base}:verify", {"citekeys": [f"k{i}" for i in range(101)]}).status_code == 422


def test_non_ascii_bibtex_value_breaks_only_its_own_record(api: Any, ws_id: str) -> None:
    bib = "@article{bad, title=é}\n@article{good, title={Constructed good}}\n"
    resp = api.post(f"{_base(ws_id)}:import-preview", {"content_base64": _b64(bib)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["counts"] == {"total": 2, "new": 1, "duplicate": 0, "invalid": 1}


def test_a_very_long_title_word_does_not_block_verify_or_remove(api: Any, ws_id: str, state: Any) -> None:
    base = _base(ws_id)
    ris = (
        f"TY  - JOUR\nTI  - {'L' * 2000}\nAU  - {'B' * 150}, A\nPY  - 2024\nER  -\n"
        "TY  - JOUR\nTI  - Constructed normal record\nPY  - 2024\nER  -\n"
    )
    prev = api.post(f"{base}:import-preview", {"content_base64": _b64(ris)}).json()
    imp = api.post(f"{base}:import", {"content_base64": _b64(ris), "sha256": prev["sha256"]}).json()
    keys = [i["citekey"] for i in imp["items"]]
    assert len(keys) == 2 and all(len(k) <= 100 for k in keys)

    lit = FakeLiteratureService([])
    state.extras["references.literature"] = lambda st, ow: lit
    resp = api.post(f"{base}:verify", {"citekeys": keys})
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["items"]) == 2

    assert api.delete(f"{base}/{keys[0]}").status_code == 204
    assert api.get(f"{base}/{keys[0]}").status_code == 404


def test_offline_reason_matches_external_search_and_demo(
    api: Any, ws_id: str, state: Any, monkeypatch: Any
) -> None:
    base = _base(ws_id)
    ris = "TY  - JOUR\nTI  - Constructed offline check\nPY  - 2024\nER  -\n"
    prev = api.post(f"{base}:import-preview", {"content_base64": _b64(ris)}).json()
    assert api.get(base).json()["offline_reason"] is None

    assert api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"external_search": "off"}}).status_code == 200
    assert api.get(base).json()["offline_reason"] == "external_search_off"
    imp = api.post(f"{base}:import", {"content_base64": _b64(ris), "sha256": prev["sha256"]}).json()
    assert imp["offline_reason"] == "external_search_off"

    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    assert api.get(base).json()["offline_reason"] == "demo"
