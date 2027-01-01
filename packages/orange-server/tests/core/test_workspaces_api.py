"""Version, workspaces (list / open / init / summary) and the error envelope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from orange_core.jobs import JobState
from orange_core.questions import QuestionService
from orange_server import API_VERSION


def test_version(client: TestClient) -> None:
    body = client.get("/api/version").json()
    assert body["name"] == "orange"
    assert body["api_version"] == API_VERSION
    assert body["version"] and body["min_client_version"]


def test_init_list_open_and_summary(api: Any, tmp_path: Path, err: Any) -> None:
    assert api.get("/api/workspaces").json() == {"items": []}
    created = api.post(
        "/api/workspaces", {"path": str(tmp_path / "a"), "init": True, "name": "Alpha", "locale": "zh-CN"}
    )
    assert created.status_code == 201, created.text
    ref = created.json()
    assert ref["name"] == "Alpha"
    assert ref["ui_locale"] == "zh-CN"
    assert ref["read_only"] is False
    assert ref["read_only_reason"] is None
    assert ref["storage_warnings"] == []
    assert Path(ref["path"]) == (tmp_path / "a").resolve()

    listed = api.get("/api/workspaces").json()["items"]
    assert [w["id"] for w in listed] == [ref["id"]]
    assert listed[0]["open"] is True and listed[0]["missing"] is False

    # open again (no init) returns the same workspace
    reopened = api.post("/api/workspaces", {"path": str(tmp_path / "a"), "init": False})
    assert reopened.status_code == 200
    assert reopened.json()["id"] == ref["id"]

    # init twice → 409; opening a plain folder → 404
    err(
        api.post("/api/workspaces", {"path": str(tmp_path / "a"), "init": True}),
        409,
        "workspace.already_exists",
    )
    (tmp_path / "plain").mkdir()
    err(
        api.post("/api/workspaces", {"path": str(tmp_path / "plain"), "init": False}),
        404,
        "workspace.not_found",
    )

    summary = api.get(f"/api/workspaces/{ref['id']}").json()
    assert summary["id"] == ref["id"]
    assert summary["read_only_reason"] is None
    assert summary["last_seq"] >= 1
    assert summary["counts_by_status"] == {}
    assert summary["open_questions"] == 0 and summary["blocking_questions"] == 0
    assert summary["running_jobs"] == []
    assert summary["budget"]["currency"] == "CNY"
    assert summary["budget"]["limit"] is None


def test_summary_counts_questions_jobs(api: Any, ws_id: str, ow: Any) -> None:
    api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Use graph networks for crack paths"})
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Second idea"})
    QuestionService(ow.workspace).ask(
        "Which dataset?", "It decides the test.", category="dataset", asked_by="verifier"
    )
    QuestionService(ow.workspace).ask("Wording?", "Style.", category="wording", asked_by="writer")
    ow.jobs.add(JobState.RUNNING)
    ow.jobs.add(JobState.COMPLETED)
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert summary["counts_by_status"] == {"unverified": 2}
    assert summary["open_questions"] == 2
    assert summary["blocking_questions"] == 1
    assert [j["id"] for j in summary["running_jobs"]] == ["J0001"]
    assert summary["running_jobs"][0]["progress"] is None
    assert summary["last_seq"] == ow.workspace.state.last_seq


def test_registered_workspace_is_opened_lazily(api: Any, tmp_path: Path, state: Any) -> None:
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "lazy", name="Lazy", git=False)
    ws.close()
    assert ws.id not in {w.id for w in state.workspaces.opened()}
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws.id]["open"] is False
    summary = api.get(f"/api/workspaces/{ws.id}")
    assert summary.status_code == 200
    assert summary.json()["name"] == "Lazy"


def test_missing_workspace_folder(api: Any, tmp_path: Path, err: Any) -> None:
    import shutil

    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "gone", name="Gone", git=False)
    ws.close()
    shutil.rmtree(tmp_path / "gone")
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws.id]["missing"] is True
    e = err(api.get(f"/api/workspaces/{ws.id}"), 404, "workspace.not_found")
    assert e["details"]["missing"] is True


def test_unknown_workspace_is_404(api: Any, err: Any) -> None:
    err(api.get("/api/workspaces/00000000-0000-4000-8000-000000000000"), 404, "workspace.not_found")
    err(api.get("/api/workspaces/nope/points"), 404, "workspace.not_found")


def test_validation_error_envelope_does_not_echo_input(api: Any, err: Any) -> None:
    e = err(
        api.post("/api/workspaces", {"init": True, "name": "sk-secret-value-123456"}),
        422,
        "validation_failed",
    )
    assert any(item["loc"][-1] == "path" for item in e["details"]["errors"])
    assert "sk-secret-value-123456" not in str(e)
    e = err(api.post("/api/workspaces", {"path": "/x", "locale": "fr"}), 422, "validation_failed")


def test_unknown_routes_use_the_envelope(api: Any, err: Any) -> None:
    err(api.get("/api/does-not-exist"), 404, "not_found")
    err(api.post("/api/does-not-exist", {}), 404, "not_found")


def test_unexpected_exceptions_become_generic_500(api: Any, state: Any, err: Any, monkeypatch: Any) -> None:
    def boom() -> Any:
        raise RuntimeError(f"database password=hunter2 token {state.auth.token}")

    monkeypatch.setattr(state.workspaces, "list", boom)
    e = err(api.get("/api/workspaces"), 500, "internal")
    assert "hunter2" not in str(e) and state.auth.token not in str(e)
    assert e["message"] == "Internal server error"


def test_read_only_workspace_refuses_writes(api: Any, tmp_path: Path, err: Any) -> None:
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "newer", name="Newer", git=False)
    ws.close()
    toml = tmp_path / "newer" / "orange.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 99"),
        encoding="utf-8",
    )
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "newer"), "init": False})
    assert opened.status_code == 200
    assert opened.json()["read_only"] is True
    assert opened.json()["read_only_reason"] == "schema"
    wid = opened.json()["id"]
    summary = api.get(f"/api/workspaces/{wid}")
    assert summary.status_code == 200 and summary.json()["read_only"] is True
    assert summary.json()["read_only_reason"] == "schema"
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[wid]["read_only_reason"] == "schema"
    err(api.post(f"/api/workspaces/{wid}/points", {"idea": "x"}), 423, "workspace.read_only")
    doctor = api.get("/api/doctor", params={"workspace": wid}).json()
    schema = next(c for c in doctor["checks"] if c["id"] == "schema")
    assert schema["status"] == "error"


def test_read_only_reason_events(api: Any, ws_id: str, ow: Any) -> None:
    """A newer event log (not orange.toml) makes the workspace read-only with reason ``events``."""
    import json

    from orange_core.clock import utcnow
    from orange_core.events.envelope import ENVELOPE_VERSION

    ws = ow.workspace
    assert api.get(f"/api/workspaces/{ws_id}").json()["read_only_reason"] is None
    path = sorted((ws.root / ".orange" / "events").glob("*.jsonl"))[-1]
    seq = ws.events.last_seq + 1
    line = json.dumps(
        {
            "v": ENVELOPE_VERSION + 1,
            "seq": seq,
            "id": f"evt_newer_{seq}",
            "ts": utcnow().isoformat(),
            "type": "point.pinned",
            "actor": {"kind": "system", "id": "test"},
            "data": {},
        }
    )
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    ws.refresh()
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert summary["read_only"] is True
    assert summary["read_only_reason"] == "events"
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws_id]["read_only_reason"] == "events"


def test_delete_workspace_removes_open_missing_readonly_and_keeps_files(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    import shutil

    from orange_core.paths import home_paths
    from orange_core.workspace import init_workspace

    # unknown id -> 404
    err(api.delete("/api/workspaces/00000000-0000-4000-8000-000000000000"), 404, "workspace.not_found")

    # missing folder (never opened in server)
    ws_gone = init_workspace(tmp_path / "gone-unopened", name="Gone", git=False)
    gone_root = ws_gone.root
    ws_gone.close()
    shutil.rmtree(gone_root)
    resp = api.delete(f"/api/workspaces/{ws_gone.id}")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "id": ws_gone.id,
        "name": "Gone",
        "path": str(gone_root),
        "missing": True,
        "home_cache": None,
        "cancelled_jobs": [],
    }
    assert not gone_root.exists()
    assert ws_gone.id not in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # open workspace -> closed, later GET is 404, files unchanged, home_cache kept & reported, reopening lists it
    created = api.post("/api/workspaces", {"path": str(tmp_path / "open-proj"), "init": True, "name": "OpenProj"})
    assert created.status_code == 201
    wid = created.json()["id"]
    ow = state.workspaces.get(wid)
    note = ow.root / "notes.txt"
    note.write_text("keep my research", encoding="utf-8")
    before_files = sorted(
        str(p.relative_to(ow.root))
        for p in ow.root.rglob("*")
        if p.name not in ("state.db-shm", "state.db-wal")
    )
    cache_dir = home_paths().workspace_cache(wid)
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "marker.txt").write_text("cache", encoding="utf-8")

    removed = api.delete(f"/api/workspaces/{wid}")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {
        "id": wid,
        "name": "OpenProj",
        "path": str(ow.root),
        "missing": False,
        "home_cache": str(cache_dir),
        "cancelled_jobs": [],
    }
    assert ow.workspace.closed
    assert wid not in {w.id for w in state.workspaces.opened()}
    err(api.get(f"/api/workspaces/{wid}"), 404, "workspace.not_found")
    assert note.read_text(encoding="utf-8") == "keep my research"
    after_files = sorted(
        str(p.relative_to(ow.root))
        for p in ow.root.rglob("*")
        if p.name not in ("state.db-shm", "state.db-wal")
    )
    assert after_files == before_files
    assert (cache_dir / "marker.txt").read_text(encoding="utf-8") == "cache"

    # opening the folder again puts it back on the list
    reopened = api.post("/api/workspaces", {"path": str(ow.root), "init": False})
    assert reopened.status_code == 200 and reopened.json()["id"] == wid
    assert wid in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # open workspace whose folder was deleted on disk -> removed cleanly and deleted folder NOT re-created
    created2 = api.post("/api/workspaces", {"path": str(tmp_path / "open-deleted"), "init": True, "name": "DelOpen"})
    wid2 = created2.json()["id"]
    ow2 = state.workspaces.get(wid2)
    deleted_root = ow2.root
    shutil.rmtree(deleted_root)
    assert not deleted_root.exists()
    rem2 = api.delete(f"/api/workspaces/{wid2}")
    assert rem2.status_code == 200, rem2.text
    assert rem2.json()["missing"] is True
    assert ow2.workspace.closed
    assert not deleted_root.exists(), "removing a deleted open workspace must not re-create its folder"
    err(api.get(f"/api/workspaces/{wid2}"), 404, "workspace.not_found")

    # read-only open workspace -> removed cleanly (no write transaction error)
    ws_ro = init_workspace(tmp_path / "ro-proj", name="ReadOnlyProj", git=False)
    ws_ro.close()
    toml = ws_ro.root / "orange.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 99"), encoding="utf-8")
    ro_open = api.post("/api/workspaces", {"path": str(ws_ro.root), "init": False})
    assert ro_open.status_code == 200 and ro_open.json()["read_only"] is True
    rem_ro = api.delete(f"/api/workspaces/{ws_ro.id}")
    assert rem_ro.status_code == 200, rem_ro.text
    err(api.get(f"/api/workspaces/{ws_ro.id}"), 404, "workspace.not_found")


def test_delete_workspace_refuses_active_chat_jobs_and_kb_busy(
    api: Any, state: Any, ws_id: str, ow: Any, err: Any, monkeypatch: Any
) -> None:
    from orange_core.workspace import init_workspace
    from orange_server import knowledge

    # active chat -> 409 workspace.chat_active
    end_chat = state.workspaces.begin_chat(ow)
    err(api.delete(f"/api/workspaces/{ws_id}"), 409, "workspace.chat_active")
    assert state.workspaces.get(ws_id) is ow and not ow.workspace.closed
    end_chat()

    # running / pending / waiting_input jobs -> 409 workspace.remove_jobs_active
    for blocking_state in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
        ow.jobs.jobs.clear()
        job = ow.jobs.add(blocking_state)
        e = err(api.delete(f"/api/workspaces/{ws_id}"), 409, "workspace.remove_jobs_active")
        assert e["details"]["jobs"] == [job.id]
        assert job.id in e["details"]["ids"]
        assert not ow.workspace.closed
    ow.jobs.jobs.clear()

    # host_active_jobs blocks even when workspace is not open (e.g. orphaned job)
    ws_unopened = init_workspace(ow.root.parent / "unopened-orphan", name="OrphanWs", git=False)
    ws_unopened.close()
    state.workspaces.host_active_jobs = lambda wid: ["J0099"] if wid == ws_unopened.id else []
    e = err(api.delete(f"/api/workspaces/{ws_unopened.id}"), 409, "workspace.remove_jobs_active")
    assert e["details"]["jobs"] == ["J0099"]
    state.workspaces.host_active_jobs = lambda _wid: []
    assert api.delete(f"/api/workspaces/{ws_unopened.id}").status_code == 200

    # broken job ledger -> refused
    with monkeypatch.context() as mp:
        mp.setattr(ow.jobs, "running", lambda: (_ for _ in ()).throw(RuntimeError("ledger corrupt")))
        err(api.delete(f"/api/workspaces/{ws_id}"), 409, "workspace.remove_jobs_active")

    # kb_busy during close -> 409, workspace reopened and NOT removed
    ow.kb.current()
    with monkeypatch.context() as mp:
        mp.setattr(knowledge, "stop_indexing", lambda _ow, _timeout: False)
        err(api.delete(f"/api/workspaces/{ws_id}"), 409, "workspace.kb_busy")
    reopened = state.workspaces.get(ws_id)
    assert reopened is not ow and not reopened.workspace.closed
    assert ws_id in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # paused and completed / failed / cancelled jobs do NOT block removal
    reopened.jobs.add(JobState.PAUSED)
    reopened.jobs.add(JobState.COMPLETED)
    reopened.jobs.add(JobState.FAILED)
    reopened.jobs.add(JobState.CANCELLED)
    ok = api.delete(f"/api/workspaces/{ws_id}")
    assert ok.status_code == 200, ok.text
    err(api.get(f"/api/workspaces/{ws_id}"), 404, "workspace.not_found")


def test_workspace_get_rechecks_registry_under_key_lock(
    state: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """A concurrent unregister between get()'s initial registry read and taking the key lock
    must not let get() re-open and re-register the removed workspace."""
    import pytest
    from orange_core.workspace import WorkspaceNotFound, init_workspace, unregister_workspace

    ws = init_workspace(tmp_path / "racy", name="Racy", git=False)
    wid = ws.id
    ws.close()

    orig_key_lock = state.workspaces._key_lock
    unregistered = False

    def racing_key_lock(key: str) -> Any:
        nonlocal unregistered
        if not unregistered:
            unregistered = True
            unregister_workspace(wid)
        return orig_key_lock(key)

    monkeypatch.setattr(state.workspaces, "_key_lock", racing_key_lock)
    with pytest.raises(WorkspaceNotFound):
        state.workspaces.get(wid)
    assert wid not in {w["id"] for w in state.workspaces.list()}


def test_delete_workspace_missing_folder_abandons_jobs_and_refuses_on_failure(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    import shutil

    from orange_core.workspace import init_workspace

    # Missing folder with active chat still refuses with workspace.chat_active
    created = api.post("/api/workspaces", {"path": str(tmp_path / "miss-chat"), "init": True, "name": "MissChat"})
    wid = created.json()["id"]
    ow = state.workspaces.get(wid)
    shutil.rmtree(ow.root)
    end_chat = state.workspaces.begin_chat(ow)
    err(api.delete(f"/api/workspaces/{wid}"), 409, "workspace.chat_active")
    end_chat()

    # Missing folder where host_abandon_jobs fails: refuses and keeps entry
    def fail_abandon(_ws: str, _cancel: bool = False) -> list[str]:
        raise RuntimeError("could not cancel")

    state.workspaces.host_abandon_jobs = fail_abandon
    failed = api.delete(f"/api/workspaces/{wid}", params={"cancel_jobs": True})
    assert failed.status_code >= 400
    assert wid in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # Missing folder where host_abandon_jobs returns cancelled jobs: succeeds and reports cancelled_jobs
    seen_cancel: list[bool] = []
    state.workspaces.host_abandon_jobs = lambda w, cancel=False: (
        seen_cancel.append(cancel) or (["J0001"] if w == wid else [])
    )
    ok = api.delete(f"/api/workspaces/{wid}", params={"cancel_jobs": True})
    assert ok.status_code == 200, ok.text
    assert ok.json()["cancelled_jobs"] == ["J0001"]
    assert seen_cancel == [True]
    assert ok.json()["missing"] is True
    assert not ow.root.exists()

    # Missing unopened folder also abandons instead of refusing for host_active_jobs
    ws2 = init_workspace(tmp_path / "miss-unopened", name="MissUnopened", git=False)
    ws2.close()
    shutil.rmtree(ws2.root)
    state.workspaces.host_active_jobs = lambda w: ["J0002"] if w == ws2.id else []
    state.workspaces.host_abandon_jobs = lambda w, cancel=False: ["J0002"] if w == ws2.id and cancel else []
    ok2 = api.delete(f"/api/workspaces/{ws2.id}", params={"cancel_jobs": True})
    assert ok2.status_code == 200, ok2.text
    assert ok2.json()["cancelled_jobs"] == ["J0002"]
    assert not ws2.root.exists()


def test_delete_workspace_refuses_when_path_changed(
    api: Any, tmp_path: Path, err: Any
) -> None:
    import shutil

    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "orig", name="Beta", git=False)
    wid = ws.id
    orig_path = str(ws.root)
    ws.close()

    # Move the folder and open it at its new place
    moved = tmp_path / "moved"
    shutil.move(orig_path, moved)
    reopened = api.post("/api/workspaces", {"path": str(moved), "init": False})
    assert reopened.status_code == 200, reopened.text
    new_path = reopened.json()["path"]
    assert new_path != orig_path

    # Stale DELETE sending the old path is refused with workspace.path_changed
    e = err(api.delete(f"/api/workspaces/{wid}", params={"path": orig_path}), 409, "workspace.path_changed")
    assert e["details"]["path"] == new_path
    assert wid in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # Matching path succeeds
    ok = api.delete(f"/api/workspaces/{wid}", params={"path": new_path})
    assert ok.status_code == 200, ok.text
    assert wid not in {w["id"] for w in api.get("/api/workspaces").json()["items"]}


def test_reopen_moved_open_workspace_replaces_stale_object(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    import shutil

    created = api.post("/api/workspaces", {"path": str(tmp_path / "proj-a"), "init": True, "name": "MovedProj"})
    assert created.status_code == 201
    wid = created.json()["id"]
    old_ow = state.workspaces.get(wid)
    old_root = old_ow.root
    closed_events: list[str] = []
    state.workspaces.on_close.append(lambda ow: closed_events.append(str(ow.root)))

    # Real copy (old folder still exists) stays refused with duplicate_id
    copy_root = tmp_path / "proj-copy"
    shutil.copytree(old_root, copy_root)
    err(api.post("/api/workspaces", {"path": str(copy_root), "init": False}), 409, "workspace.duplicate_id")
    shutil.rmtree(copy_root)

    # Move the folder so old_root no longer exists
    new_root = tmp_path / "proj-moved"
    shutil.move(old_root, new_root)
    assert not old_root.exists()

    # With an active chat, opening from the new place stays refused with moved_busy
    end_chat = state.workspaces.begin_chat(old_ow)
    err(api.post("/api/workspaces", {"path": str(new_root), "init": False}), 409, "workspace.moved_busy")
    end_chat()

    # With an active host job, opening from the new place stays refused with moved_busy
    state.workspaces.host_active_jobs = lambda w: ["J0009"] if w == wid else []
    err(api.post("/api/workspaces", {"path": str(new_root), "init": False}), 409, "workspace.moved_busy")
    state.workspaces.host_active_jobs = lambda _w: []

    # Without chat or host jobs, opening from the new place closes the stale object and opens the new folder
    reopened = api.post("/api/workspaces", {"path": str(new_root), "init": False})
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["id"] == wid
    assert Path(reopened.json()["path"]) == new_root.resolve()
    assert old_ow.workspace.closed
    assert str(old_root) in closed_events
    assert not old_root.exists(), "must not write anything into the old location"
    assert state.workspaces.get(wid).root == new_root.resolve()
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert Path(listed[wid]["path"]) == new_root.resolve()


def test_delete_workspace_refuses_when_open_root_moved_before_registry_updated(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """G6: if the project is already open at its new root while workspaces.json still holds the old
    path, DELETE with expected_path == old_path must refuse with workspace.path_changed."""
    import shutil

    from orange_core.workspace import init_workspace, open_workspace
    from orange_server.workspaces import OpenWorkspace

    ws = init_workspace(tmp_path / "g6-old", name="G6Proj", git=False)
    wid = ws.id
    old_path = str(ws.root)
    ws.close()

    new_root = (tmp_path / "g6-new").resolve()
    shutil.move(old_path, new_root)

    # Stage: open object inserted at new_root while workspaces.json still has old_path
    new_ws = open_workspace(new_root, strict_reducers=state.workspaces.strict_reducers, register=False)
    staged_ow = OpenWorkspace(new_ws, state.workspaces)
    state.workspaces._open[wid] = staged_ow
    try:
        e = err(api.delete(f"/api/workspaces/{wid}", params={"path": old_path}), 409, "workspace.path_changed")
        assert e["details"]["path"] == str(new_root)
        assert state.workspaces._open.get(wid) is staged_ow
        assert not staged_ow.workspace.closed
        assert wid in {w["id"] for w in api.get("/api/workspaces").json()["items"]}
    finally:
        state.workspaces._open.pop(wid, None)
        staged_ow.close()


def test_get_missing_open_workspace_returns_404_and_moved_busy_refuses_reopen(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """G7: get() refuses an open workspace whose folder is gone (404 missing); reopening a moved
    folder while busy raises workspace.moved_busy (not duplicate_id)."""
    import shutil

    created = api.post("/api/workspaces", {"path": str(tmp_path / "g7-orig"), "init": True, "name": "G7"})
    assert created.status_code == 201
    wid = created.json()["id"]
    old_root = Path(created.json()["path"])
    old_ow = state.workspaces.get(wid)

    new_root = tmp_path / "g7-moved"
    shutil.move(old_root, new_root)
    assert not old_root.exists()

    e = err(api.get(f"/api/workspaces/{wid}"), 404, "workspace.not_found")
    assert e["details"]["missing"] is True
    assert e["details"]["path"] == str(old_root)
    assert not old_root.exists()

    # Busy moved workspace -> workspace.moved_busy (not duplicate_id)
    state.workspaces.host_active_jobs = lambda w: ["J0001"] if w == wid else []
    busy = err(api.post("/api/workspaces", {"path": str(new_root), "init": False}), 409, "workspace.moved_busy")
    assert busy["details"]["open_path"] == str(old_root)
    assert not old_root.exists()
    state.workspaces.host_active_jobs = lambda _w: []

    end_chat = state.workspaces.begin_chat(old_ow)
    busy_chat = err(api.post("/api/workspaces", {"path": str(new_root), "init": False}), 409, "workspace.moved_busy")
    assert busy_chat["details"]["open_path"] == str(old_root)
    end_chat()

    # Free moved workspace -> opens at new_root; a real copy still raises duplicate_id
    opened = api.post("/api/workspaces", {"path": str(new_root), "init": False})
    assert opened.status_code == 200 and Path(opened.json()["path"]) == new_root.resolve()
    assert not old_root.exists()

    copy_root = tmp_path / "g7-copy"
    shutil.copytree(new_root, copy_root)
    err(api.post("/api/workspaces", {"path": str(copy_root), "init": False}), 409, "workspace.duplicate_id")


def _snapshot_tree(root: Path, *, ignore_cache: bool = False) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if ignore_cache and rel.parts and rel.parts[0] == ".orange-cache":
            continue
        if p.name in ("state.db-shm", "state.db-wal"):
            continue
        snap[rel.as_posix()] = p.read_bytes()
    return snap


def test_replaced_folder_serves_new_workspace_and_isolates_old_one(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """Finding B: swapping another project B into open project A's path must isolate A (404 missing,
    no writes into B), open B as itself at A's path, allow reopening A at A-old, and allow removing
    A's entry without touching B."""
    import json
    import shutil

    from orange_core.workspace import init_workspace

    created_a = api.post("/api/workspaces", {"path": str(tmp_path / "proj-a"), "init": True, "name": "Alpha"})
    assert created_a.status_code == 201
    a_id = created_a.json()["id"]
    a_path = Path(created_a.json()["path"])

    ws_b = init_workspace(tmp_path / "proj-b", name="Beta", git=False)
    b_id = ws_b.id
    b_orig = ws_b.root
    ws_b.close()
    # remove B's lock file so any accidental lock touch by A is caught in the file snapshot
    (b_orig / ".orange" / "events" / ".lock").unlink(missing_ok=True)

    a_old = (tmp_path / "proj-a-old").resolve()
    shutil.move(a_path, a_old)
    shutil.move(b_orig, a_path)

    b_snap_before = _snapshot_tree(a_path)
    a_old_snap_before = _snapshot_tree(a_old)

    # (a) Every request for A answers 404 workspace.not_found with missing=True and writes nothing into B
    for resp in (
        api.get(f"/api/workspaces/{a_id}"),
        api.get(f"/api/workspaces/{a_id}/points"),
        api.post(f"/api/workspaces/{a_id}/points", {"idea": "Must not land in B"}),
        api.patch(f"/api/workspaces/{a_id}/config", {"explore": {"top_k": 5}}),
    ):
        e = err(resp, 404, "workspace.not_found")
        assert e["details"]["missing"] is True
    assert _snapshot_tree(a_path) == b_snap_before

    # (b) GET /workspaces shows A missing (and B missing until opened at A's path)
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[a_id]["missing"] is True
    assert listed[b_id]["missing"] is True

    # (c) POST /workspaces {path: a_path} returns B's id and writes go to B's log, A-old unchanged
    opened_b = api.post("/api/workspaces", {"path": str(a_path), "init": False})
    assert opened_b.status_code == 200, opened_b.text
    assert opened_b.json()["id"] == b_id

    listed_after = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed_after[a_id]["missing"] is True
    assert listed_after[b_id]["missing"] is False
    assert Path(listed_after[b_id]["path"]) == a_path

    added = api.post(f"/api/workspaces/{b_id}/points", {"idea": "Belongs to Beta"})
    assert added.status_code == 201, added.text
    b_events = [
        json.loads(line)
        for p in sorted((a_path / ".orange" / "events").glob("*.jsonl"))
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert b_events[0]["data"]["workspace_id"] == b_id
    assert any(ev["type"] == "point.created" and ev["data"]["point"]["title"] for ev in b_events)
    assert _snapshot_tree(a_old) == a_old_snap_before

    # (e) Removing A's entry (while A's stale OpenWorkspace is still open at a_path) writes nothing into B
    b_snap_before_delete = _snapshot_tree(a_path)
    deleted_a = api.delete(f"/api/workspaces/{a_id}")
    assert deleted_a.status_code == 200, deleted_a.text
    assert deleted_a.json()["missing"] is True
    assert _snapshot_tree(a_path) == b_snap_before_delete
    assert a_id not in {w["id"] for w in api.get("/api/workspaces").json()["items"]}

    # (d) A can be reopened at A-old
    reopened_a = api.post("/api/workspaces", {"path": str(a_old), "init": False})
    assert reopened_a.status_code == 200, reopened_a.text
    assert reopened_a.json()["id"] == a_id
    assert Path(reopened_a.json()["path"]) == a_old
    assert api.get(f"/api/workspaces/{a_id}").status_code == 200


def test_swapped_folders_when_both_workspaces_are_open(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """Finding B: when BOTH A and B are open in the server and their folders are swapped,
    both show missing, requests for either fail with 404 missing, and reopening each path
    replaces the stale objects and binds each workspace to its new path."""
    import shutil

    res_a = api.post("/api/workspaces", {"path": str(tmp_path / "both-a"), "init": True, "name": "Alpha"})
    res_b = api.post("/api/workspaces", {"path": str(tmp_path / "both-b"), "init": True, "name": "Beta"})
    assert res_a.status_code == 201 and res_b.status_code == 201
    a_id, a_path = res_a.json()["id"], Path(res_a.json()["path"])
    b_id, b_path = res_b.json()["id"], Path(res_b.json()["path"])
    old_ow_a = state.workspaces.get(a_id)
    old_ow_b = state.workspaces.get(b_id)

    tmp_swap = tmp_path / "both-swap-tmp"
    shutil.move(a_path, tmp_swap)
    shutil.move(b_path, a_path)
    shutil.move(tmp_swap, b_path)

    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[a_id]["missing"] is True
    assert listed[b_id]["missing"] is True

    for wid in (a_id, b_id):
        e = err(api.get(f"/api/workspaces/{wid}"), 404, "workspace.not_found")
        assert e["details"]["missing"] is True

    # Reopen a_path -> opens B there (dropping stale old_ow_b)
    open_at_a = api.post("/api/workspaces", {"path": str(a_path), "init": False})
    assert open_at_a.status_code == 200, open_at_a.text
    assert open_at_a.json()["id"] == b_id
    assert old_ow_b.workspace.closed

    # Reopen b_path -> opens A there (dropping stale old_ow_a)
    open_at_b = api.post("/api/workspaces", {"path": str(b_path), "init": False})
    assert open_at_b.status_code == 200, open_at_b.text
    assert open_at_b.json()["id"] == a_id
    assert old_ow_a.workspace.closed

    # Writes land in the right folders
    assert api.post(f"/api/workspaces/{b_id}/points", {"idea": "Now at a_path"}).status_code == 201
    assert api.post(f"/api/workspaces/{a_id}/points", {"idea": "Now at b_path"}).status_code == 201
    assert state.workspaces.get(b_id).root == a_path
    assert state.workspaces.get(a_id).root == b_path
    assert len(api.get(f"/api/workspaces/{b_id}/points").json()["items"]) == 1
    assert len(api.get(f"/api/workspaces/{a_id}/points").json()["items"]) == 1


def test_delete_open_workspace_does_not_write_views_for_external_events(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """Finding D: removing an open workspace whose log received events from another process must not
    write generated point view files (or snapshots) into its folder; a refused removal keeps views."""
    from orange_core.events import Actor
    from orange_core.points import PointService
    from orange_core.workspace import open_workspace

    created = api.post("/api/workspaces", {"path": str(tmp_path / "ext-views"), "init": True, "name": "Views"})
    assert created.status_code == 201
    wid = created.json()["id"]
    ow = state.workspaces.get(wid)

    # Another process adds a point without writing point views
    other = open_workspace(ow.root, register=False)
    try:
        PointService(other).add_user_point("Added by another process", actor=Actor.user("cli"))
    finally:
        other.close()

    # Confirm no point view files exist yet, then DELETE: no file outside .orange-cache changes
    assert list((ow.root / "points").rglob("*.md")) == []
    before_delete = _snapshot_tree(ow.root, ignore_cache=True)

    removed = api.delete(f"/api/workspaces/{wid}")
    assert removed.status_code == 200, removed.text
    after_delete = _snapshot_tree(ow.root, ignore_cache=True)
    assert after_delete == before_delete
    assert list((ow.root / "points").rglob("*.md")) == []

    # A refused removal (active job) must keep the view/snapshot subscriptions intact
    created2 = api.post("/api/workspaces", {"path": str(tmp_path / "keep-views"), "init": True, "name": "KeepViews"})
    assert created2.status_code == 201
    wid2 = created2.json()["id"]
    ow2 = state.workspaces.get(wid2)
    ow2.jobs.add(JobState.RUNNING)
    err(api.delete(f"/api/workspaces/{wid2}"), 409, "workspace.remove_jobs_active")
    assert ow2._unsubscribe_views is not None
    assert ow2._unsubscribe_snapshots is not None
    ow2.jobs.jobs.clear()
    assert api.post(f"/api/workspaces/{wid2}/points", {"idea": "Still writes views"}).status_code == 201
    assert list((ow2.root / "points").rglob("point.md")) != []


def test_unreadable_workspace_folder_list_and_delete(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """Finding G: chmod 000 on a registered folder must not break GET /workspaces or DELETE (closed or open)."""
    import os

    import pytest
    from orange_core.workspace import init_workspace

    if os.geteuid() == 0:
        pytest.skip("root ignores chmod 000")

    ws_closed = init_workspace(tmp_path / "perm-closed", name="PermClosed", git=False)
    closed_id, closed_root = ws_closed.id, ws_closed.root
    ws_closed.close()

    res_open = api.post("/api/workspaces", {"path": str(tmp_path / "perm-open"), "init": True, "name": "PermOpen"})
    assert res_open.status_code == 201
    open_id, open_root = res_open.json()["id"], Path(res_open.json()["path"])

    res_ok = api.post("/api/workspaces", {"path": str(tmp_path / "perm-ok"), "init": True, "name": "PermOk"})
    assert res_ok.status_code == 201
    ok_id = res_ok.json()["id"]

    os.chmod(closed_root, 0)
    os.chmod(open_root, 0)
    try:
        listed_resp = api.get("/api/workspaces")
        assert listed_resp.status_code == 200, listed_resp.text
        listed = {w["id"]: w for w in listed_resp.json()["items"]}
        assert listed[closed_id]["missing"] is True and listed[closed_id]["open"] is False
        assert listed[open_id]["missing"] is True and listed[open_id]["open"] is True
        assert listed[ok_id]["missing"] is False and listed[ok_id]["open"] is True

        e = err(api.get(f"/api/workspaces/{open_id}"), 404, "workspace.not_found")
        assert e["details"]["missing"] is True

        del_closed = api.delete(f"/api/workspaces/{closed_id}")
        assert del_closed.status_code == 200, del_closed.text
        assert del_closed.json()["missing"] is True

        del_open = api.delete(f"/api/workspaces/{open_id}")
        assert del_open.status_code == 200, del_open.text
        assert del_open.json()["missing"] is True
    finally:
        os.chmod(closed_root, 0o755)
        os.chmod(open_root, 0o755)
