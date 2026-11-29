"""Read-only paper views over the REST API (the web paper page): timeline and build issues in the
detail, section sources, the AI-use ledger with the statement, the TeX log of the last build."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from orange_core.events import Actor, NewEvent


def _create(api: Any, ws_id: str, **fields: Any) -> dict[str, Any]:
    res = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "Graph transfer", **fields})
    assert res.status_code == 201, res.text
    return res.json()


def test_detail_carries_history_and_build_issues(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id, authors=[{"name": "Ada Lovelace"}])
    assert [h["type"] for h in paper["history"]] == ["created"]
    assert paper["history"][0]["actor"] == {"kind": "user", "id": "cli"}
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "sections" / "method.tex").write_text("\\section{Method}\n\\input{/etc/passwd}\n", encoding="utf-8")
    result = api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {"timeout_s": 60}).json()
    assert not result["ok"] and result["stage"] == "sanitize"
    detail = api.get(f"/api/workspaces/{ws_id}/papers/W0001").json()
    issue = detail["last_build"]["issues"][0]
    assert issue["severity"] == "error" and issue["code"] == "unsafe_path"
    assert issue["file"] == f"{paper['dir']}/sections/method.tex" and issue["line"] == 2
    built = detail["history"][-1]
    assert built["type"] == "built" and built["data"]["stage"] == "sanitize" and built["data"]["ok"] is False


def test_sections_and_source(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id)
    items = api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections").json()["items"]
    names = [s["name"] for s in items]
    assert "introduction" in names and all(s["exists"] for s in items)
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "sections" / "introduction.tex").write_text("\\section{Introduction}\nHello.\n", encoding="utf-8")
    source = api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections/introduction").json()
    assert source["text"] == "\\section{Introduction}\nHello.\n" and source["kind"] == "section"
    err(api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections/nope"), 422, "papers.section_invalid")
    escaped = api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections/..%2Fpaper")
    assert escaped.status_code in (404, 422) and "text" not in escaped.json()
    outside = Path(ow.workspace.root).parent / "outside.tex"
    outside.write_text("secret", encoding="utf-8")
    (folder / "sections" / "introduction.tex").unlink()
    os.symlink(outside, folder / "sections" / "introduction.tex")
    refused = err(api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections/introduction"), 422, "papers.section_invalid")
    assert refused["details"]["reason"] == "link"
    err(api.get(f"/api/workspaces/{ws_id}/papers/W0042/sections"), 404, "papers.not_found")


def test_ai_use_and_disclosure(api: Any, ws_id: str, ow: Any) -> None:
    _create(api, ws_id, venue="venue/iclr")
    ow.papers.record_ai_use(
        "W0001", target="outline", ref="outline.md", model="deepseek:deepseek-chat", actor=Actor.agent("outliner")
    )
    view = api.get(f"/api/workspaces/{ws_id}/papers/W0001/ai-use").json()
    assert [(e["target"], e["model"]) for e in view["items"]] == [("outline", "deepseek:deepseek-chat")]
    assert view["disclosure"]["include"] and "deepseek:deepseek-chat" in view["disclosure"]["text"]
    assert view["submission_file"].endswith("/submission/ai-disclosure.txt")


def test_build_log(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id)
    empty = api.get(f"/api/workspaces/{ws_id}/papers/W0001/build/log").json()
    assert empty["log"] is None and empty["stage"] is None
    build = Path(ow.workspace.root) / paper["dir"] / "build"
    build.mkdir(exist_ok=True)
    (build / "main.log").write_text("! Undefined control sequence.\n", encoding="utf-8")
    ow.workspace.commit(
        NewEvent(type="paper.built", actor=Actor.user(), subject="W0001", data={"ok": False, "stage": "compile"})
    )
    log = api.get(f"/api/workspaces/{ws_id}/papers/W0001/build/log").json()
    assert log["log"] == "! Undefined control sequence.\n" and log["file"] == f"{paper['dir']}/build/main.log"
    assert log["running"] is False
    held = ow.papers._lock("W0001", timeout=0)  # a build of the paper is running
    held.acquire()
    try:
        running = api.get(f"/api/workspaces/{ws_id}/papers/W0001/build/log").json()
    finally:
        held.release()
    assert running["running"] is True and running["log"] is None


def test_outline_edit(api: Any, err: Any, ws_id: str) -> None:
    _create(api, ws_id)
    view = api.get(f"/api/workspaces/{ws_id}/papers/W0001/outline").json()
    assert view["scaffold"] is True and view["confirmed"] is False  # nothing to confirm yet
    saved = api.client.put(
        f"/api/workspaces/{ws_id}/papers/W0001/outline",
        json={"markdown": "# My outline\n", "sha256": view["sha256"]},
        headers={**api.headers, "X-Orange-Client": "web"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["markdown"] == "# My outline\n" and saved.json()["scaffold"] is False
    stale = api.client.put(
        f"/api/workspaces/{ws_id}/papers/W0001/outline",
        json={"markdown": "# Other\n", "sha256": view["sha256"]},
        headers={**api.headers, "X-Orange-Client": "web"},
    )
    err(stale, 409, "conflict")
    plain = api.client.put(
        f"/api/workspaces/{ws_id}/papers/W0001/outline",
        json={"markdown": "# Other\n", "sha256": saved.json()["sha256"]},
        headers=api.headers,
    )
    assert plain.status_code == 403  # mutations need the client header
