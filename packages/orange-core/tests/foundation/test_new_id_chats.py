"""Whose chats are whose when a project with its cache in Orange home was copied (``orange cache move``, then
``orange workspace new-id``, a drive that is away, a deleted original)."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from orange_core import cache_location, new_id
from orange_core.cache_location import MARKER_NAME, move_cache
from orange_core.config import load_project_config
from orange_core.events import Actor, EventStore
from orange_core.explore.jobs import JobService
from orange_core.new_id import WorkspaceNewIdFailed, give_new_id
from orange_core.paths import home_paths
from orange_core.workspace import (
    init_workspace,
    list_registered_workspaces,
    open_workspace,
    unregister_workspace,
)

ATTACHMENT = Path("sessions", "attachments", "C0001", "notes.txt")


def use(folder: Path, text: str | None = None) -> tuple[list[str], Path]:
    """Open the project as Orange does, add a chat there, and return its chats and its cache folder."""
    ws = open_workspace(folder)
    cache = ws.paths.cache_dir
    ws.close()
    (cache / "sessions").mkdir(exist_ok=True)
    with closing(sqlite3.connect(cache / "sessions" / "conversations.sqlite")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS chats (text TEXT)")
        if text is not None:
            db.execute("INSERT INTO chats VALUES (?)", (text,))
        db.commit()
        return [row[0] for row in db.execute("SELECT text FROM chats ORDER BY rowid")], cache


def chats(folder: Path) -> list[str]:
    return use(folder)[0]


@contextmanager
def away(folder: Path) -> Iterator[None]:
    """The drive with ``folder`` is not connected."""
    elsewhere = folder.with_name("unplugged")
    folder.rename(elsewhere)
    try:
        yield
    finally:
        elsewhere.rename(folder)


def move(folder: Path, target: Path, *, drive: str = "same drive") -> Path:
    """Moving to another drive is a copy, and the old folder is deleted."""
    if drive == "same drive":
        return folder.rename(target).resolve()
    shutil.copytree(folder, target)
    shutil.rmtree(folder)
    return target.resolve()


@contextmanager
def another_computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """It uses the same folder, with an Orange home of its own."""
    with monkeypatch.context() as m:
        m.setenv("ORANGE_HOME", str(tmp_path / "other-computer"))
        yield


def home_caches() -> dict[str, dict[str, str]]:
    """The cache folders in Orange home and their markers."""
    found = {}
    for folder in home_paths().workspace_caches.iterdir():
        if folder.is_dir():
            found[folder.name] = json.loads((folder / MARKER_NAME).read_text())
            del found[folder.name]["moved_at"], found[folder.name]["folder_key"]
    return found


@pytest.fixture
def original(tmp_path: Path) -> tuple[Path, str]:
    """A project with one chat, whose cache is in Orange home."""
    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    ws.close()
    move_cache(ws.root, ws.id, "home")
    _, cache = use(ws.root, "original")
    (cache / ATTACHMENT).parent.mkdir(parents=True)
    (cache / ATTACHMENT).write_text("attached")
    return ws.root, ws.id


@pytest.fixture
def copy(original: tuple[Path, str], tmp_path: Path) -> Path:
    return Path(shutil.copytree(original[0], tmp_path / "copy")).resolve()


@pytest.fixture
def shared(original: tuple[Path, str], copy: Path) -> tuple[Path, str]:
    """The copy was opened while the original was away: it took the cache over and is on the list."""
    with away(original[0]):
        assert use(copy, "in the copy")[0] == ["original", "in the copy"]
    return original


# --- one folder used the cache ------------------------------------------------------------------------


@pytest.mark.parametrize("copy_used_first", [True, False])
def test_the_original_takes_its_chats_along_when_the_copy_keeps_the_id(
    original: tuple[Path, str], copy: Path, copy_used_first: bool
) -> None:
    root, old = original
    unregister_workspace(old)
    if copy_used_first:
        assert use(copy, "in the copy") == (["in the copy"], copy / ".orange-cache")
    result = give_new_id(root)
    assert result.chats_copied_from is None
    assert home_caches() == {
        result.workspace_id: {"workspace_id": result.workspace_id, "workspace_root": str(root)}
    }
    assert chats(copy) == (["in the copy"] if copy_used_first else [])
    kept, cache = use(root)
    assert kept == ["original"] and (cache / ATTACHMENT).read_text() == "attached"
    assert not (root / ".orange-cache").exists()


def test_a_moved_project_still_takes_its_cache_along(original: tuple[Path, str], tmp_path: Path) -> None:
    root, wid = original
    moved = root.rename(tmp_path / "moved").resolve()
    assert use(moved, "after the move") == (["original", "after the move"], home_paths().workspace_cache(wid))
    assert not (moved / ".orange-cache").exists()


def test_a_kept_copy_keeps_its_chats_when_the_original_is_deleted(
    original: tuple[Path, str], copy: Path
) -> None:
    root, wid = original
    unregister_workspace(wid)
    use(copy, "in the copy")
    shutil.rmtree(root)
    assert chats(copy) == ["in the copy"]


def test_a_kept_copy_keeps_its_chats_when_it_is_renamed_after_that(
    original: tuple[Path, str], copy: Path, tmp_path: Path
) -> None:
    """The list has it at the old place: what counts is the cache of its own."""
    root, wid = original
    unregister_workspace(wid)
    use(copy, "in the copy")
    shutil.rmtree(root)
    renamed = copy.rename(tmp_path / "renamed")
    assert chats(renamed) == ["in the copy"]
    unregister_workspace(wid)
    assert chats(renamed) == ["in the copy"]


@pytest.mark.parametrize("listed", ["the original again", "nothing"])
@pytest.mark.parametrize("drive", ["same drive", "another drive"])
def test_a_kept_copy_keeps_its_chats_whatever_is_on_the_list(
    original: tuple[Path, str], copy: Path, tmp_path: Path, listed: str, drive: str
) -> None:
    root, wid = original
    unregister_workspace(wid)
    use(copy, "in the copy")
    unregister_workspace(wid)
    if listed == "the original again":
        assert chats(root) == ["original"]
    shutil.rmtree(root)
    kept = move(copy, tmp_path / "kept", drive=drive)
    assert use(kept) == (["in the copy"], kept / ".orange-cache")


@pytest.mark.parametrize("case", ["another drive", "marker of an older Orange", "backup", "off the list"])
def test_a_cache_in_the_folder_that_is_not_a_kept_copys_is_no_reason_to_lose_the_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Another computer that uses the folder made it, or it is in a backup from before ``cache move``."""
    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    ws.close()
    root = ws.root
    use(root, "old")
    if case == "backup":
        moved = Path(shutil.copytree(root, tmp_path / "backup")).resolve()
    move_cache(root, ws.id, "home")
    use(root, "new")
    if case == "backup":
        shutil.rmtree(root)
    else:
        with another_computer(monkeypatch, tmp_path):
            assert use(root, "there") == (["there"], root / ".orange-cache")
        if case == "marker of an older Orange":
            marker = home_paths().workspace_cache(ws.id) / MARKER_NAME
            data = json.loads(marker.read_text())
            del data["folder_key"]
            marker.write_text(json.dumps(data))
        if case == "off the list":
            unregister_workspace(ws.id)
        same = case == "marker of an older Orange"
        moved = move(root, tmp_path / "moved", drive="same drive" if same else "another drive")
    assert use(moved, "after the move")[0] == ["old", "new", "after the move"]
    if case != "backup":
        with another_computer(monkeypatch, tmp_path):
            assert chats(moved) == ["there"]
    assert chats(moved) == ["old", "new", "after the move"]


def test_a_project_with_its_cache_in_the_folder_does_not_change_to_that_of_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy moved its cache to Orange home and is away. Another computer also uses the folder."""
    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    ws.close()
    root, wid = ws.root, ws.id
    use(root, "before the copy")
    copy = Path(shutil.copytree(root, tmp_path / "copy")).resolve()
    use(root, "after it")
    unregister_workspace(wid)
    use(copy)
    move_cache(copy, wid, "home")
    with another_computer(monkeypatch, tmp_path):
        use(root)
    with away(copy):
        assert use(root) == (["before the copy", "after it"], root / ".orange-cache")


@pytest.mark.parametrize("older", [True, False])
def test_new_id_when_another_computer_has_a_cache_in_the_folder(
    original: tuple[Path, str], copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: bool
) -> None:
    """The copy was opened first after the original was moved. Chats that an older Orange made in the folder may
    be from this computer: then they are what it keeps, and the command says that there are others."""
    root = original[0]
    with another_computer(monkeypatch, tmp_path):
        use(root, "there")
    if older:
        (root / ".orange-cache" / MARKER_NAME).unlink()
    moved = move(root, tmp_path / "moved", drive="another drive")
    assert chats(copy) == ["original"]
    result = give_new_id(moved)
    assert (result.chats_copied_from, result.chats_left_with) == ((None, str(copy)) if older else (str(copy), None))
    assert chats(moved) == (["there"] if older else ["original"])
    with another_computer(monkeypatch, tmp_path):
        assert chats(moved) == ["there"]
    assert chats(copy) == ["original"]


def test_a_cache_of_another_computer_is_still_known_after_a_new_id(
    original: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, wid = original
    with another_computer(monkeypatch, tmp_path):
        use(root, "there")
    unregister_workspace(wid)
    unregister_workspace(give_new_id(root).workspace_id)
    moved = move(root, tmp_path / "moved", drive="another drive")
    give_new_id(moved)
    assert chats(moved) == ["original"]


def test_a_backup_from_the_time_after_cache_move_back_is_a_backup(
    original: tuple[Path, str], copy: Path, tmp_path: Path
) -> None:
    root, wid = original
    away = root.rename(tmp_path / "away")
    use(copy, "in the copy")
    assert move_cache(copy, wid, "workspace").kept_for == str(root)
    backup = Path(shutil.copytree(copy, tmp_path / "backup"))
    move_cache(copy, wid, "home")
    use(copy, "later")
    shutil.rmtree(copy)
    backup.rename(copy)
    assert chats(copy) == ["original", "in the copy", "later"]
    unregister_workspace(wid)
    assert chats(away) == ["original", "in the copy", "later"]


@pytest.mark.parametrize("noted_elsewhere", [True, False])
@pytest.mark.parametrize("case", ["moved project", "kept copy"])
def test_the_list_decides_when_an_older_orange_made_the_cache_in_the_folder(
    original: tuple[Path, str], copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
    noted_elsewhere: bool,
) -> None:  # fmt: skip
    """It has no note, or one that a newer Orange on another computer made later: nobody knows who used it."""
    root, wid = original
    if case == "moved project":
        with another_computer(monkeypatch, tmp_path):
            use(root, "there")
        folder = root
    else:
        unregister_workspace(wid)
        use(copy, "in the copy")
        folder = copy
    (folder / ".orange-cache" / MARKER_NAME).unlink()
    if noted_elsewhere:
        with another_computer(monkeypatch, tmp_path):
            use(folder)
    if case == "moved project":
        moved = move(root, tmp_path / "moved", drive="another drive")
        assert use(moved) == (["original"], home_paths().workspace_cache(wid))
    else:
        shutil.rmtree(root)
        assert use(copy) == (["in the copy"], copy / ".orange-cache")


@pytest.mark.parametrize("first", ["original", "copy"])
def test_two_folders_that_changed_places_keep_their_chats(
    original: tuple[Path, str], copy: Path, tmp_path: Path, first: str
) -> None:
    root, wid = original
    unregister_workspace(wid)
    use(copy, "in the copy")
    root.rename(tmp_path / "swap")
    copy.rename(root)
    (tmp_path / "swap").rename(copy)
    for folder in (copy, root) if first == "original" else (root, copy):
        unregister_workspace(wid)
        assert chats(folder) == (["original"] if folder == copy else ["in the copy"])


@pytest.mark.parametrize("has_chats", [True, False])
def test_a_copy_without_the_chats_says_whose_they_are(
    original: tuple[Path, str], copy: Path, has_chats: bool
) -> None:
    root, old = original
    if not has_chats:
        shutil.rmtree(home_paths().workspace_cache(old) / "sessions")
    result = give_new_id(copy)
    assert (result.chats_left_with, result.chats_copied_from) == (str(root) if has_chats else None, None)
    assert chats(copy) == [] and list(home_caches()) == [old]
    assert chats(root) == (["original"] if has_chats else [])


@pytest.mark.parametrize("drive", ["same drive", "another drive"])
def test_new_id_for_a_project_that_was_only_moved(
    original: tuple[Path, str], tmp_path: Path, drive: str
) -> None:
    """On the same drive the folder is known to be the same: there is no other one to leave the chats for. After
    a move to another drive it could be a copy, and the old folder one that is not connected."""
    root, old = original
    moved = move(root, tmp_path / "moved", drive=drive)
    assert use(moved, "after the move")[0] == ["original", "after the move"]
    unregister_workspace(old)
    result = give_new_id(moved)
    assert result.chats_copied_from == (None if drive == "same drive" else str(root))
    assert set(home_caches()) == {result.workspace_id} | (set() if drive == "same drive" else {old})
    assert use(moved) == (["original", "after the move"], home_paths().workspace_cache(result.workspace_id))


# --- two folders used the cache -----------------------------------------------------------------------


@pytest.mark.parametrize("who", ["original", "copy", "copy, after the original was used"])
def test_both_keep_the_chats_when_a_copy_had_taken_the_cache_over(
    shared: tuple[Path, str], copy: Path, tmp_path: Path, who: str
) -> None:
    root, old = shared
    link = home_paths().workspace_cache(old) / "sessions" / "link.txt"
    link.symlink_to(tmp_path / "somewhere")
    before = ["original", "in the copy"]
    changed, other = (root, copy) if who == "original" else (copy, root)
    if who != "original":
        unregister_workspace(old)
    if who == "copy, after the original was used":
        before = use(root, "back in the original")[0]
        unregister_workspace(old)
        assert before == ["original", "in the copy", "back in the original"]
    # the other project may be open and have written what is not in the database file yet
    with closing(sqlite3.connect(home_paths().workspace_cache(old) / "sessions" / "conversations.sqlite")) as db:
        db.execute("INSERT INTO chats VALUES ('just now')")
        db.commit()
        result = give_new_id(changed)
    before.append("just now")
    assert result.chats_copied_from == str(other)
    own = home_paths().workspace_cache(result.workspace_id)
    assert (own / ATTACHMENT).read_text() == "attached" and not (own / "sessions" / "link.txt").is_symlink()

    assert use(changed, "only here") == ([*before, "only here"], own)
    assert use(other, "only there") == ([*before, "only there"], home_paths().workspace_cache(old))
    assert chats(changed) == [*before, "only here"]
    assert not (root / ".orange-cache").exists() and not (copy / ".orange-cache").exists()

    # the one with the new id has nothing to do with the old cache any more
    assert home_caches()[old] == {"workspace_id": old, "workspace_root": str(other)}
    unregister_workspace(old)
    second = give_new_id(other)
    assert second.chats_copied_from is None and set(home_caches()) == {result.workspace_id, second.workspace_id}
    assert chats(other) == [*before, "only there"]


@pytest.mark.parametrize("drive", ["same drive", "another drive"])
def test_a_moved_original_has_its_chats_when_the_copy_was_opened_first(
    original: tuple[Path, str], copy: Path, tmp_path: Path, drive: str
) -> None:
    moved = move(original[0], tmp_path / "moved", drive=drive)
    assert chats(copy) == ["original"]  # the original is gone from its place: the copy takes the cache over
    result = give_new_id(moved)
    assert result.chats_copied_from == str(copy)
    assert use(moved, "only here")[0] == ["original", "only here"]
    assert use(copy, "only there")[0] == ["original", "only there"]


@pytest.mark.parametrize("drive", ["same drive", "another drive"])
def test_a_moved_original_takes_its_chats_back_when_the_copy_is_off_the_list(
    original: tuple[Path, str], copy: Path, tmp_path: Path, drive: str
) -> None:
    moved = move(original[0], tmp_path / "moved", drive=drive)
    assert chats(copy) == ["original"]
    unregister_workspace(original[1])
    assert use(moved, "after the move")[0] == ["original", "after the move"]
    result = give_new_id(copy)
    assert result.chats_copied_from == str(moved)
    assert chats(copy) == chats(moved) == ["original", "after the move"]


@pytest.mark.parametrize("who", ["original", "copy in its place"])
def test_both_keep_the_chats_when_a_copy_was_put_in_the_place_of_the_original(
    original: tuple[Path, str], tmp_path: Path, who: str
) -> None:
    """``mv orig old; cp -R old orig``: the path in the marker is that of the copy now."""
    place, wid = original
    old = place.rename(tmp_path / "old").resolve()
    shutil.copytree(old, place)
    assert use(place, "in the copy")[0] == ["original", "in the copy"]
    unregister_workspace(wid)
    changed, other = (old, place) if who == "original" else (place, old)
    result = give_new_id(changed)
    assert (result.chats_copied_from, result.chats_left_with) == (str(place), None)
    assert use(changed, "only here")[0] == ["original", "in the copy", "only here"]
    assert use(other) == (["original", "in the copy"], home_paths().workspace_cache(wid))


def test_a_backup_that_was_put_back_goes_on_with_the_chats(
    original: tuple[Path, str], copy: Path, tmp_path: Path
) -> None:
    """Nobody can tell that the folder before is gone for good, so the cache also stays for that one."""
    root, wid = original
    for text in ("first backup", "second backup"):
        shutil.rmtree(root)
        shutil.copytree(copy, root)
        assert text in use(root, text)[0]
    before = ["original", "first backup", "second backup"]
    assert len(home_caches()[wid]["taken_from"]) == 1
    assert move_cache(root, wid, "workspace").kept_for == str(root)
    assert use(root, "in the folder") == ([*before, "in the folder"], root / ".orange-cache")
    move_cache(root, wid, "home")
    assert use(root) == ([*before, "in the folder"], home_paths().workspace_cache(wid))


@pytest.mark.parametrize("case", ["looked at", "used", "copy of a used one"])
def test_a_backup_that_was_opened_before_it_was_put_back(
    original: tuple[Path, str], copy: Path, tmp_path: Path, case: str
) -> None:
    root, wid = original
    unregister_workspace(wid)
    assert use(copy, None if case == "looked at" else "in the copy")[1] == copy / ".orange-cache"
    old = root.rename(tmp_path / "old").resolve()
    if case == "copy of a used one":
        shutil.copytree(copy, root)
        unregister_workspace(wid)
    else:
        copy.rename(root)
    shown = chats(root)
    assert shown == (["original"] if case == "looked at" else ["in the copy"])
    unregister_workspace(wid)
    assert chats(old) == ["original"]
    unregister_workspace(wid)
    assert chats(root) == shown


@pytest.mark.parametrize("who", ["original", "copy"])
def test_moving_the_cache_back_leaves_the_chats_of_the_other_folder(
    shared: tuple[Path, str], copy: Path, who: str
) -> None:
    root, wid = shared
    folder, other = (root, copy) if who == "original" else (copy, root)
    if who == "original":
        unregister_workspace(wid)
        chats(root)  # takes the cache back
    before = ["original", "in the copy"]
    assert move_cache(folder, wid, "workspace").kept_for == str(other)
    assert use(folder, "only here") == ([*before, "only here"], folder / ".orange-cache")
    result = give_new_id(other)
    assert (result.chats_copied_from, result.chats_left_with) == (None, None)
    assert chats(other) == before and chats(folder) == [*before, "only here"]


def test_a_kept_copy_of_a_moved_project_does_not_get_its_chats(
    original: tuple[Path, str], tmp_path: Path
) -> None:
    """The move is no reason to take the copy for the project that was moved."""
    moved = move(original[0], tmp_path / "moved")
    assert chats(moved) == ["original"]
    kept = Path(shutil.copytree(moved, tmp_path / "kept")).resolve()
    unregister_workspace(original[1])
    assert use(kept, "only in the copy") == (["only in the copy"], kept / ".orange-cache")
    unregister_workspace(original[1])
    assert chats(moved) == ["original"]


def test_the_original_is_not_forgotten_when_two_copies_used_the_cache(
    shared: tuple[Path, str], copy: Path, tmp_path: Path
) -> None:
    root, wid = shared
    second = Path(shutil.copytree(copy, tmp_path / "second")).resolve()
    with away(root):
        shutil.rmtree(copy)
        assert chats(second) == ["original", "in the copy"]
    unregister_workspace(wid)
    assert chats(root) == ["original", "in the copy"]


@pytest.mark.parametrize("own_cache", [True, False])
def test_a_copy_gets_its_new_id_while_the_original_is_away(
    original: tuple[Path, str], copy: Path, own_cache: bool
) -> None:
    """It may also be a project that was moved and is opened by this command first: it must not lose its chats.
    One with a cache of its own has them there."""
    root, old = original
    if own_cache:
        (copy / ".orange-cache" / "sessions").mkdir(parents=True)
    with away(root):
        result = give_new_id(copy)
    assert result.chats_copied_from == (None if own_cache else str(root))
    # Orange did not see the copy make that cache, and says that there are others
    assert result.chats_left_with == (str(root) if own_cache else None)
    assert chats(copy) == ([] if own_cache else ["original"])
    assert use(root, "back") == (["original", "back"], home_paths().workspace_cache(old))


# --- interrupted ----------------------------------------------------------------------------------------

STEPS = {
    "log": (EventStore, "append"),
    "cache": (cache_location.os, "rename"),
    "chats": (cache_location, "_copy_chats"),
    "marker": (cache_location, "_write_marker"),
    "id": (new_id, "set_project_workspace_id"),
}


@pytest.mark.parametrize(
    ("used_by", "step"),
    [
        *[("one", step) for step in ("log", "cache", "marker", "id")],
        *[("two", step) for step in ("log", "chats", "marker", "id")],
    ],
)
def test_nothing_is_lost_when_a_step_fails(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, used_by: str, step: str
) -> None:
    root, old = request.getfixturevalue("original" if used_by == "one" else "shared")
    if used_by == "one":
        unregister_workspace(old)
    before = home_caches()
    failures = []

    def fail(*_: object, **__: object) -> None:
        if not failures:  # what puts things back uses the same functions
            failures.append(step)
            raise OSError("disk full")
        return real(*_, **__)

    owner, name = STEPS[step]
    real = getattr(owner, name)
    with monkeypatch.context() as m:
        m.setattr(owner, name, fail)
        with pytest.raises(WorkspaceNewIdFailed) as caught:
            give_new_id(root)
    assert caught.value.details == {"path": str(root), "error": "disk full"}
    assert load_project_config(root / "orange.toml").project.workspace_id == old
    assert home_caches() == before

    # a job that was started after the failure belongs to the old id as well
    ws = open_workspace(root, register=False, cache_root=tmp_path / "scratch")
    job = JobService(ws).create("explore", actor=Actor.user("cli"))
    ws.close()
    result = give_new_id(root)
    assert result.jobs_marked == [job.id]
    assert_changed_once(root, result.workspace_id, ["original"] if used_by == "one" else ["original", "in the copy"])


@pytest.mark.parametrize(
    ("used_by", "step"), [("one", "cache"), ("one", "marker"), ("one", "id"), ("two", "chats"), ("two", "id")]
)
def test_the_change_is_finished_after_the_process_was_killed(
    request: pytest.FixtureRequest, used_by: str, step: str
) -> None:
    root, old = request.getfixturevalue("original" if used_by == "one" else "shared")
    if used_by == "one":
        unregister_workspace(old)
    owner, name = STEPS[step]
    code = (
        f"import os, sys, {owner.__name__} as owner; from orange_core.new_id import give_new_id\n"
        f"owner.{name} = lambda *_, **__: os._exit(99)\n"
        "give_new_id(sys.argv[1])"
    )
    env = {**os.environ, "ORANGE_HOME": str(home_paths().root)}
    done = subprocess.run([sys.executable, "-c", code, str(root)], env=env, capture_output=True, text=True)
    assert done.returncode == 99, done.stderr
    assert load_project_config(root / "orange.toml").project.workspace_id == old
    result = give_new_id(root)
    assert_changed_once(root, result.workspace_id, ["original"] if used_by == "one" else ["original", "in the copy"])


def assert_changed_once(root: Path, wid: str, expected: list[str]) -> None:
    assert use(root) == (expected, home_paths().workspace_cache(wid))
    assert (home_paths().workspace_cache(wid) / ATTACHMENT).read_text() == "attached"
    assert home_caches()[wid] == {"workspace_id": wid, "workspace_root": str(root)}
    assert not (root / ".orange-cache").exists()
    events = EventStore(root / ".orange" / "events", read_only=True).read_all()
    assert [e.data["workspace_id"] for e in events if e.type == "workspace.id_changed"] == [wid]


def test_a_copy_of_a_half_changed_folder_does_not_share_its_new_id(
    original: tuple[Path, str], copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(new_id, "set_project_workspace_id", fail)
        with pytest.raises(WorkspaceNewIdFailed):
            give_new_id(copy)
    second = Path(shutil.copytree(copy, tmp_path / "second")).resolve()
    ids = {give_new_id(second).workspace_id, give_new_id(copy).workspace_id, original[1]}
    assert len(ids) == 3 and {w.id for w in list_registered_workspaces()} == ids
