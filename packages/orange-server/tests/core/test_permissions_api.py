"""``GET /api/permissions`` and the permission-rule validation of both config PATCH routes."""

from __future__ import annotations

from typing import Any


def test_permissions_default_and_effective(api: Any, ws_id: str) -> None:
    r = api.get("/api/permissions")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["app"] == {"mode": "default", "rules": [], "approvals_reviewer": "user"}
    assert body["project"] is None and body["problems"] == [] and body["reviewer_routed"] is False
    tools = {row["name"]: row for row in body["tools"]}
    assert tools["update_point"]["decision"] == "ask" and tools["add_point"]["decision"] == "allow"
    assert tools["start_exploration"]["action"] == "run"
    assert tools["list_points"]["decisions"]["read_only"] == "allow"

    r = api.patch(
        "/api/config",
        {"permissions": {"mode": "accept_edits", "rules": [{"tool": "group:jobs", "action": "deny"}]}},
    )
    assert r.status_code == 200, r.text
    r = api.patch(
        f"/api/workspaces/{ws_id}/config",
        {"permissions": {"approvals_reviewer": "auto_review", "rules": [{"tool": "add_point", "action": "ask"}]}},
    )
    assert r.status_code == 200, r.text
    body = api.get("/api/permissions", params={"workspace": ws_id}).json()
    assert body["effective"]["mode"] == "accept_edits"
    assert body["effective"]["approvals_reviewer"] == "auto_review"
    assert [(r["tool"], r["level"]) for r in body["effective"]["rules"]] == [
        ("group:jobs", "app"),
        ("add_point", "project"),
    ]
    tools = {row["name"]: row for row in body["tools"]}
    assert tools["start_exploration"]["decision"] == "deny"
    assert tools["update_point"]["decision"] == "allow" and tools["add_point"]["decision"] == "ask"


def test_patch_rejects_unknown_tools(api: Any, ws_id: str, err: Any) -> None:
    for path in ("/api/config", f"/api/workspaces/{ws_id}/config"):
        r = api.patch(path, {"permissions": {"rules": [{"tool": "rm_rf", "action": "allow"}]}})
        assert err(r, 422, "permissions.unknown_tool")["details"]["tools"] == ["rm_rf"]
        r = api.patch(path, {"permissions": {"rules": [{"tool": "group:shell", "action": "allow"}]}})
        assert err(r, 422, "permissions.unknown_tool")["details"]["tools"] == ["group:shell"]
        r = api.patch(path, {"permissions": {"rules": [{"tool": "Bad Tool!", "action": "allow"}]}})
        assert r.status_code == 422
    # nothing was saved
    body = api.get("/api/permissions", params={"workspace": ws_id}).json()
    assert body["effective"]["rules"] == []
