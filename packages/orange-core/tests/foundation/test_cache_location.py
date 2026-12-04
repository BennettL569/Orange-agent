"""Relocatable ``.orange-cache`` (``orange_core.cache_location``, plan §5.1 / §7)."""

from __future__ import annotations

import json
import shutil

import pytest
from orange_core.cache_location import (
    MARKER_NAME,
    STALE_DIR_NAME,
    CacheAlreadyThere,
    CacheInUse,
    cache_location,
    move_cache,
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
