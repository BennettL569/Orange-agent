"""Privacy routes (plan §5.18): zero-data-retention attestation and ``zdr_only``, the data-flow report,
local crash reports (and the server 500 wiring)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from orange_core.config import load_app_config

DS = "deepseek:deepseek-v4-pro"


def _add_deepseek(api: Any) -> None:
    added = api.post("/api/providers", {"id": "deepseek", "preset": "deepseek", "api_key": "sk-test-123456"})
    assert added.status_code == 201, added.text
    assert added.json()["zero_data_retention"] is False and added.json()["zdr"] is False


def test_zero_data_retention_flag_and_zdr_only(api: Any, ws_id: str, err: Any) -> None:
    _add_deepseek(api)
    api.patch(f"/api/workspaces/{ws_id}/config", {"privacy": {"zdr_only": True}})
    refused = api.put(
        "/api/models/routing", {"scope": "project", "workspace": ws_id, "roles": {"explorer": DS}}
    ).json()
    explorer = next(r for r in refused["roles"] if r["role"] == "explorer")
    assert explorer["model"] is None
    assert [w["code"] for w in explorer["warnings"]] == ["errors.models.zdr_only"]
    assert explorer["warnings"][0]["details"]["hint"] == "zero_data_retention"

    marked = api.put("/api/providers/deepseek/zero_data_retention", {"zero_data_retention": True})
    assert marked.status_code == 200, marked.text
    assert marked.json()["zero_data_retention"] is True and marked.json()["zdr"] is True
    assert load_app_config().providers["deepseek"].zero_data_retention is True
    routing = api.get(f"/api/models/routing?workspace={ws_id}").json()
    explorer = next(r for r in routing["roles"] if r["role"] == "explorer")
    assert explorer["model"] == DS and explorer["warnings"] == []

    off = api.put("/api/providers/deepseek/zero_data_retention", {"zero_data_retention": False}).json()
    assert off["zero_data_retention"] is False
    err(
        api.put("/api/providers/nope/zero_data_retention", {"zero_data_retention": True}),
        404,
        "models.provider_not_found",
    )
    assert api.put("/api/providers/deepseek/zero_data_retention", {}).status_code == 422


def test_dataflow_route(api: Any, ws_id: str) -> None:
    _add_deepseek(api)
    api.put("/api/models/routing", {"scope": "project", "workspace": ws_id, "roles": {"explorer": DS}})
    app_scope = api.get("/api/privacy/dataflow").json()
    assert app_scope["scope"] == "app" and app_scope["workspace"] is None
    assert app_scope["telemetry"] == "none"
    report = api.get(f"/api/privacy/dataflow?workspace={ws_id}").json()
    assert report["scope"] == "project" and report["external_search"] == "keywords_only"
    entries = {e["feature"]: e for e in report["entries"]}
    explorer = entries["model.explorer"]
    assert explorer["status"] == "active" and explorer["endpoints"] == ["api.deepseek.com"]
    assert explorer["models"][0]["locality"] == "remote"
    assert entries["literature.search.openalex"]["sends"] == ["keywords"]
    assert "sk-test-123456" not in json.dumps(report)

    api.patch(f"/api/workspaces/{ws_id}/config", {"privacy": {"local_models_only": True}})
    report = api.get(f"/api/privacy/dataflow?workspace={ws_id}").json()
    entries = {e["feature"]: e for e in report["entries"]}
    assert report["local_models_only"] is True
    assert entries["model.explorer"]["status"] == "refused"
    assert entries["model.explorer"]["reason"] == "local_only"
    assert api.get("/api/privacy/dataflow?workspace=nope").status_code == 404


def test_dataflow_requires_auth(client: Any) -> None:
    assert client.get("/api/privacy/dataflow").status_code == 401
    assert client.get("/api/crash-reports").status_code == 401


def _boom_route(app: Any) -> None:
    def boom(ws: str) -> dict[str, Any]:
        raise RuntimeError(f"secret prompt text for {ws} at /Users/alice/paper.pdf")

    app.router.add_api_route("/api/test-boom/{ws}", boom, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())  # before the web app's catch-all route


def test_crash_reports_wiring_and_routes(api: Any, app: Any, err: Any, orange_home: Path) -> None:
    _boom_route(app)
    # off (the default): a 500, no report
    response = api.get("/api/test-boom/P0001?q=secret")
    assert response.status_code == 500 and response.json()["error"]["code"] == "internal"
    listed = api.get("/api/crash-reports").json()
    assert listed["items"] == [] and listed["enabled"] is False

    patched = api.patch("/api/config", {"telemetry": {"crash_reports": True}})
    assert patched.status_code == 200, patched.text
    response = api.get("/api/test-boom/P0001?q=secret")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal", "message": "Internal server error", "details": {}}
    }
    listed = api.get("/api/crash-reports").json()
    assert listed["enabled"] is True and len(listed["items"]) == 1
    report = listed["items"][0]
    assert report["where"] == {
        "kind": "server_request",
        "method": "GET",
        "route": "/api/test-boom/{ws}",
        "job_kind": None,
        "command": None,
    }
    assert report["exception_type"] == "builtins.RuntimeError"
    raw = next((orange_home / "crash-reports").glob("*.json")).read_text(encoding="utf-8")
    for sentinel in ("secret", "P0001", "alice", "paper.pdf", "q="):
        assert sentinel not in raw, sentinel

    one = api.get(f"/api/crash-reports/{report['id']}").json()
    assert one["id"] == report["id"]
    err(api.get("/api/crash-reports/0123456789ab"), 404, "privacy.crash_report_not_found")
    err(api.get("/api/crash-reports/ABC..def"), 404, "privacy.crash_report_not_found")
    assert api.get("/api/crash-reports/..%2Fconfig").status_code == 404
    assert api.delete("/api/crash-reports").json() == {"removed": 1}
    assert api.get("/api/crash-reports").json()["items"] == []
