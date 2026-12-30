"""Which folder a workspace id means: copies, moves, replaced folders (``orange_core.workspace``) and the way
out for a copy (``orange_core.new_id``)."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from pathlib import Path

import pytest
from orange_core.cache_location import cache_location, move_cache
from orange_core.config import load_project_config
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.new_id import WorkspaceIdListed, give_new_id
from orange_core.points import PointService
from orange_core.workspace import (
    DuplicateWorkspaceId,
    WorkspaceAmbiguous,
    WorkspaceFolderMissing,
    WorkspaceFolderReplaced,
    WorkspaceNotFound,
    folder_holds_workspace,
    init_workspace,
    list_registered_workspaces,
    open_workspace,
    register_workspace,
    resolve_workspace,
)

USER = Actor.user("cli")


def make(path: Path, name: str) -> tuple[Path, str]:
    ws = init_workspace(path, name=name, git=False)
    PointService(ws).add_user_point(f"An idea of {name}", actor=USER)
    ws.close()
    return ws.root, ws.id


def tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


def listed() -> dict[str, str]:
    return {w.id: w.path for w in list_registered_workspaces()}


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path, str]:
    """An original and its copy; only the original is on the list."""
    root, wid = make(tmp_path / "orig", "Orig")
    shutil.copytree(root, tmp_path / "copy")
    return root, (tmp_path / "copy").resolve(), wid


# --- the list keeps an id with one folder ---------------------------------------------------------


def test_a_copy_never_takes_the_place_of_the_original_on_the_list(pair) -> None:
    root, copy, wid = pair
    shutil.rmtree(copy / "papers")  # opening would create it again
    before = tree(copy)
    for attempt in (lambda: open_workspace(copy), lambda: register_workspace(wid, copy, "Orig")):
        with pytest.raises(DuplicateWorkspaceId) as caught:
            attempt()
        assert caught.value.details == {
            "workspace_id": wid,
            "open_path": str(root),
            "requested_path": str(copy),
        }
    assert listed() == {wid: str(root)}
    assert tree(copy) == before, "a refused copy is not touched"
    open_workspace(root).close()  # the original opens as before


def test_the_list_follows_a_moved_folder_also_when_another_project_took_its_place(tmp_path: Path) -> None:
    root, wid = make(tmp_path / "a", "Alpha")
    moved = tmp_path / "moved"
    shutil.move(root, moved)
    open_workspace(moved).close()
    assert listed() == {wid: str(moved.resolve())}

    again = tmp_path / "again"
    shutil.move(moved, again)
    _, other = make(moved, "Beta")
    open_workspace(again).close()
    assert listed() == {wid: str(again.resolve()), other: str(moved.resolve())}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions")
def test_a_listed_folder_that_cannot_be_read_keeps_its_id(pair) -> None:
    root, copy, wid = pair
    root.chmod(0)
    try:
        assert not folder_holds_workspace(root, wid)
        with pytest.raises(DuplicateWorkspaceId):  # nobody can tell that it was moved
            open_workspace(copy)
    finally:
        root.chmod(0o755)
    assert listed() == {wid: str(root)}


def test_one_folder_under_two_spellings_is_not_a_copy(tmp_path: Path) -> None:
    root, wid = make(tmp_path / "Proj", "Proj")
    other = root.parent / "pROJ"
    if not other.exists():
        pytest.skip("this file system tells upper and lower case apart")
    ws = open_workspace(other)
    ws.close()
    assert list(listed()) == [wid]
    move_cache(root, wid, "home")
    assert cache_location(other, wid).kind == "home"


def test_a_broken_orange_toml_keeps_the_identity_it_had(tmp_path: Path) -> None:
    """Project A was replaced by B in its folder; a hand edit breaks B's file: A does not come back to life."""
    root, wid = make(tmp_path / "b", "Beta")
    assert folder_holds_workspace(root, wid)
    text = (root / "orange.toml").read_text()
    (root / "orange.toml").write_text(text + "\n[broken")
    assert folder_holds_workspace(root, wid)
    assert not folder_holds_workspace(root, str(uuid.uuid4()))


# --- names on the command line --------------------------------------------------------------------


def test_a_named_project_is_never_the_one_that_took_its_folder(tmp_path: Path) -> None:
    root, wid = make(tmp_path / "a", "Alpha")
    other_root, other = make(tmp_path / "b", "Beta")
    for name in (wid, "Alpha", wid[:8]):
        assert resolve_workspace(name) == root
    shutil.move(root, tmp_path / "a-moved")
    for name in (wid, "Alpha", wid[:8]):
        with pytest.raises(WorkspaceFolderMissing) as gone:
            resolve_workspace(name)
        assert gone.value.details == {"workspace_id": wid, "name": "Alpha", "path": str(root)}
    shutil.move(other_root, root)
    for name in (wid, "Alpha", wid[:8]):
        with pytest.raises(WorkspaceFolderReplaced) as taken:
            resolve_workspace(name)
        assert taken.value.details["path"] == str(root) and taken.value.details["other_name"] == "Beta"
    assert resolve_workspace(str(root)) == root  # a folder means what is in it
    open_workspace(root).close()
    assert resolve_workspace(other) == root


def test_an_ambiguous_name_is_not_a_guess(tmp_path: Path) -> None:
    make(tmp_path / "one", "Same")
    make(tmp_path / "two", "Same")
    with pytest.raises(WorkspaceAmbiguous) as caught:
        resolve_workspace("Same")
    assert str(tmp_path.resolve() / "one") in caught.value.details["candidates"]
    with pytest.raises(WorkspaceNotFound):
        resolve_workspace("Nobody")


# --- an id of its own -----------------------------------------------------------------------------


def test_new_id_makes_the_copy_a_project_of_its_own(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    jobs = JobService(ws)
    active = jobs.create("explore", {}, actor=USER)
    jobs.set_state(active.id, "running", actor=USER)
    ws.close()
    root, wid = ws.root, ws.id
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    before = tree(root)

    result = give_new_id(copy)

    assert result.from_workspace_id == wid and result.workspace_id != wid
    assert result.jobs_marked == [active.id]
    assert tree(root) == before, "the original is not touched"
    assert listed() == {wid: str(root), result.workspace_id: str(copy.resolve())}
    with caplog.at_level(logging.WARNING):
        own = open_workspace(copy)
    assert "copied workspace?" not in caplog.text
    try:
        assert own.id == result.workspace_id == own.state.workspace.workspace_id
        job = JobService(own).get(active.id)
        assert str(job.state) == "failed" and job.reason == "jobs.needs_restart"
        last = list(own.events.iter_events())[-1]
        assert last.type == "workspace.id_changed" and last.data["from_workspace_id"] == wid
    finally:
        own.close()


def test_new_id_is_refused_for_the_folder_on_the_list(pair) -> None:
    root, _, wid = pair
    before = (root / "orange.toml").read_bytes()
    with pytest.raises(WorkspaceIdListed) as caught:
        give_new_id(root)
    assert caught.value.details == {"workspace_id": wid, "path": str(root)}
    assert (root / "orange.toml").read_bytes() == before
    with pytest.raises(WorkspaceNotFound):
        give_new_id(root.parent)


def test_new_id_leaves_the_relocated_cache_with_an_original_that_is_not_there(pair, tmp_path: Path) -> None:
    root, copy, wid = pair
    move_cache(root, wid, "home")
    away = tmp_path / "drive-unplugged"
    shutil.move(root, away)
    result = give_new_id(copy)
    assert cache_location(copy, result.workspace_id).kind == "workspace"
    shutil.move(away, root)  # the drive is back
    assert cache_location(root, wid).kind == "home"
    ws = open_workspace(root)
    try:
        assert ws.id == wid and ws.paths.cache_relocated and len(ws.state.points.points) == 1
    finally:
        ws.close()


def test_an_interrupted_new_id_can_be_repeated(pair, monkeypatch: pytest.MonkeyPatch) -> None:
    root, copy, wid = pair

    def fail(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr("orange_core.new_id.set_project_workspace_id", fail)
        with pytest.raises(OSError, match="disk full"):
            give_new_id(copy)
    assert load_project_config(copy / "orange.toml").project.workspace_id == wid
    assert listed() == {wid: str(root)}
    with pytest.raises(DuplicateWorkspaceId):
        open_workspace(copy)
    assert give_new_id(copy).workspace_id in listed()
