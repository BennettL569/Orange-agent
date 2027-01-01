"""Relocatable ``.orange-cache`` (``orange_core.cache_location``, plan §5.1 / §7)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from orange_core.cache_location import (
    MARKER_NAME,
    STALE_DIR_NAME,
    CacheAlreadyThere,
    CacheInUse,
    cache_location,
    move_cache,
    other_chats,
    resolve_cache_dir,
    workspace_paths_for,
)
from orange_core.events import Actor
from orange_core.paths import home_paths
from orange_core.points import PointService
from orange_core.workspace import init_workspace, open_workspace

USER = Actor.user("cli")


@pytest.fixture
def closed_ws(tmp_path, orange_home):
    ws = init_workspace(tmp_path / "ws", name="Cache", git=False)
    PointService(ws).add_user_point("An idea about caching", actor=USER)
    ws.close()
    return ws.root, ws.id


def test_move_to_home_and_back(closed_ws):
    root, wid = closed_ws
    assert cache_location(root, wid).kind == "workspace"
    result = move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    assert result.location == "home" and result.moved_to == home and result.files > 0
    assert not (root / ".orange-cache").exists()
    assert (home / "state.db").is_file()
    marker = json.loads((home / MARKER_NAME).read_text())
    assert marker["workspace_id"] == wid and marker["workspace_root"] == str(root)
    assert (home.stat().st_mode & 0o777) == 0o700

    ws = open_workspace(root, register=False)
    try:
        assert ws.paths.cache_relocated and ws.paths.state_db == home / "state.db"
        assert len(ws.state.points.points) == 1
        assert not (root / ".orange-cache").exists()  # nothing written into the workspace folder
    finally:
        ws.close()
    assert workspace_paths_for(root).cache_dir == home

    with pytest.raises(CacheAlreadyThere):
        move_cache(root, wid, "home")
    back = move_cache(root, wid, "workspace")
    assert back.location == "workspace"
    assert (root / ".orange-cache" / "state.db").is_file()
    assert not home.exists()
    assert resolve_cache_dir(root, wid) is None


def test_copy_with_same_id_does_not_share_the_cache(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    # the original still holds the workspace: the copy uses its own .orange-cache
    assert resolve_cache_dir(copy, wid) is None
    with pytest.raises(CacheInUse):
        move_cache(copy, wid, "home")


def test_moved_workspace_adopts_its_cache(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    moved = tmp_path / "renamed-drive" / "ws"
    moved.parent.mkdir()
    shutil.move(str(root), str(moved))
    home = home_paths().workspace_cache(wid)
    assert resolve_cache_dir(moved, wid) == home
    assert json.loads((home / MARKER_NAME).read_text())["workspace_root"] == str(moved.resolve())


def test_stale_target_is_kept_inside_the_new_cache(closed_ws):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    stale = root / ".orange-cache"
    stale.mkdir()
    (stale / "note.txt").write_text("made by an older Orange", encoding="utf-8")
    move_cache(root, wid, "workspace")
    kept = list((root / ".orange-cache" / STALE_DIR_NAME).iterdir())
    assert len(kept) == 1 and (kept[0] / "note.txt").read_text(encoding="utf-8") == "made by an older Orange"
    assert (root / ".orange-cache" / "state.db").is_file()


def test_unreadable_marker_means_not_relocated(closed_ws):
    root, wid = closed_ws
    home = home_paths().workspace_cache(wid)
    home.mkdir(parents=True)
    (home / MARKER_NAME).write_text("{not json", encoding="utf-8")
    assert resolve_cache_dir(root, wid) is None
    assert resolve_cache_dir(root, None) is None


@pytest.mark.parametrize("content", ["{not json", "5", "[5]", '{"workspace_root": 5, "taken_from": [5]}'])
def test_damaged_files_do_not_stop_the_search_for_chats(closed_ws, content):
    root, wid = closed_ws
    home = home_paths().workspace_cache(wid)
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "conversations.sqlite").write_bytes(b"cannot be read")
    (home / MARKER_NAME).write_text(content)
    assert [(c.path, c.used_by) for c in other_chats(root, wid)] == [(home, None)]
    (home.parent / f".{wid}.taken.json").write_text(content)
    assert [(c.path, c.used_by) for c in other_chats(root, wid)] == [(home, None)]
    (home.parent / f".{wid}.taken.json").write_text(json.dumps([5, str(root.parent / "gone")]))
    assert [(c.path, c.used_by) for c in other_chats(root, wid)] == [(home, None)]


def test_a_place_reached_by_two_ways_is_named_once(closed_ws):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    move_cache(root, wid, "workspace")  # the folder is noted as one that took its cache out of Orange home
    unreadable = root / ".orange-cache" / STALE_DIR_NAME / "old" / "sessions"
    unreadable.mkdir(parents=True)
    (unreadable / "conversations.sqlite").write_bytes(b"cannot be read")
    assert [c.path for c in other_chats(root, wid)] == [unreadable.parent]


def test_an_id_edited_by_hand_has_no_other_chats(closed_ws):
    root, _ = closed_ws
    assert other_chats(root, "my-project") == []


def test_adopt_records_taken_from_and_move_cache_clears_it(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    marker = json.loads((home / MARKER_NAME).read_text())
    assert "taken_from" not in marker

    moved = (tmp_path / "moved").resolve()
    shutil.move(str(root), str(moved))
    assert resolve_cache_dir(moved, wid) == home
    adopted = json.loads((home / MARKER_NAME).read_text())
    assert adopted["workspace_root"] == str(moved)
    assert adopted["taken_from"] == str(root)

    move_cache(moved, wid, "workspace")
    move_cache(moved, wid, "home")
    fresh = json.loads((home / MARKER_NAME).read_text())
    assert fresh["workspace_root"] == str(moved)
    assert "taken_from" not in fresh


def test_taken_from_reclaims_cache_unless_recorded_is_listed_and_holds_id(closed_ws, tmp_path):
    from orange_core.workspace import register_workspace, unregister_workspace

    root, wid = closed_ws
    move_cache(root, wid, "home")
    copy = Path(shutil.copytree(root, tmp_path / "copy")).resolve()
    home = home_paths().workspace_cache(wid)

    # original's drive goes away; copy opens, takes the cache over, and gets listed
    away = tmp_path / "away"
    shutil.move(str(root), str(away))
    assert resolve_cache_dir(copy, wid) == home
    register_workspace(wid, copy, "Cache")
    marker = json.loads((home / MARKER_NAME).read_text())
    assert marker["workspace_root"] == str(copy) and marker["taken_from"] == str(root)

    # drive comes back while copy still holds the id and is on the list: original does NOT take it back
    shutil.move(str(away), str(root))
    assert resolve_cache_dir(root, wid) is None
    assert resolve_cache_dir(root, wid, adopt=False) is None

    # once copy is taken off the list, original takes the cache back (recording copy in taken_from)
    unregister_workspace(wid)
    assert resolve_cache_dir(root, wid, adopt=False) == home
    assert json.loads((home / MARKER_NAME).read_text())["workspace_root"] == str(copy)
    assert resolve_cache_dir(root, wid, adopt=True) == home
    reclaimed = json.loads((home / MARKER_NAME).read_text())
    assert reclaimed["workspace_root"] == str(root) and reclaimed["taken_from"] == str(copy)


def test_listed_copy_with_own_cache_does_not_adopt_deleted_originals_cache(closed_ws, tmp_path):
    from orange_core.workspace import unregister_workspace

    root, wid = closed_ws
    move_cache(root, wid, "home")
    copy = Path(shutil.copytree(root, tmp_path / "copy")).resolve()
    unregister_workspace(wid)

    # copy opens while original still exists -> gets its own .orange-cache and is listed
    ws_copy = open_workspace(copy)
    try:
        assert not ws_copy.paths.cache_relocated
        assert (copy / ".orange-cache").is_dir()
    finally:
        ws_copy.close()

    # original is deleted -> copy must keep its own .orange-cache, not adopt original's home cache
    shutil.rmtree(root)
    assert resolve_cache_dir(copy, wid) is None
    assert cache_location(copy, wid).kind == "workspace"


@pytest.mark.skipif(
    __import__("os").name == "nt" or __import__("os").geteuid() == 0, reason="needs file permissions"
)
def test_resolve_cache_dir_never_raises_when_registry_unreadable(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    copy = Path(shutil.copytree(root, tmp_path / "copy")).resolve()
    away = tmp_path / "away"
    shutil.move(str(root), str(away))
    home = home_paths().workspace_cache(wid)
    assert resolve_cache_dir(copy, wid) == home
    shutil.move(str(away), str(root))

    reg = home_paths().workspaces_json
    reg.chmod(0)
    try:
        # unreadable list counts as "not listed": never raises, original can take cache back
        assert resolve_cache_dir(root, wid, adopt=False) == home
    finally:
        reg.chmod(0o600)
