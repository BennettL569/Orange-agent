"""Workspace maintenance through the server: moving the cache, version history and rollback, storage
warnings, an older workspace, an imported copy (plan §5.1, §5.19, §7, §8 Q17).

Maintenance closes the workspace in the server (``WorkspaceManager.maintenance``): refused while a job is
active, ``workspace.busy`` for requests meanwhile, SSE streams of the old object end, and the workspace is
reopened afterwards - also when the operation failed.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.archive import export_workspace, import_workspace
from orange_core.cache_location import MARKER_NAME, has_chats
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.jobs import JobState
from orange_core.paths import home_paths
from orange_core.snapshots import snapshot
from orange_core.workspace import WorkspaceClosed, init_workspace
from orange_server import sse

USER = Actor.user("web")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture(autouse=True)
def fast_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "PING_INTERVAL_S", 0.1)
    monkeypatch.setattr(sse, "POLL_INTERVAL_S", 0.05)


def _point(api: Any, ws_id: str, idea: str) -> str:
    response = api.post(f"/api/workspaces/{ws_id}/points", {"idea": idea})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


# --- the cache -------------------------------------------------------------------------------------


def test_workspace_ref_reports_cache_location_and_format(api: Any, tmp_path: Path) -> None:
    ref = api.post("/api/workspaces", {"path": str(tmp_path / "w"), "init": True}).json()
    assert ref["cache_location"] == "workspace"
    assert ref["schema_version"] == 1
    assert ref["storage_warnings"] == []


def test_move_the_cache_home_and_back(api: Any, state: Any, ws_id: str, ow: Any, err: Any) -> None:
    root = ow.root
    sessions = ow.workspace.paths.sessions
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "conversations.sqlite").write_bytes(b"chat history")
    info = api.get(f"/api/workspaces/{ws_id}/cache").json()
    assert info["location"] == "workspace"
    assert Path(info["path"]) == root / ".orange-cache"
    assert isinstance(info["size_bytes"], int) and info["size_bytes"] > 0
    assert info["storage_warnings"] == []

    err(  # a mutation without X-Orange-Client is refused like every other one
        api.client.post(f"/api/workspaces/{ws_id}/cache/move", json={"to": "home"}, headers=api.headers),
        403,
        "security.client_header_missing",
    )

    moved = api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"})
    assert moved.status_code == 200, moved.text
    body = moved.json()
    home_cache = home_paths().workspace_cache(ws_id)
    assert body["location"] == "home" and body["cache"]["location"] == "home"
    assert Path(body["cache"]["path"]) == home_cache
    assert (home_cache / "sessions" / "conversations.sqlite").read_bytes() == b"chat history"
    assert not (root / ".orange-cache").exists()

    # the old object is closed (no writes through a stale reference), a new one serves requests
    assert ow.workspace.closed
    with pytest.raises(WorkspaceClosed):
        ow.points.add_user_point("through a stale reference", actor=USER)
    reopened = state.workspaces.get(ws_id)
    assert reopened is not ow and reopened.workspace.paths.cache_dir == home_cache
    assert api.get(f"/api/workspaces/{ws_id}").json()["cache_location"] == "home"
    _point(api, ws_id, "Written after the move")
    assert (home_cache / "state.db").exists()
    assert not (root / ".orange-cache").exists()  # nothing recreated at the old place

    err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "cache.already_there")

    back = api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "workspace"})
    assert back.status_code == 200, back.text
    assert (root / ".orange-cache" / "sessions" / "conversations.sqlite").read_bytes() == b"chat history"
    assert api.get(f"/api/workspaces/{ws_id}").json()["cache_location"] == "workspace"
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert sum(summary["counts_by_status"].values()) == 1


def test_the_cache_says_where_other_chats_are(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    """A copy with the same ID moved its cache to this computer; its chats stay there and are named."""
    root, home_cache = ow.root, home_paths().workspace_cache(ws_id)
    assert api.get(f"/api/workspaces/{ws_id}/cache").json()["other_chats"] == []
    copy = shutil.copytree(root, root.with_name("copy"), ignore=shutil.ignore_patterns(".orange-cache"))
    (home_cache / "sessions").mkdir(parents=True)
    with closing(sqlite3.connect(home_cache / "sessions" / "conversations.sqlite")) as db, db:
        db.execute("CREATE TABLE entries (id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO entries VALUES ('a message')")
    marker = {"workspace_id": ws_id, "workspace_root": str(copy)}
    (home_cache / MARKER_NAME).write_text(json.dumps(marker), encoding="utf-8")
    others = api.get(f"/api/workspaces/{ws_id}/cache").json()["other_chats"]
    assert others == [{"path": str(home_cache), "used_by": str(copy), "opens": True}]
    err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "cache.in_use")
    assert has_chats(home_cache)


def test_maintenance_is_refused_while_a_job_is_active(
    api: Any, state: Any, ws_id: str, ow: Any, err: Any
) -> None:
    ow.jobs.add(JobState.RUNNING)
    error = err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "workspace.jobs_active")
    assert error["details"]["jobs"] == ["J0001"]
    assert "J0001" in error["message"]
    assert state.workspaces.get(ws_id) is ow and not ow.workspace.closed  # untouched, still open
    ow.jobs.jobs.clear()

    # a job the job host is starting right now (not in the ledger yet) blocks it too
    state.workspaces.host_active_jobs = lambda ws: ["J0007"] if ws == ws_id else []
    error = err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "workspace.jobs_active")
    assert error["details"]["jobs"] == ["J0007"]
    state.workspaces.host_active_jobs = lambda ws: []
    assert api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}).status_code == 200


def test_maintenance_is_refused_while_a_chat_answer_is_written(
    api: Any, state: Any, ws_id: str, ow: Any, err: Any
) -> None:
    """A chat run writes its conversation into the cache folder it found when it started."""
    from orange_server.workspaces import WorkspaceBusy

    end = state.workspaces.begin_chat(ow)
    error = err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "workspace.chat_active")
    assert error["details"]["chats"] == 1
    err(
        api.post(f"/api/workspaces/{ws_id}/history/abcdef1/rollback", {"confirm": True}),
        409,
        "workspace.chat_active",
    )
    assert state.workspaces.get(ws_id) is ow and not ow.workspace.closed  # untouched, still open
    assert (ow.root / ".orange-cache").is_dir()
    end()
    end()  # ending twice changes nothing
    assert ow.active_chats == 0
    assert api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}).status_code == 200

    # a chat cannot start on a reference to the object that maintenance closed
    with pytest.raises(WorkspaceBusy):
        state.workspaces.begin_chat(ow)


def test_moving_the_cache_stops_the_knowledge_base_indexing(
    api: Any, state: Any, ws_id: str, ow: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A knowledge-base refresh running in the background (files just added) is stopped before the cache
    is moved: it must not write a stray index into the old folder (an iCloud / external drive)."""
    from orange_core.kb import retriever as kb_retriever

    real_ingest = kb_retriever.ingest_file
    reading = threading.Event()

    def slow_ingest(*args: Any, **kwargs: Any) -> Any:  # a tier-1 parser reading a long PDF
        reading.set()
        time.sleep(0.3)
        return real_ingest(*args, **kwargs)

    monkeypatch.setattr(kb_retriever, "ingest_file", slow_ingest)
    for i in range(20):
        (ow.workspace.paths.knowledge / f"n{i}.md").write_text(f"# Note {i}\n\nKirchhoff plates {i}.\n", encoding="utf-8")
    assert api.post("/api/kb/refresh", {"workspace": ws_id}).status_code == 202
    assert reading.wait(10)
    kb = ow.kb.current()
    assert kb.refreshing

    moved = api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"})
    assert moved.status_code == 200, moved.text
    assert not kb.refreshing
    time.sleep(0.5)  # the abandoned read ends meanwhile: nothing is written after it
    assert not (ow.root / ".orange-cache").exists()
    home_cache = home_paths().workspace_cache(ws_id)
    assert not (home_cache / "index" / "kb" / "chunks_project.meta.json").exists()

    # the reopened workspace indexes into the new place
    monkeypatch.setattr(kb_retriever, "ingest_file", real_ingest)
    refreshed = api.post("/api/kb/refresh", {"workspace": ws_id, "wait": True})
    assert refreshed.status_code == 200, refreshed.text
    assert (home_cache / "index" / "kb" / "chunks_project.meta.json").is_file()
    assert not (ow.root / ".orange-cache").exists()


def test_maintenance_is_given_up_when_the_indexing_does_not_stop(
    api: Any, state: Any, ws_id: str, ow: Any, err: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_server import knowledge

    ow.kb.current()  # a knowledge base was built for the workspace
    monkeypatch.setattr(knowledge, "stop_indexing", lambda ow, timeout: False)
    err(api.post(f"/api/workspaces/{ws_id}/cache/move", {"to": "home"}), 409, "workspace.kb_busy")
    reopened = state.workspaces.get(ws_id)
    assert reopened is not ow and reopened.workspace.paths.cache_dir == ow.root / ".orange-cache"
    assert api.get(f"/api/workspaces/{ws_id}/cache").json()["location"] == "workspace"


def test_requests_during_maintenance_get_busy_and_the_workspace_reopens(
    api: Any, state: Any, ws_id: str, ow: Any, err: Any
) -> None:
    opened: list[Any] = []
    state.workspaces.on_open.append(opened.append)
    seen: list[Any] = []

    def operation(root: Path) -> str:
        seen.append(api.get(f"/api/workspaces/{ws_id}"))
        seen.append(api.post("/api/workspaces", {"path": str(root), "init": False}))
        return "done"

    assert state.workspaces.maintenance(ws_id, operation) == "done"
    err(seen[0], 503, "workspace.busy")
    err(seen[1], 503, "workspace.busy")
    assert len(opened) == 1 and opened[0] is state.workspaces.get(ws_id)  # on_open callbacks ran again
    assert api.get(f"/api/workspaces/{ws_id}").status_code == 200

    def failing(_root: Path) -> None:
        raise RuntimeError("the operation broke")

    before = state.workspaces.get(ws_id)
    with pytest.raises(RuntimeError):
        state.workspaces.maintenance(ws_id, failing)
    after = state.workspaces.get(ws_id)  # reopened anyway
    assert after is not before and before.workspace.closed and not after.workspace.closed
    assert api.get(f"/api/workspaces/{ws_id}").status_code == 200


def test_an_event_stream_ends_when_the_workspace_is_closed(
    api: Any, client: TestClient, state: Any, ws_id: str
) -> None:
    ended = threading.Event()
    with client.stream("GET", f"/api/workspaces/{ws_id}/events", headers=api.headers) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        assert any(line.startswith(":") for line in lines)  # a ping: the stream is live
        state.workspaces.maintenance(ws_id, lambda _root: None)
        deadline = time.monotonic() + 10
        for _line in lines:
            assert time.monotonic() < deadline, "the stream did not end"
        ended.set()
    assert ended.is_set()


# --- version history and rollback -------------------------------------------------------------------


@needs_git
def test_history_preview_rollback_and_undo(api: Any, state: Any, ws_id: str, err: Any) -> None:
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"git": {"auto_commit": False}}).status_code == 200
    ow = state.workspaces.get(ws_id)
    root = ow.root
    jobs = JobService(ow.workspace)
    job = jobs.create("verify", {}, actor=USER)
    jobs.set_state(job.id, "running", actor=Actor.system("test"))
    _point(api, ws_id, "First idea")
    assert snapshot(root, "Orange snapshot: P0001 changed") == "committed"
    jobs.set_state(job.id, "completed", actor=Actor.system("test"))
    _point(api, ws_id, "Second idea")
    assert snapshot(root, "Orange snapshot: job J0001 completed, P0002 changed") == "committed"
    _point(api, ws_id, "Unsaved idea")  # not in a version yet: saved before rolling back

    history = api.get(f"/api/workspaces/{ws_id}/history").json()
    assert history["status"] == "ok" and history["hide_git"] is True and history["auto_commit"] is False
    newest, older = history["items"][0], history["items"][1]
    assert newest["reasons"] == [
        {"kind": "job", "subject": "J0001", "value": "completed"},
        {"kind": "point", "subject": "P0002"},
    ]
    assert older["reasons"] == [{"kind": "point", "subject": "P0001"}]
    assert api.get(f"/api/workspaces/{ws_id}/history", params={"limit": 1}).json()["has_more"] is True

    preview = api.get(f"/api/workspaces/{ws_id}/history/{older['commit']}").json()
    assert preview["can_rollback"] is True and preview["blockers"] == [] and preview["current"] is False
    assert any(
        f["status"] == "remove" and f["path"].startswith("points/P0002") for f in preview["changed_files"]
    )
    err(api.get(f"/api/workspaces/{ws_id}/history/deadbeef"), 404, "snapshots.not_found")

    url = f"/api/workspaces/{ws_id}/history/{older['commit']}/rollback"
    assert api.post(url, {"confirm": False}).status_code == 422
    assert api.post(url, {}).status_code == 422
    ow.jobs.add(JobState.RUNNING)
    err(api.post(url, {"confirm": True}), 409, "workspace.jobs_active")
    state.workspaces.get(ws_id).jobs.jobs.clear()

    done = api.post(url, {"confirm": True})
    assert done.status_code == 200, done.text
    result = done.json()
    assert result["to_commit"] == older["commit"] and result["jobs_marked"] == [job.id]
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert sum(summary["counts_by_status"].values()) == 1  # the second point is no longer in effect
    assert not any(p.name.startswith("P0002") for p in (root / "points").iterdir())
    restarted = JobService(state.workspaces.get(ws_id).workspace).get(job.id)
    assert restarted.state == "failed" and restarted.reason == "jobs.needs_restart"
    subjects = [
        i["reasons"][0]["kind"] for i in api.get(f"/api/workspaces/{ws_id}/history").json()["items"][:2]
    ]
    assert subjects == ["rolled_back", "before_rollback"]

    # a new point gets a fresh id: display ids are never handed out twice
    assert _point(api, ws_id, "Third idea") == "P0004"

    undo = api.post(f"/api/workspaces/{ws_id}/history/{result['before_commit']}/rollback", {"confirm": True})
    assert undo.status_code == 200, undo.text
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert sum(summary["counts_by_status"].values()) == 3  # the three ideas from before the rollback
    assert (root / "points").exists() and any(p.name.startswith("P0003") for p in (root / "points").iterdir())


def test_history_without_a_repository(api: Any, tmp_path: Path, err: Any) -> None:
    ws = init_workspace(tmp_path / "plain", name="No git", git=False)
    ws.close()
    ws_id = api.post("/api/workspaces", {"path": str(ws.root), "init": False}).json()["id"]
    history = api.get(f"/api/workspaces/{ws_id}/history").json()
    assert history == {**history, "status": "no_repo", "items": [], "has_more": False}
    err(api.get(f"/api/workspaces/{ws_id}/history/abcdef12"), 409, "snapshots.no_repo")


# --- storage warnings, doctor, older format, imported copy ------------------------------------------


def test_storage_warnings_and_the_doctor_cache_check(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.workspace as workspace_mod

    monkeypatch.setattr(workspace_mod, "detect_storage_warnings", lambda _path: ["storage.external_drive"])
    ref = api.post("/api/workspaces", {"path": str(tmp_path / "ext"), "init": True}).json()
    assert ref["storage_warnings"] == ["storage.external_drive"]
    checks = {c["id"]: c for c in api.get("/api/doctor", params={"workspace": ref["id"]}).json()["checks"]}
    assert checks["storage"]["status"] == "warn"
    assert checks["cache"]["status"] == "warn" and "orange cache move" in checks["cache"]["message"]
    assert api.post(f"/api/workspaces/{ref['id']}/cache/move", {"to": "home"}).status_code == 200
    checks = {c["id"]: c for c in api.get("/api/doctor", params={"workspace": ref["id"]}).json()["checks"]}
    assert checks["cache"]["status"] == "ok"


def test_an_older_workspace_is_not_opened(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, err: Any
) -> None:
    import orange_core.workspace as workspace_mod

    ws = init_workspace(tmp_path / "old", name="Old", git=False)
    ws.close()
    monkeypatch.setattr(workspace_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    error = err(
        api.post("/api/workspaces", {"path": str(ws.root), "init": False}), 409, "workspace.needs_migration"
    )
    assert error["details"]["schema_version"] == 1 and error["details"]["supported"] == 2
    assert "orange migrate" in error["message"]


def test_an_imported_copy_opens_next_to_the_original(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    _point(api, ws_id, "Carried over")
    archive = tmp_path / "copy.orange.zip"
    export_workspace(ow.root, archive, manifest={"workspace_id": ws_id})
    result = import_workspace(archive, tmp_path / "copy", git=False)
    assert result.workspace_id != ws_id and result.id_reason == "registered"
    opened = api.post("/api/workspaces", {"path": str(result.path), "init": False})
    assert opened.status_code == 200, opened.text
    assert opened.json()["id"] == result.workspace_id
    summary = api.get(f"/api/workspaces/{result.workspace_id}").json()
    assert sum(summary["counts_by_status"].values()) == 1
    assert api.get(f"/api/workspaces/{ws_id}").status_code == 200  # the original stays open
