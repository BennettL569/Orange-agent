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
from orange_core.config import ConfigError, ConfigUnreadable, load_app_config, load_project_config
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.new_id import WorkspaceIdListed, WorkspaceNewIdFailed, give_new_id
from orange_core.points import PointService
from orange_core.questions import QuestionService
from orange_core.workspace import (
    DuplicateWorkspaceId,
    Workspace,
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
    unregister_workspace,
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


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions")
@pytest.mark.parametrize("trouble", ["unreadable", "broken"])
def test_a_copy_does_not_take_the_relocated_cache_of_an_original_that_cannot_be_read(
    pair, trouble: str
) -> None:
    root, copy, wid = pair
    move_cache(root, wid, "home")
    toml = root / "orange.toml"
    text = toml.read_text()
    if trouble == "unreadable":
        root.chmod(0)
    else:
        toml.write_text(text + "\n[broken")
    try:
        assert cache_location(copy, wid).kind == "workspace"
        open_workspace(copy, register=False).close()
    finally:
        root.chmod(0o755)
        toml.write_text(text)
    assert cache_location(root, wid).kind == "home"


def test_looking_at_a_copy_leaves_the_cache_with_an_original_that_is_not_there(pair, tmp_path: Path) -> None:
    root, copy, wid = pair
    move_cache(root, wid, "home")
    away = tmp_path / "drive-unplugged"
    shutil.move(root, away)
    cache_location(copy, wid)  # orange doctor
    Workspace(copy, load_project_config(copy / "orange.toml"), read_only=True).close()  # orange export
    shutil.move(away, root)
    assert cache_location(root, wid).kind == "home"


@pytest.mark.parametrize("line", ["", 'workspace_id = "  "'])
def test_a_project_without_an_id_gets_none_by_chance(tmp_path: Path, line: str) -> None:
    root, wid = make(tmp_path / "a", "Alpha")
    toml = root / "orange.toml"
    toml.write_text(toml.read_text().replace(f'workspace_id = "{wid}"', line))
    before = tree(root)
    with pytest.raises(ConfigError) as caught:
        open_workspace(root)
    assert "workspace_id" in str(caught.value.details)
    assert listed() == {wid: str(root)} and tree(root) == before


def test_a_folder_is_never_listed_under_an_id_it_does_not_have(tmp_path: Path) -> None:
    root, wid = make(tmp_path / "a", "Alpha")
    other = str(uuid.uuid4())
    with pytest.raises(WorkspaceNotFound):
        register_workspace(other, root, "Beta")
    assert listed() == {wid: str(root)}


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


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_renamed_project_is_found_by_its_new_name(tmp_path: Path, by_hand: bool) -> None:
    root, _ = make(tmp_path / "one", "Same")
    other, _ = make(tmp_path / "two", "Same")
    ws = open_workspace(root)  # as in the server: open all the time
    try:
        if by_hand:
            toml = root / "orange.toml"
            toml.write_text(toml.read_text().replace('"Same"', '"New"'))
            ws.reload_config()
        else:
            config = ws.config.model_copy(deep=True)
            config.project.name = "New"
            ws.save_config(config, actor=USER)
        assert resolve_workspace("New") == root and resolve_workspace("Same") == other
    finally:
        ws.close()


# --- an id of its own -----------------------------------------------------------------------------


def test_new_id_makes_the_copy_a_project_of_its_own(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    jobs = JobService(ws)
    active = jobs.create("explore", {}, actor=USER)
    jobs.set_state(active.id, "running", actor=USER)
    questions = QuestionService(ws)
    asked = [
        questions.ask(text, "The direction is broad.", category="scope", job_id=job_id, asked_by="explorer")
        for text, job_id in (("Which part?", active.id), ("Which venue?", None))
    ]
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
        assert [q.id for q in QuestionService(own).list()] == [asked[1].id], "nothing waits for the other answer"
        last = list(own.events.iter_events())[-1]
        assert last.type == "workspace.id_changed" and last.data["from_workspace_id"] == wid
    finally:
        own.close()


def test_new_id_is_refused_for_the_folder_on_the_list(pair) -> None:
    root, _, wid = pair
    move_cache(root, wid, "home")
    shutil.rmtree(root / "papers")
    before = tree(root)
    with pytest.raises(WorkspaceIdListed) as caught:
        give_new_id(root)
    assert caught.value.details == {"workspace_id": wid, "path": str(root)}
    assert tree(root) == before, "nothing is created in it: no cache, no folders"
    with pytest.raises(WorkspaceNotFound):
        give_new_id(root.parent)


def test_a_copy_opened_while_it_gets_its_new_id_is_listed_once(
    pair, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original is off the list, so that the server may open the copy, at the worst moments."""
    _, copy, wid = pair
    unregister_workspace(wid)
    shutil.copytree(copy, tmp_path / "copy2")

    def opened_before_the_check(*args: object, **kwargs: object) -> Workspace:
        ws = open_workspace(*args, **kwargs)  # type: ignore[arg-type]
        register_workspace(wid, copy, "Orig")  # another process: the copy is the project now
        return ws

    with monkeypatch.context() as m:
        m.setattr("orange_core.new_id.open_workspace", opened_before_the_check)
        with pytest.raises(WorkspaceIdListed):
            give_new_id(copy)
    own = open_workspace(copy)
    own.close()
    assert own.id == wid == own.state.workspace.workspace_id and listed() == {wid: str(copy)}

    copy2 = (tmp_path / "copy2").resolve()
    unregister_workspace(wid)
    server = open_workspace(copy2, register=False)  # opened with the old id, not listed yet
    try:
        new = give_new_id(copy2).workspace_id
        with pytest.raises(WorkspaceNotFound):
            register_workspace(server.id, server.root, server.name)
        with pytest.raises(WorkspaceNotFound):
            PointService(server).add_user_point("with the old id", actor=USER)
    finally:
        server.close()
    assert listed() == {new: str(copy2)}


def test_an_interrupted_new_id_can_be_repeated(pair, monkeypatch: pytest.MonkeyPatch) -> None:
    root, copy, wid = pair

    def fail(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr("orange_core.new_id.set_project_workspace_id", fail)
        with pytest.raises(WorkspaceNewIdFailed, match="disk full"):
            give_new_id(copy)
    assert load_project_config(copy / "orange.toml").project.workspace_id == wid
    assert listed() == {wid: str(root)}
    with pytest.raises(DuplicateWorkspaceId):
        open_workspace(copy)
    assert give_new_id(copy).workspace_id in listed()


def test_a_new_id_stands_when_only_the_list_cannot_be_written(
    pair, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    root, copy, wid = pair

    def fail(*_: object) -> None:
        raise OSError("read-only home")

    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr("orange_core.workspace._write_registry", fail)
        new = give_new_id(copy).workspace_id
    assert load_project_config(copy / "orange.toml").project.workspace_id == new != wid
    assert listed() == {wid: str(root)} and "read-only home" in caplog.text
    open_workspace(copy).close()  # the next opening lists it
    assert listed() == {wid: str(root), new: str(copy)}


# --- another copy in the place of an open folder ----------------------------------------------------


def test_an_open_workspace_follows_the_copy_that_is_put_in_its_place(tmp_path: Path) -> None:
    folder, _ = make(tmp_path / "a", "Alpha")
    other = Path(shutil.copytree(folder, tmp_path / "b")).resolve()
    with_b = open_workspace(other, register=False)
    PointService(with_b).add_user_point("Idea B", actor=USER)
    with_b.close()
    toml = other / "orange.toml"
    toml.write_text(toml.read_text().replace('"Alpha"', '"Beta"'), encoding="utf-8")

    ws = open_workspace(folder)
    try:
        PointService(ws).add_user_point("Idea A", actor=USER)
        shutil.move(folder, tmp_path / "away")
        shutil.move(other, folder)
        ws.refresh()
        assert ws.name == "Beta"
        assert [p.title for p in PointService(ws).list()] == ["An idea of Alpha", "Idea B"]
    finally:
        ws.close()


# --- folders and files that cannot be read or written -----------------------------------------------


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions")
def test_what_cannot_be_read_is_named(tmp_path: Path) -> None:
    root, _ = make(tmp_path / "proj", "Proj")
    toml = root / "orange.toml"
    settings = tmp_path / "config.toml"  # must not pass for a missing one, which means the defaults
    settings.write_text("", encoding="utf-8")
    for locked, named, attempts in (
        (toml, toml, [lambda: open_workspace(root)]),
        (root, toml, [lambda: open_workspace(root), lambda: resolve_workspace(str(root))]),
        (settings, settings, [lambda: load_app_config(settings)]),
    ):
        mode = locked.stat().st_mode
        locked.chmod(0)
        try:
            for attempt in attempts:
                with pytest.raises(ConfigUnreadable) as caught:
                    attempt()
                assert caught.value.details == {"path": str(named), "error": "Permission denied"}
        finally:
            locked.chmod(mode)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions")
def test_new_id_of_a_copy_that_cannot_be_written(pair) -> None:
    _, copy, wid = pair
    modes = {p: p.stat().st_mode for p in [copy, *copy.rglob("*")]}
    before = tree(copy)
    for path, mode in modes.items():
        path.chmod(mode & 0o555)
    try:
        with pytest.raises(WorkspaceNewIdFailed) as caught:
            give_new_id(copy)
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
    assert caught.value.details == {"path": str(copy), "error": "Permission denied"}
    assert tree(copy) == before and load_project_config(copy / "orange.toml").project.workspace_id == wid
