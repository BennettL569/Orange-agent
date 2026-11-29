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
    refused = err(api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections/introduction"), 422, "papers.file_link")
    assert refused["details"] == {"file": "sections/introduction.tex", "reason": "link", "paper": "W0001"}
    listed = api.get(f"/api/workspaces/{ws_id}/papers/W0001/sections").json()["items"]
    intro = next(s for s in listed if s["name"] == "introduction")
    assert intro["link"] is True and intro["exists"] is False and intro["sha256"] is None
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


def test_a_linked_outline_is_refused_by_every_route(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    """``outline.md`` linked outside the workspace: GET shows nothing of it, PUT and confirm refuse it,
    and a writing job is refused before it exists (422 ``papers.file_link``)."""
    paper = _create(api, ws_id)
    folder = Path(ow.workspace.root) / paper["dir"]
    secret = Path(ow.workspace.root).parent / "id_ed25519"
    secret.write_text("SECRET-KEY-MATERIAL\n", encoding="utf-8")
    (folder / "outline.md").unlink()
    os.symlink(os.path.relpath(secret, folder), folder / "outline.md")
    base = f"/api/workspaces/{ws_id}/papers/W0001"
    got = api.get(f"{base}/outline")
    assert "SECRET" not in got.text
    assert err(got, 422, "papers.file_link")["details"]["file"] == "outline.md"
    web = {**api.headers, "X-Orange-Client": "web"}
    err(api.client.put(f"{base}/outline", json={"markdown": "# Mine\n", "sha256": "0" * 64}, headers=web), 422,
        "papers.file_link")  # fmt: skip
    err(api.post(f"{base}/mark", {"action": "confirm_outline"}), 422, "papers.file_link")
    err(api.post(f"{base}/outline", {"action": "confirm"}), 422, "papers.file_link")
    assert secret.read_text(encoding="utf-8") == "SECRET-KEY-MATERIAL\n" and (folder / "outline.md").is_symlink()


def test_writes_never_follow_a_planted_temporary_file_link(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    """``.<name>.tmp`` links next to generated files (e.g. from a co-author's commit): PUT outline and
    cite-check write the paper's own files and leave the files outside untouched."""
    paper = _create(api, ws_id)
    folder = Path(ow.workspace.root) / paper["dir"]
    victim, victim2 = tmp_path / "victim.txt", tmp_path / "victim2.txt"
    victim.write_text("precious user data\n", encoding="utf-8")
    victim2.write_text("precious 2\n", encoding="utf-8")
    os.symlink(victim, folder / ".outline.md.tmp")
    os.symlink(victim2, folder / ".library.bib.tmp")
    base = f"/api/workspaces/{ws_id}/papers/W0001"
    view = api.get(f"{base}/outline").json()
    r = api.client.put(f"{base}/outline", json={"markdown": "# My outline\n", "sha256": view["sha256"]},
                       headers={**api.headers, "X-Orange-Client": "web"})  # fmt: skip
    assert r.status_code == 200, r.text
    (folder / "library.bib").unlink(missing_ok=True)
    assert api.post(f"{base}/cite-check", {}).status_code == 200
    assert victim.read_text(encoding="utf-8") == "precious user data\n"
    assert victim2.read_text(encoding="utf-8") == "precious 2\n"
    for name in ("outline.md", "library.bib"):
        assert (folder / name).is_file() and not (folder / name).is_symlink()
    assert (folder / "outline.md").read_text(encoding="utf-8") == "# My outline\n"


def test_a_review_round_is_ascii_digits(api: Any, err: Any, ws_id: str) -> None:
    """``str.isdigit()`` accepts "²" (int() then raised: a 500) and "١" (read as round 1): only ASCII
    digits name a round."""
    _create(api, ws_id)
    base = f"/api/workspaces/{ws_id}/papers/W0001/reviews"
    for raw in ("²", "١", "1²", "１", "9" * 5000, "-1", "1e3"):
        refused = err(api.get(f"{base}/{raw}"), 404, "papers.review_not_found")
        assert refused["details"]["round"] == raw[:20]
    err(api.get(f"{base}/1"), 404, "papers.review_not_found")  # a well-formed round that does not exist
