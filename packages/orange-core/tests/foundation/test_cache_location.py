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
    _copy_tree,
    cache_location,
    move_cache,
    resolve_cache_dir,
    workspace_paths_for,
)
from orange_core.events import Actor
from orange_core.paths import home_paths
from orange_core.points import PointService
from orange_core.workspace import init_workspace, open_workspace, unregister_workspace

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


def test_adopt_records_taken_from_and_move_cache_clears_it(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    marker = json.loads((home / MARKER_NAME).read_text())
    assert "taken_from" not in marker

    # moved on its drive: the same folder, there is no other one
    renamed = root.rename(tmp_path / "renamed").resolve()
    assert resolve_cache_dir(renamed, wid) == home
    adopted = json.loads((home / MARKER_NAME).read_text())
    assert adopted["workspace_root"] == str(renamed) and adopted["folder_key"] == marker["folder_key"]
    assert "taken_from" not in adopted

    # moved to another drive: it could be a copy of a folder that is not connected
    moved = Path(shutil.copytree(renamed, tmp_path / "moved")).resolve()
    shutil.rmtree(renamed)
    assert resolve_cache_dir(moved, wid) == home
    adopted = json.loads((home / MARKER_NAME).read_text())
    assert adopted["workspace_root"] == str(moved)
    assert adopted["taken_from"] == [{"workspace_root": str(renamed), "folder_key": marker["folder_key"]}]

    # so it stays in Orange home for that folder. As long as that one does not use it, this one can move again
    for _ in range(2):
        back = move_cache(moved, wid, "workspace")
        assert back.kept_for == str(renamed) and (home / "state.db").is_file()
        assert resolve_cache_dir(moved, wid) is None
        again = move_cache(moved, wid, "home")
        assert again.kept_for is None and not (moved / ".orange-cache").exists()
        assert not (home / STALE_DIR_NAME).exists()
        moved_again = json.loads((home / MARKER_NAME).read_text())
        assert moved_again | {"moved_at": ""} == adopted | {"moved_at": ""}

    # nobody needs it, says the user
    move_cache(moved, wid, "workspace")
    shutil.rmtree(home)
    assert move_cache(moved, wid, "home").kept_for is None
    fresh = json.loads((home / MARKER_NAME).read_text())
    assert fresh["workspace_root"] == str(moved)
    assert "taken_from" not in fresh


@pytest.mark.parametrize("open_since", [True, False])
def test_the_cache_does_not_replace_one_that_another_folder_used_meanwhile(closed_ws, tmp_path, open_since):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    moved = Path(shutil.copytree(root, tmp_path / "moved")).resolve()
    away = root.rename(tmp_path / "away")  # its drive is not connected
    open_workspace(moved).close()
    if open_since:  # another process has it open and does not look at the marker again
        away.rename(root)
    assert move_cache(moved, wid, "workspace").kept_for == str(root)
    if not open_since:
        unregister_workspace(wid)
        away.rename(root)
        open_workspace(root).close()
    (home / "sessions").mkdir(exist_ok=True)
    (home / "sessions" / "chat").write_text("new")
    with pytest.raises(CacheInUse) as caught:
        move_cache(moved, wid, "home")
    assert caught.value.details == {"path": str(home), "workspace_root": str(root)}


def test_a_backup_without_chats_stays_where_cache_move_back_put_its_cache(closed_ws, tmp_path):
    root, wid = closed_ws
    backup = Path(shutil.copytree(root, tmp_path / "backup"))
    move_cache(root, wid, "home")
    shutil.rmtree(root)
    backup.rename(root)
    open_workspace(root).close()
    assert cache_location(root, wid).kind == "home"
    assert move_cache(root, wid, "workspace").kept_for == str(root)
    open_workspace(root).close()
    assert cache_location(root, wid).kind == "workspace"
    move_cache(root, wid, "home")


def test_a_chat_that_is_saved_while_the_cache_is_replaced_is_not_deleted(closed_ws, tmp_path, monkeypatch):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    moved = Path(shutil.copytree(root, tmp_path / "moved")).resolve()
    root.rename(tmp_path / "away")
    open_workspace(moved).close()
    move_cache(moved, wid, "workspace")

    def copy_and_save(src, dst):  # another process has the cache in Orange home open
        done = _copy_tree(src, dst)
        (home / "late-chat").write_text("new")
        return done

    monkeypatch.setattr("orange_core.cache_location._copy_tree", copy_and_save)
    move_cache(moved, wid, "home")
    assert [p.read_text() for p in (home / "stale").rglob("late-chat")] == ["new"]


def test_a_marker_of_an_older_orange_gets_the_key_at_the_next_opening(closed_ws):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    marker = home_paths().workspace_cache(wid) / MARKER_NAME
    now = json.loads(marker.read_text())
    marker.write_text(json.dumps({"workspace_id": wid, "workspace_root": str(root), "moved_at": now["moved_at"]}))
    assert resolve_cache_dir(root, wid, adopt=False) == marker.parent
    assert "folder_key" not in json.loads(marker.read_text())
    assert resolve_cache_dir(root, wid) == marker.parent
    assert json.loads(marker.read_text())["folder_key"] == now["folder_key"]


def test_only_opening_leaves_a_note_in_the_folder(closed_ws):
    root, wid = closed_ws
    open_workspace(root).close()
    note = root / ".orange-cache" / MARKER_NAME
    (home,) = json.loads(note.read_text())["used_by"].values()
    note.unlink()
    assert cache_location(root, wid).kind == "workspace" and not note.exists()
    open_workspace(root).close()
    assert json.loads(note.read_text())["older_use"] is True  # the cache was there before the note
    assert list(json.loads(note.read_text())["used_by"].values()) == [home]


def test_the_note_does_not_open_orange_home_to_others(tmp_path, monkeypatch):
    home = tmp_path / "new" / "home"
    monkeypatch.setenv("ORANGE_HOME", str(home))
    init_workspace(tmp_path / "ws", name="First", git=False).close()
    assert (tmp_path / "ws" / ".orange-cache" / MARKER_NAME).is_file()
    assert [p.stat().st_mode & 0o777 for p in (home, home / "workspaces")] == [0o700, 0o700]


def test_a_kept_copy_does_not_push_the_cache_of_the_original_aside(closed_ws, tmp_path):
    root, wid = closed_ws
    move_cache(root, wid, "home")
    home = home_paths().workspace_cache(wid)
    (home / "sessions").mkdir(exist_ok=True)
    (home / "sessions" / "chat").write_text("of the original")
    copy = Path(shutil.copytree(root, tmp_path / "copy")).resolve()
    unregister_workspace(wid)
    open_workspace(copy).close()
    away = root.rename(tmp_path / "away")  # its drive is not connected
    with pytest.raises(CacheInUse) as caught:
        move_cache(copy, wid, "home")
    assert caught.value.details == {"path": str(home), "workspace_root": str(root)}
    assert (copy / ".orange-cache" / "state.db").is_file()
    away.rename(root)
    unregister_workspace(wid)
    ws = open_workspace(root)
    ws.close()
    assert (ws.paths.cache_dir / "sessions" / "chat").read_text() == "of the original"

    # the message names two ways: an id of its own for one of them, or to delete what nobody needs
    shutil.rmtree(home)
    assert move_cache(copy, wid, "home").moved_to == home


def test_taken_from_reclaims_cache_unless_recorded_is_listed_and_holds_id(closed_ws, tmp_path):
    from orange_core.workspace import register_workspace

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
    assert marker["workspace_root"] == str(copy)
    assert [u["workspace_root"] for u in marker["taken_from"]] == [str(root)]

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
    assert reclaimed["workspace_root"] == str(root)
    assert [u["workspace_root"] for u in reclaimed["taken_from"]] == [str(copy)]


def test_listed_copy_with_own_cache_does_not_adopt_deleted_originals_cache(closed_ws, tmp_path):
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
