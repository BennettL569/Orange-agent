from __future__ import annotations

import json
import shutil
import stat
import threading
import tomllib

import pytest
from orange_core.config import ConfigConflict, ProjectConfig, patch_config
from orange_core.errors import ReadOnlyWorkspace, ValidationFailed
from orange_core.events import Actor, EntityRow, NewEvent, register_slice, unregister_slice
from orange_core.workspace import (
    Workspace,
    WorkspaceExists,
    WorkspaceNotFound,
    detect_storage_warnings,
    init_workspace,
    list_registered_workspaces,
    open_workspace,
    resolve_workspace,
    unregister_workspace,
)


def point_created(pid: str, **data) -> NewEvent:
    # a minimal valid PointCreatedData payload (the card merged with the test's extra keys)
    card = {"origin": "agent", "status": "candidate", "title": "T", **data}
    return NewEvent(
        type="point.created", actor=Actor.user(), subject=pid, data={"display_id": pid, "point": card}
    )


# --- init -------------------------------------------------------------------------------------


def test_init_creates_layout_files_and_event(tmp_path, orange_home):
    ws = init_workspace(tmp_path / "proj", name="My project", locale="zh-CN", git=False)
    root = (tmp_path / "proj").resolve()
    assert ws.root == root
    for rel in (
        ".orange/events", ".orange/skills", ".orange-cache/sessions", ".orange-cache/backups", "direction/reports",
        "points", "experiments", "data/raw", "data/processed", "results/figures", "results/tables", "papers",
        "references/pdf", "references/parsed", "references/notes", "knowledge",
    ):  # fmt: skip
        assert (root / rel).is_dir(), rel
    cfg = tomllib.loads((root / "orange.toml").read_text())
    assert cfg["schema_version"] == 1
    assert cfg["project"]["name"] == "My project"
    assert cfg["project"]["workspace_id"] == ws.id
    assert cfg["locale"] == {"ui_locale": "zh-CN", "agent_language": "zh-CN", "paper_language": "en"}
    orange_md = (root / "ORANGE.md").read_text()
    assert "for the agents" in orange_md and "My project" in orange_md and "中文说明" in orange_md
    assert "ORANGE.md" in (root / "AGENTS.md").read_text()
    gitignore = (root / ".gitignore").read_text().splitlines()
    for line in (
        ".orange-cache/",
        "references/pdf/",
        "references/parsed/",
        "experiments/*/code/",
        "papers/packs/",
    ):
        assert line in gitignore
    assert not (root / ".git").exists()
    events = ws.events.read_all()
    assert [e.type for e in events] == ["workspace.initialized"]
    assert events[0].data["workspace_id"] == ws.id
    assert events[0].data["git"] == "skipped"
    assert ws.state.workspace.initialized and ws.state.workspace.name == "My project"
    assert (root / ".orange-cache" / "state.db").exists()
    assert ws.query_entities("workspace")[0]["id"] == ws.id
    reg = json.loads((orange_home / "workspaces.json").read_text())
    assert reg[ws.id]["path"] == str(root) and reg[ws.id]["name"] == "My project"
    assert stat.S_IMODE((orange_home / "workspaces.json").stat().st_mode) == 0o600
    ws.close()


def test_init_in_existing_folder_keeps_files_and_merges_gitignore(tmp_path):
    root = tmp_path / "existing"
    root.mkdir()
    (root / "notes.txt").write_text("hi")
    (root / ".gitignore").write_text("*.pyc")
    ws = init_workspace(root, git=False)
    assert ws.name == "existing"
    assert (root / "notes.txt").read_text() == "hi"
    lines = (root / ".gitignore").read_text().splitlines()
    assert lines[0] == "*.pyc" and ".orange-cache/" in lines


def test_init_refuses_existing_workspace(tmp_path):
    init_workspace(tmp_path / "w", git=False).close()
    with pytest.raises(WorkspaceExists) as exc:
        init_workspace(tmp_path / "w", git=False)
    assert exc.value.code == "workspace.already_exists"
    (tmp_path / "w" / "orange.toml").unlink()
    with pytest.raises(WorkspaceExists):
        init_workspace(tmp_path / "w", git=False)


def test_init_rejects_bad_locale(tmp_path):
    with pytest.raises(ValidationFailed):
        init_workspace(tmp_path / "w", locale="fr", git=False)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_init_runs_git(tmp_path):
    ws = init_workspace(tmp_path / "g", git=True)
    assert (ws.root / ".git").is_dir()
    assert ws.events.read_all()[0].data["git"] == "initialized"


def test_init_never_fails_without_git(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ws = init_workspace(tmp_path / "nogit", git=True)
    assert ws.events.read_all()[0].data["git"] == "unavailable"
    nested = init_workspace(ws.root / "inner", git=True)  # parent is no repo here
    assert nested.events.read_all()[0].data["git"] == "unavailable"


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_init_inside_another_repo_gets_its_own_repo(tmp_path):
    # e.g. a workspace created inside a thesis repository: snapshots must not land in that history
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    ws = init_workspace(tmp_path / "repo" / "sub", git=True)
    assert ws.events.read_all()[0].data["git"] == "initialized"
    assert (ws.root / ".git").is_dir()


def test_init_in_existing_repo_root_reuses_it(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    ws = init_workspace(tmp_path / "repo", git=True)
    assert ws.events.read_all()[0].data["git"] == "existing"


# --- open -------------------------------------------------------------------------------------


def test_open_replays_state(workspace):
    with workspace.transaction():
        pid = workspace.allocate_display_id("P")
        workspace.commit(point_created(pid))
    again = open_workspace(workspace.root)
    assert again.id == workspace.id
    assert again.state.counters == {"P": 1}
    assert again.state.last_seq == 2
    assert not again.read_only
    again.close()


def test_open_missing_workspace(tmp_path):
    with pytest.raises(WorkspaceNotFound) as exc:
        open_workspace(tmp_path)
    assert exc.value.code == "workspace.not_found"


def test_open_recreates_missing_layout_dirs(workspace):
    shutil.rmtree(workspace.paths.results)
    shutil.rmtree(workspace.paths.cache_dir)
    again = open_workspace(workspace.root)
    assert again.paths.results_figures.is_dir()
    assert again.paths.state_db.exists()
    again.close()


def test_newer_schema_opens_read_only(workspace):
    text = workspace.paths.orange_toml.read_text().replace("schema_version = 1", "schema_version = 99")
    text += "\n[shiny_v99_feature]\nenabled = true\n"
    workspace.paths.orange_toml.write_text(text)
    workspace.paths.state_db.unlink()
    ro = open_workspace(workspace.root)
    assert ro.read_only
    assert ro.state.workspace.initialized
    assert not ro.paths.state_db.exists()  # no cache writes in read-only mode
    with pytest.raises(ReadOnlyWorkspace) as exc:
        ro.commit(point_created("P0001"))
    assert exc.value.code == "workspace.read_only"
    with pytest.raises(ReadOnlyWorkspace):
        with ro.transaction():
            pass
    with pytest.raises(ReadOnlyWorkspace):
        ro.allocate_display_id("P")
    with pytest.raises(ReadOnlyWorkspace):
        ro.save_config(ro.config)
    assert ro.query_entities("workspace") == []
    # a newer program still writing is picked up by refresh()
    workspace.commit(point_created("P0001"))
    assert [e.seq for e in ro.refresh()] == [2]
    assert ro.state.counters == {"P": 1}


def test_newer_schema_with_unreadable_config_raises_read_only(workspace):
    workspace.paths.orange_toml.write_text('schema_version = 5\n[explore]\ntop_k = "many"\n')
    with pytest.raises(ReadOnlyWorkspace):
        open_workspace(workspace.root)


# --- transactions, display ids ---------------------------------------------------------------


def test_allocate_requires_transaction(workspace):
    with pytest.raises(RuntimeError, match="transaction"):
        workspace.allocate_display_id("P")


def test_allocations_within_one_transaction_are_distinct(workspace):
    with workspace.transaction():
        a = workspace.allocate_display_id("P")
        b = workspace.allocate_display_id("P")
        q = workspace.allocate_display_id("Q")
        assert (a, b, q) == ("P0001", "P0002", "Q0001")
        workspace.commit([point_created(a), point_created(b)])
        assert workspace.allocate_display_id("P") == "P0003"
    with workspace.transaction():
        # P0003 was never committed: it is reused
        assert workspace.allocate_display_id("P") == "P0003"
    assert workspace.state.counters["P"] == 2


def test_transaction_is_reentrant(workspace):
    with workspace.transaction():
        with workspace.transaction():
            pid = workspace.allocate_display_id("P")
            workspace.commit(point_created(pid))
        assert workspace.in_transaction
        assert workspace.allocate_display_id("P") == "P0002"
    assert not workspace.in_transaction


def test_commit_returns_events_and_handles_idempotency(workspace):
    first = workspace.commit(NewEvent(type="job.step_done", actor=Actor.agent("explorer"), idem="j1:s1:r1"))
    again = workspace.commit([NewEvent(type="job.step_done", actor=Actor.agent("explorer"), idem="j1:s1:r1")])
    assert again == first
    assert workspace.state.last_seq == 2
    assert workspace.commit([]) == []


def test_concurrent_threads_never_duplicate_seq_or_display_ids(workspace):
    n_threads, per_thread = 8, 25
    results: list[str] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(n_threads)
    lock = threading.Lock()

    def worker():
        try:
            barrier.wait()
            for _ in range(per_thread):
                with workspace.transaction():
                    pid = workspace.allocate_display_id("P")
                    workspace.commit(point_created(pid))
                with lock:
                    results.append(pid)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    total = n_threads * per_thread
    assert len(set(results)) == total
    assert sorted(results) == [f"P{i:04d}" for i in range(1, total + 1)]
    events = workspace.events.read_all()
    assert [e.seq for e in events] == list(range(1, total + 2))
    assert workspace.state.counters["P"] == total
    reopened = open_workspace(workspace.root)
    assert reopened.state.counters["P"] == total
    reopened.close()


def test_two_workspace_objects_on_same_root_share_the_lock(workspace):
    other = open_workspace(workspace.root)
    ids: list[str] = []

    def worker(ws):
        for _ in range(20):
            with ws.transaction():
                pid = ws.allocate_display_id("P")
                ws.commit(point_created(pid))
            ids.append(pid)

    threads = [threading.Thread(target=worker, args=(w,)) for w in (workspace, other)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 40
    workspace.refresh()
    other.refresh()
    assert workspace.state.counters["P"] == other.state.counters["P"] == 40
    other.close()


# --- subscribers ------------------------------------------------------------------------------


def test_subscribers_notified_after_commit_and_errors_swallowed(workspace, caplog):
    seen: list[list[int]] = []
    in_txn: list[bool] = []

    def good(events):
        seen.append([e.seq for e in events])
        in_txn.append(workspace.in_transaction)

    def bad(events):
        raise ValueError("subscriber bug")

    unsub_good = workspace.subscribe(good)
    workspace.subscribe(bad)
    with workspace.transaction():
        workspace.commit(point_created("P0001"))
        workspace.commit(point_created("P0002"))
        assert seen == []  # delivered only after the outermost transaction exits
    assert seen == [[2], [3]]
    assert in_txn == [False, False]
    assert "subscriber bug" in caplog.text
    unsub_good()
    workspace.commit(point_created("P0003"))
    assert seen == [[2], [3]]


def test_subscriber_may_commit_reentrantly(workspace):
    seen: list[str] = []

    def echo(events):
        for e in events:
            seen.append(e.type)
            if e.type == "point.created":
                workspace.commit(NewEvent(type="point.indexed", actor=Actor.system(), subject=e.subject))

    workspace.subscribe(echo)
    workspace.commit(point_created("P0001"))
    assert seen == ["point.created", "point.indexed"]


def test_notifications_delivered_even_if_block_raises(workspace):
    seen = []
    workspace.subscribe(lambda events: seen.extend(e.seq for e in events))
    with pytest.raises(KeyError):
        with workspace.transaction():
            workspace.commit(point_created("P0001"))
            raise KeyError("later failure")
    assert seen == [2]


def test_notifications_in_seq_order_across_threads(workspace):
    seen: list[int] = []
    workspace.subscribe(lambda events: seen.extend(e.seq for e in events))

    def worker():
        for _ in range(30):
            workspace.commit(NewEvent(type="noise.made", actor=Actor.system()))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen == list(range(2, 122))


def test_refresh_notifies_external_events(workspace):
    other = open_workspace(workspace.root)
    seen = []
    workspace.subscribe(lambda events: seen.extend(e.subject for e in events))
    other.commit(point_created("P0005"))
    assert seen == []
    workspace.refresh()
    assert seen == ["P0005"]
    assert workspace.state.counters["P"] == 5
    other.close()


# --- config -----------------------------------------------------------------------------------


def test_save_config_writes_file_and_commits_event(workspace):
    new = patch_config(workspace.config, {"budget": {"explore_window": 80.0}, "project": {"name": "Renamed"}})
    events = workspace.save_config(new, actor=Actor.user("web"))
    assert events[0].type == "config.changed"
    assert events[0].data == {
        "changed": ["budget.explore_window", "project.name"],
        "source": "api",
        "name": "Renamed",
    }
    assert events[0].actor == Actor.user("web")
    assert tomllib.loads(workspace.paths.orange_toml.read_text())["budget"]["explore_window"] == 80.0
    assert workspace.config.budget.explore_window == 80.0
    assert workspace.state.workspace.config_revision == 1
    assert workspace.state.workspace.name == "Renamed"
    assert workspace.save_config(new) == []  # unchanged → no event
    with pytest.raises(ValidationFailed):
        workspace.save_config(
            patch_config(new, {"project": {"workspace_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427"}})
        )
    with pytest.raises(TypeError):
        workspace.save_config({"budget": {}})  # type: ignore[arg-type]


def test_reload_config_after_manual_edit(workspace):
    text = workspace.paths.orange_toml.read_text().replace("top_k = 3", "top_k = 5")
    workspace.paths.orange_toml.write_text(text)
    assert workspace.reload_config() == ["explore.top_k"]
    assert workspace.config.explore.top_k == 5
    last = workspace.events.read_all()[-1]
    assert last.type == "config.changed" and last.data["source"] == "file"
    assert workspace.reload_config() == []


def test_config_file_signature_tells_hand_edits_from_own_writes(workspace):
    """The server takes in a hand edit of orange.toml by itself (p03): it asks
    ``config_file_changed()`` on each request, so its own writes and reloads must not count."""
    assert workspace.config_file_changed() is False
    workspace.save_config(patch_config(workspace.config, {"explore": {"top_k": 4}}))
    assert workspace.config_file_changed() is False  # our own write
    text = workspace.paths.orange_toml.read_text().replace("top_k = 4", "top_k = 6")
    workspace.paths.orange_toml.write_text(text + "\n# edited by hand\n")
    assert workspace.config_file_changed() is True
    assert workspace.reload_config() == ["explore.top_k"]
    assert workspace.config_file_changed() is False  # taken in
    # a broken edit is remembered as seen, so it is not retried on every request
    workspace.paths.orange_toml.write_text(text.replace("[explore]", "[explore\n"))
    assert workspace.config_file_changed() is True
    workspace.mark_config_file_seen()
    assert workspace.config_file_changed() is False
    assert workspace.config.explore.top_k == 6  # the last valid settings stay


def test_rebuild_state(workspace):
    workspace.commit(point_created("P0001"))
    workspace.paths.state_db.unlink()
    state = workspace.rebuild_state()
    assert state.counters == {"P": 1}
    assert workspace.paths.state_db.exists()
    assert workspace.query_entities("workspace")


def test_workspace_is_context_manager(tmp_path):
    with init_workspace(tmp_path / "cm", git=False) as ws:
        assert isinstance(ws, Workspace)
        assert "cm" in repr(ws)


# --- registry ---------------------------------------------------------------------------------


def test_registry_list_resolve_unregister(tmp_path, orange_home):
    a = init_workspace(tmp_path / "alpha", name="Alpha", git=False)
    b = init_workspace(tmp_path / "beta", name="Beta", git=False)
    listed = list_registered_workspaces()
    assert [w.id for w in listed] == [b.id, a.id]  # most recent first
    assert all(w.exists for w in listed)
    assert resolve_workspace(a.id) == a.root
    assert resolve_workspace(str(b.root)) == b.root
    assert resolve_workspace("Alpha") == a.root
    assert resolve_workspace(a.id[:8]) == a.root
    with pytest.raises(WorkspaceNotFound):
        resolve_workspace("does-not-exist")
    open_workspace(a.root).close()
    assert list_registered_workspaces()[0].id == a.id
    shutil.rmtree(b.root)
    assert {w.id: w.exists for w in list_registered_workspaces()} == {a.id: True, b.id: False}
    assert unregister_workspace(b.id) is True
    assert unregister_workspace(b.id) is False
    assert [w.id for w in list_registered_workspaces()] == [a.id]


def test_corrupt_registry_is_backed_up(tmp_path, orange_home):
    (orange_home / "workspaces.json").write_text("{not json")
    assert list_registered_workspaces() == []
    ws = init_workspace(tmp_path / "w", git=False)
    assert [w.id for w in list_registered_workspaces()] == [ws.id]
    assert list(orange_home.glob("workspaces.json.corrupt-*"))


def test_register_false_leaves_registry_alone(tmp_path, orange_home):
    init_workspace(tmp_path / "w", git=False, register=False)
    assert not (orange_home / "workspaces.json").exists()


def test_match_registered_workspace_and_home_cache(tmp_path, orange_home, monkeypatch):
    from orange_core.paths import home_paths
    from orange_core.workspace import (
        WorkspaceAmbiguous,
        match_registered_workspace,
        register_workspace,
        workspace_home_cache,
    )

    a = init_workspace(tmp_path / "alpha", name="Alpha", git=False)
    b = init_workspace(tmp_path / "beta", name="Shared", git=False)
    c = init_workspace(tmp_path / "gamma", name="Shared", git=False)
    for w in (a, b, c):
        w.close()

    # exact id, path, unique name, unique id prefix (>= 4 chars)
    assert match_registered_workspace(a.id).id == a.id
    assert match_registered_workspace(str(a.root)).id == a.id
    assert match_registered_workspace("Alpha").id == a.id
    assert match_registered_workspace(a.id[:4]).id == a.id

    # prefix shorter than 4 chars does not match
    with pytest.raises(WorkspaceNotFound):
        match_registered_workspace(a.id[:3])

    # path of a deleted folder still matches (including ~ expansion)
    shutil.rmtree(a.root)
    assert not a.root.exists()
    assert match_registered_workspace(str(a.root)).id == a.id
    monkeypatch.setenv("HOME", str(tmp_path))
    assert match_registered_workspace("~/alpha").id == a.id
    assert not a.root.exists()
    # resolve_workspace still does not match a deleted folder by path
    with pytest.raises(WorkspaceNotFound):
        resolve_workspace(str(a.root))

    # ambiguous name raises WorkspaceAmbiguous with readable candidates and structured list
    with pytest.raises(WorkspaceAmbiguous) as exc_name:
        match_registered_workspace("Shared")
    assert exc_name.value.code == "workspace.ambiguous"
    assert f"Shared — {b.root} ({b.id})" in exc_name.value.details["candidates"]
    assert f"Shared — {c.root} ({c.id})" in exc_name.value.details["candidates"]
    assert {m["id"] for m in exc_name.value.details["matches"]} == {b.id, c.id}

    # ambiguous prefix
    register_workspace("deadbeef-1111-4000-8000-000000000001", tmp_path / "dup1", "Dup1")
    register_workspace("deadbeef-2222-4000-8000-000000000002", tmp_path / "dup2", "Dup2")
    with pytest.raises(WorkspaceAmbiguous) as exc_prefix:
        match_registered_workspace("deadbeef")
    assert exc_prefix.value.code == "workspace.ambiguous"
    assert {m["id"] for m in exc_prefix.value.details["matches"]} == {
        "deadbeef-1111-4000-8000-000000000001",
        "deadbeef-2222-4000-8000-000000000002",
    }

    # ambiguous path (two entries pointing to the same resolved path)
    register_workspace("cafe0000-1111-4000-8000-000000000001", tmp_path / "same", "Same1")
    register_workspace("cafe0000-2222-4000-8000-000000000002", tmp_path / "same", "Same2")
    with pytest.raises(WorkspaceAmbiguous) as exc_path:
        match_registered_workspace(str(tmp_path / "same"))
    assert exc_path.value.code == "workspace.ambiguous"
    assert len(exc_path.value.details["matches"]) == 2

    # no match
    with pytest.raises(WorkspaceNotFound):
        match_registered_workspace("no-such-workspace")

    # home cache helper: None when absent, Path when present, does not create
    assert workspace_home_cache(a.id) is None
    cache = home_paths(create=False).workspace_cache(a.id)
    assert not cache.exists()
    cache.mkdir(parents=True)
    assert workspace_home_cache(a.id) == cache


def test_match_registered_workspace_rejects_empty_and_blank_keeps_dot(
    tmp_path, orange_home, monkeypatch
):
    from orange_core.workspace import match_registered_workspace

    ws = init_workspace(tmp_path / "curr", name="Curr", git=False)
    ws.close()
    monkeypatch.chdir(ws.root)

    for blank in ("", " ", "   ", "\t\n"):
        with pytest.raises(WorkspaceNotFound):
            match_registered_workspace(blank)

    assert match_registered_workspace(".").id == ws.id


def test_match_registered_workspace_case_and_unicode(tmp_path, orange_home):
    import unicodedata

    from orange_core.workspace import (
        WorkspaceAmbiguous,
        match_registered_workspace,
    )

    # Unicode NFC vs NFD on workspace names (filesystem-independent)
    nfc_name = unicodedata.normalize("NFC", "Café Study")
    nfd_name = unicodedata.normalize("NFD", "Café Study")
    assert nfc_name != nfd_name
    u_ws = init_workspace(tmp_path / "unicode-proj", name=nfc_name, git=False)
    u_ws.close()
    assert match_registered_workspace(nfd_name).id == u_ws.id
    assert match_registered_workspace(nfc_name).id == u_ws.id

    # Case-insensitive filesystem path matching via samefile (skip on case-sensitive FS)
    probe = tmp_path / "CaseProbeDir"
    probe.mkdir()
    case_insensitive = (tmp_path / "caseprobedir").exists()
    if not case_insensitive:
        pytest.skip("case-sensitive filesystem")

    proj = init_workspace(tmp_path / "MyProj", name="MyProj", git=False)
    proj.close()
    lower_path = tmp_path / "myproj"
    assert match_registered_workspace(str(lower_path)).id == proj.id

    # Missing folder keeps plain path comparison (different case does not match once deleted)
    gone = init_workspace(tmp_path / "GoneProj", name="GoneProj", git=False)
    gone.close()
    shutil.rmtree(gone.root)
    with pytest.raises(WorkspaceNotFound):
        match_registered_workspace(str(tmp_path / "goneproj"))

    # Several existing entries pointing to the same folder (different spellings) are ambiguous
    both = init_workspace(tmp_path / "BothCase", name="Both1", git=False)
    both.close()
    # (the older entry is of a project that was replaced: register_workspace() would refuse to write it now)
    registry = orange_home / "workspaces.json"
    entries = json.loads(registry.read_text(encoding="utf-8"))
    older = {**entries[both.id], "path": str(tmp_path / "BOTHCASE"), "name": "Both2"}
    entries["aaaa1111-1111-4000-8000-000000000001"] = older
    registry.write_text(json.dumps(entries), encoding="utf-8")
    with pytest.raises(WorkspaceAmbiguous) as exc:
        match_registered_workspace(str(tmp_path / "bothcase"))
    assert {m["id"] for m in exc.value.details["matches"]} == {
        both.id,
        "aaaa1111-1111-4000-8000-000000000001",
    }


# --- storage warnings -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/Users/me/Library/Mobile Documents/com~apple~CloudDocs/research", "storage.icloud"),
        ("/Users/me/Dropbox/research", "storage.dropbox"),
        ("/Users/me/Library/CloudStorage/Dropbox-Personal/x", "storage.dropbox"),
        ("/Users/me/OneDrive - Contoso/x", "storage.onedrive"),
        ("/Users/me/Library/CloudStorage/GoogleDrive-me@example.org/My Drive/x", "storage.google_drive"),
        ("/home/me/Nutstore Files/x", "storage.nutstore"),
        ("/home/me/坚果云/研究", "storage.nutstore"),
    ],
)
def test_sync_folder_detection(path, code):
    assert code in detect_storage_warnings(path, mounts=[])


def test_network_fs_detection():
    mounts = [("/", "apfs"), ("/Volumes/lab", "smbfs"), ("/mnt/nfs", "nfs4"), ("/Volumes/labx", "apfs")]
    assert detect_storage_warnings("/Volumes/lab/project", mounts=mounts) == ["storage.network_fs"]
    assert detect_storage_warnings("/mnt/nfs", mounts=mounts) == ["storage.network_fs"]
    assert detect_storage_warnings("/Volumes/labx/project", mounts=mounts) == []
    assert detect_storage_warnings("/Users/me/research", mounts=mounts) == []


def test_storage_warnings_on_real_system_do_not_crash(workspace):
    assert workspace.storage_warnings == []
    assert isinstance(detect_storage_warnings(workspace.root), list)


def test_project_config_type_used(workspace):
    assert isinstance(workspace.config, ProjectConfig)


# --- regressions from review ------------------------------------------------------------------


@pytest.fixture
def tag_slice():
    def created(state, e):
        state[e.subject] = {"tags": e.data["tags"]}  # keeps a reference into event.data …

    def tagged(state, e):
        state[e.subject]["tags"].append(e.data["tag"])  # … and mutates it later

    register_slice("revtags", initial=dict, reducers={"tag.created": created, "tag.added": tagged})
    yield
    unregister_slice("revtags")


@pytest.fixture
def thing_slice():
    def created(state, e):
        state[e.subject] = e.data.get("kind", "thing")

    register_slice(
        "revthings",
        initial=dict,
        reducers={"thing.created": created},
        entity_rows=lambda s: (EntityRow(kind="thing", id=i) for i in s),
    )
    yield
    unregister_slice("revthings")


def tag_event(type_: str, subject: str, **data) -> NewEvent:
    return NewEvent(type=type_, actor=Actor.user(), subject=subject, data=data)


def test_rebuild_state_equals_fresh_open_with_aliasing_reducers(tmp_path, tag_slice):
    ws = init_workspace(tmp_path / "ws", git=False, register=False)
    mutated: list[str] = []

    def nosy_subscriber(events):
        for e in events:
            if "tags" in e.data:
                e.data["tags"].append("from-subscriber")  # must not reach the projection
                mutated.append(e.subject)

    ws.subscribe(nosy_subscriber)
    [created] = ws.commit(tag_event("tag.created", "a", tags=["x"]))
    created.data["tags"].append("from-caller")  # neither may the caller's copy
    ws.commit(tag_event("tag.added", "a", tag="y"))
    assert mutated == ["a"]
    assert ws.state.revtags["a"]["tags"] == ["x", "y"]
    rebuilt = ws.rebuild_state().revtags["a"]["tags"]
    fresh = open_workspace(ws.root, register=False)
    assert rebuilt == fresh.state.revtags["a"]["tags"] == ["x", "y"]
    fresh.close()


def test_open_holds_the_lock_while_it_writes_the_mirror(tmp_path, thing_slice, monkeypatch):
    from orange_core.events.projection import Projector

    ws1 = init_workspace(tmp_path / "ws", git=False, register=False)
    ws1.commit(tag_event("thing.created", "seed"))
    original = Projector._sync_mirror_full
    racers: list[threading.Thread] = []
    blocked: list[bool] = []

    def racing(self, state, *, force):
        if not racers and not force:
            # another writer commits between the opener's replay and its full mirror write
            t = threading.Thread(target=lambda: ws1.commit(tag_event("thing.created", "X")))
            t.start()
            t.join(timeout=0.3)
            racers.append(t)
            blocked.append(t.is_alive())
        return original(self, state, force=force)

    monkeypatch.setattr(Projector, "_sync_mirror_full", racing)
    ws2 = open_workspace(ws1.root, register=False)
    monkeypatch.setattr(Projector, "_sync_mirror_full", original)
    racers[0].join(timeout=10)
    assert blocked == [True]  # the racing commit had to wait for the opener's lock
    ws1.commit(tag_event("thing.created", "Y"))
    ws3 = open_workspace(ws1.root, register=False)
    assert {r["id"] for r in ws3.query_entities("thing")} == set(ws3.state.revthings) == {"seed", "X", "Y"}
    for w in (ws1, ws2, ws3):
        w.close()


def test_save_config_keeps_changes_saved_by_another_writer(workspace):
    other = open_workspace(workspace.root, register=False)
    workspace.save_config(patch_config(workspace.config, {"project": {"name": "Renamed by A"}}))
    other.refresh()
    assert other.config.project.name == "Renamed by A" == other.name  # follows config.changed
    other.save_config(patch_config(other.config, {"budget": {"explore_window": 99.0}}))
    on_disk = tomllib.loads(workspace.paths.orange_toml.read_text())
    assert on_disk["project"]["name"] == "Renamed by A"
    assert on_disk["budget"]["explore_window"] == 99.0
    workspace.refresh()
    assert workspace.config.budget.explore_window == 99.0
    other.close()


def test_save_config_refuses_to_overwrite_a_hand_edit(workspace):
    toml = workspace.paths.orange_toml
    toml.write_text(toml.read_text().replace("top_k = 3", "top_k = 7"))  # edited by hand
    before = workspace.events.last_seq
    with pytest.raises(ConfigConflict) as exc:
        workspace.save_config(patch_config(workspace.config, {"budget": {"explore_window": 99.0}}))
    assert exc.value.code == "config.conflict"
    assert exc.value.details["keys"] == ["explore.top_k"]
    assert "top_k = 7" in toml.read_text()
    assert workspace.events.last_seq == before
    assert workspace.reload_config() == ["explore.top_k"]
    workspace.save_config(patch_config(workspace.config, {"budget": {"explore_window": 99.0}}))
    on_disk = tomllib.loads(toml.read_text())
    assert (on_disk["explore"]["top_k"], on_disk["budget"]["explore_window"]) == (7, 99.0)


def _bump_schema(ws, version: int = 2) -> None:
    toml = ws.paths.orange_toml
    toml.write_text(toml.read_text().replace("schema_version = 1", f"schema_version = {version}"))


def test_newer_schema_on_disk_makes_open_workspace_read_only_on_save(workspace):
    _bump_schema(workspace)  # a newer Orange migrated the workspace while we had it open
    with pytest.raises(ReadOnlyWorkspace):
        workspace.save_config(patch_config(workspace.config, {"budget": {"explore_window": 1.0}}))
    assert "schema_version = 2" in workspace.paths.orange_toml.read_text()  # migration not destroyed
    assert workspace.read_only
    with pytest.raises(ReadOnlyWorkspace):
        workspace.commit(point_created("P0001"))
    with pytest.raises(ReadOnlyWorkspace):
        workspace.events.append([point_created("P0001")])
    assert workspace.query_entities("workspace") == []  # mirror detached


def test_newer_schema_announced_by_config_changed_flips_to_read_only(workspace):
    from orange_core.events import EventStore

    _bump_schema(workspace)
    EventStore(workspace.paths.events_dir).append(  # the newer Orange records its change
        [
            NewEvent(
                type="config.changed",
                actor=Actor.system(),
                data={"changed": ["schema_version"], "source": "api"},
            )
        ]
    )
    workspace.refresh()
    assert workspace.read_only
    assert workspace.config.schema_version == 2
    with pytest.raises(ReadOnlyWorkspace):
        with workspace.transaction():
            pass


def test_reload_config_with_newer_schema_goes_read_only_and_commits_nothing(workspace):
    _bump_schema(workspace)
    before = workspace.events.last_seq
    assert workspace.reload_config() == ["schema_version"]
    assert workspace.read_only
    assert workspace.events.last_seq == before
    with pytest.raises(ReadOnlyWorkspace):
        workspace.save_config(workspace.config)


def test_concurrent_init_of_one_folder_creates_one_workspace(tmp_path):
    root = tmp_path / "ws"
    barrier = threading.Barrier(2)
    made: list[str] = []
    refused: list[BaseException] = []

    def run():
        barrier.wait()
        try:
            made.append(init_workspace(root, git=False, register=False).id)
        except WorkspaceExists as exc:
            refused.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1 and len(refused) == 1
    ws = open_workspace(root, register=False)
    inits = [e for e in ws.events.read_all() if e.type == "workspace.initialized"]
    assert [e.data["workspace_id"] for e in inits] == made == [ws.id]
    assert ws.state.workspace.workspace_id == ws.id
    ws.close()


def test_read_only_workspace_blocks_direct_event_store_writes(workspace):
    _bump_schema(workspace, 3)
    shutil.rmtree(workspace.paths.cache_dir)
    (workspace.paths.events_dir / ".lock").unlink()
    before = sorted(str(p.relative_to(workspace.root)) for p in workspace.root.rglob("*"))
    ro = open_workspace(workspace.root, register=False)
    assert ro.read_only
    ro.refresh()
    ro.events.read_all()
    ro.rebuild_state()
    ro.reload_config()
    with pytest.raises(ReadOnlyWorkspace):
        ro.events.append([point_created("P0001")])
    with pytest.raises(ReadOnlyWorkspace):
        with ro.events.locked():
            pass
    after = sorted(str(p.relative_to(workspace.root)) for p in workspace.root.rglob("*"))
    assert after == before  # no lock file, no cache, no events


def test_log_rewritten_underneath_an_open_workspace_is_replayed(workspace):
    workspace.commit(point_created("P0001"))
    workspace.commit(point_created("P0002"))
    assert workspace.state.counters == {"P": 2}
    [path] = workspace.events.files()
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:2]))  # e.g. git checkout of an older log
    workspace.refresh()
    assert workspace.state.counters == {"P": 1}
    assert workspace.state.last_seq == 2


def test_folder_holds_workspace_helper_cache_broken_toml_and_unreadable(tmp_path, orange_home, monkeypatch):
    import os

    from orange_core.workspace import (
        _workspace_id_cache,
        folder_holds_workspace,
        folder_replaced_by_other,
    )

    a = init_workspace(tmp_path / "proj-a", name="Alpha", git=False)
    b = init_workspace(tmp_path / "proj-b", name="Beta", git=False)
    a_root, a_id = a.root, a.id
    b_root, b_id = b.root, b.id
    a.close()
    b.close()

    # Cache hit: repeated checks on unchanged file only parse TOML once
    _workspace_id_cache.clear()
    loads = 0
    real_load = tomllib.load

    def counting_load(fh):
        nonlocal loads
        loads += 1
        return real_load(fh)

    monkeypatch.setattr(tomllib, "load", counting_load)

    assert folder_holds_workspace(a_root, a_id) is True
    assert folder_replaced_by_other(a_root, a_id) is False
    assert folder_holds_workspace(a_root, b_id) is False
    assert folder_replaced_by_other(a_root, b_id) is True
    assert loads == 1

    # Rewriting orange.toml with another id invalidates the cache and re-reads
    toml_path = a_root / "orange.toml"
    original_toml = toml_path.read_text(encoding="utf-8")
    toml_path.write_text(original_toml.replace(a_id, b_id) + "\n# changed\n", encoding="utf-8")
    assert folder_holds_workspace(a_root, a_id) is False
    assert folder_replaced_by_other(a_root, a_id) is True
    assert folder_holds_workspace(a_root, b_id) is True
    assert loads == 2

    # Broken TOML (mid-edit) still counts as the same project: the one that was there, B, not A again
    toml_path.write_text("[project\nbroken = ", encoding="utf-8")
    assert folder_holds_workspace(a_root, b_id) is True
    assert folder_replaced_by_other(a_root, b_id) is False
    assert folder_holds_workspace(a_root, a_id) is False
    assert loads == 3
    # ... and any project as long as nobody has read an id there; so does TOML without workspace_id
    _workspace_id_cache.clear()
    assert folder_holds_workspace(a_root, a_id) is True
    assert folder_replaced_by_other(a_root, a_id) is False
    assert loads == 4

    toml_path.write_text('schema_version = 1\n[project]\nname = "NoId"\n', encoding="utf-8")
    assert folder_holds_workspace(a_root, a_id) is True
    assert folder_replaced_by_other(a_root, a_id) is False
    assert loads == 5

    # Missing file or directory named orange.toml -> False / False
    toml_path.unlink()
    assert folder_holds_workspace(a_root, a_id) is False
    assert folder_replaced_by_other(a_root, a_id) is False
    toml_path.mkdir()
    assert folder_holds_workspace(a_root, a_id) is False
    assert folder_replaced_by_other(a_root, a_id) is False
    toml_path.rmdir()

    # Restore A, then swap B into A's path -> RegisteredWorkspace.exists reflects identity
    toml_path.write_text(original_toml, encoding="utf-8")
    shutil.move(a_root, tmp_path / "proj-a-old")
    shutil.move(b_root, a_root)
    by_id = {w.id: w for w in list_registered_workspaces()}
    assert by_id[a_id].exists is False
    assert by_id[b_id].exists is False

    # Unreadable folder (chmod 000) -> OSError from stat returns False without raising
    if os.geteuid() != 0:
        os.chmod(a_root, 0)
        try:
            assert folder_holds_workspace(a_root, b_id) is False
            assert folder_replaced_by_other(a_root, b_id) is False
            assert by_id[a_id].exists is False
        finally:
            os.chmod(a_root, 0o755)


def test_stale_workspace_transaction_refuses_and_refresh_ignores_replaced_folder(tmp_path, orange_home):
    a = init_workspace(tmp_path / "swap-a", name="Alpha", git=False)
    b = init_workspace(tmp_path / "swap-b", name="Beta", git=False)
    a_root, a_id = a.root, a.id
    b_root, b_id = b.root, b.id
    b.close()

    # Delete B's lock file so we can verify stale A.transaction() refuses BEFORE touching the lock
    b_lock = b_root / ".orange" / "events" / ".lock"
    b_lock.unlink(missing_ok=True)

    # Swap folders while A is still open
    a_old = tmp_path / "swap-a-old"
    shutil.move(a_root, a_old)
    shutil.move(b_root, a_root)
    assert not (a_root / ".orange" / "events" / ".lock").exists()

    before_b_events = (a_root / ".orange" / "events").glob("*.jsonl")
    before_b_bytes = {p.name: p.read_bytes() for p in before_b_events}

    # transaction() refuses with WorkspaceNotFound(missing=True) BEFORE taking the event-log lock
    with pytest.raises(WorkspaceNotFound) as exc:
        with a.transaction():
            a.commit(point_created("P0001"))
    assert exc.value.details["path"] == str(a_root)
    assert exc.value.details["workspace_id"] == a_id
    assert exc.value.details["missing"] is True
    assert not (a_root / ".orange" / "events" / ".lock").exists()
    after_b_bytes = {p.name: p.read_bytes() for p in (a_root / ".orange" / "events").glob("*.jsonl")}
    assert after_b_bytes == before_b_bytes

    # Commit a point into B at a_root, then stale A.refresh() returns [] and ignores B's events
    b_reopened = open_workspace(a_root, register=False)
    try:
        b_reopened.commit(point_created("P0001"))
        assert b_reopened.id == b_id
        assert b_reopened.state.counters == {"P": 1}
    finally:
        b_reopened.close()

    seq_before = a.state.last_seq
    counters_before = dict(a.state.counters)
    assert a.refresh() == []
    assert a.state.last_seq == seq_before
    assert dict(a.state.counters) == counters_before
    a.close()

    # Merely deleting orange.toml (not replaced by another project) still allows save_config to restore it
    c = init_workspace(tmp_path / "restore-c", name="Charlie", git=False)
    try:
        c.paths.orange_toml.unlink()
        c.save_config(patch_config(c.config, {"explore": {"top_k": 5}}))
        assert c.paths.orange_toml.is_file()
        assert c.config.explore.top_k == 5
    finally:
        c.close()
