"""Whose chats are whose when a project with its cache in Orange home was copied (``orange cache move``, then
``orange workspace new-id``, a drive that is away, a deleted original), and that none is ever deleted: a project
that does not show them says where they are."""

from __future__ import annotations

import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from orange_core import cache_location as cache_location_module
from orange_core import new_id
from orange_core.cache_location import (
    MARKER_NAME,
    STALE_DIR_NAME,
    CacheAlreadyThere,
    CacheInUse,
    cache_location,
    move_cache,
    other_chats,
)
from orange_core.config import load_project_config
from orange_core.events import Actor, EventStore
from orange_core.explore.jobs import JobService
from orange_core.new_id import WorkspaceIdListed, WorkspaceNewIdFailed, give_new_id
from orange_core.paths import home_paths
from orange_core.workspace import (
    DuplicateWorkspaceId,
    folder_workspace_id,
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
        db.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT)")
        if text is not None:
            db.execute("INSERT INTO entries VALUES (?)", (text,))
        db.commit()
        return [row[0] for row in db.execute("SELECT id FROM entries ORDER BY rowid")], cache


def chats(folder: Path) -> list[str]:
    return use(folder)[0]


def saved(cache: Path) -> set[str]:
    """The chats in a cache folder."""
    db = cache / "sessions" / "conversations.sqlite"
    if not db.exists():
        return set()
    with closing(sqlite3.connect(db)) as conn:
        return {row[0] for row in conn.execute("SELECT id FROM entries")}


def named(folder: Path) -> list[tuple[Path, str | None, bool]]:
    """What ``orange cache`` says in the folder about chats elsewhere."""
    wid = folder_workspace_id(folder)
    assert wid is not None
    return [(c.path, c.used_by, c.opens) for c in other_chats(folder, wid)]


@contextmanager
def away(folder: Path) -> Iterator[None]:
    """The drive with ``folder`` is not connected."""
    elsewhere = folder.with_name("unplugged")
    folder.rename(elsewhere)
    try:
        yield
    finally:
        elsewhere.rename(folder)


def home_caches() -> dict[str, dict[str, str]]:
    """The cache folders in Orange home and their markers."""
    found = {}
    for folder in home_paths().workspace_caches.iterdir():
        if folder.is_dir():
            found[folder.name] = json.loads((folder / MARKER_NAME).read_text())
            del found[folder.name]["moved_at"]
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


def test_a_folder_that_uses_another_cache_does_not_open_the_chats_set_aside(
    original: tuple[Path, str], copy: Path
) -> None:
    root, wid = original
    unregister_workspace(wid)
    assert use(copy, "in the copy")[1] == copy / ".orange-cache"
    old = home_paths().workspace_cache(wid) / STALE_DIR_NAME / "old"
    (old / "sessions").mkdir(parents=True)
    with closing(sqlite3.connect(old / "sessions" / "conversations.sqlite")) as db:
        db.execute("CREATE TABLE entries (id TEXT)")
        db.execute("INSERT INTO entries VALUES ('set aside')")
        db.commit()
    (old / MARKER_NAME).write_text(json.dumps({"workspace_id": wid, "workspace_root": str(copy)}))
    assert named(root) == [(old, str(copy), False)]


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
        db.execute("INSERT INTO entries VALUES ('just now')")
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
    assert chats(copy) == ([] if own_cache else ["original"])
    assert use(root, "back") == (["original", "back"], home_paths().workspace_cache(old))


# --- interrupted ----------------------------------------------------------------------------------------

STEPS = {
    "log": (EventStore, "append"),
    "cache": (cache_location_module.os, "rename"),
    "chats": (cache_location_module, "_copy_chats"),
    "marker": (cache_location_module, "_write_marker"),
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


# --- chats that a project does not show -----------------------------------------------------------------


def test_new_id_says_where_the_chats_are_that_a_copy_does_not_get(original: tuple[Path, str], copy: Path) -> None:
    root, old = original
    result = give_new_id(copy)
    assert (result.chats_copied_from, result.has_chats) == (None, False)
    home = home_paths().workspace_cache(old)
    assert result.other_chats == [{"path": str(home), "used_by": str(root), "opens": True}]
    assert (chats(copy), chats(root)) == ([], ["original"])


def test_a_kept_copy_is_told_about_the_chats_of_the_original(original: tuple[Path, str], copy: Path) -> None:
    root, wid = original
    home = home_paths().workspace_cache(wid)
    assert named(root) == []
    unregister_workspace(wid)
    use(copy, "in the copy")
    assert named(copy) == [(home, str(root), True)]
    with away(root):
        assert named(copy) == [(home, str(root), False)]
        with pytest.raises(CacheInUse) as caught:  # the cache of the original stays, its drive may only be away
            move_cache(copy, wid, "home")
        assert caught.value.details == {"path": str(home), "workspace_root": str(root)}
    unregister_workspace(wid)
    assert use(root) == (["original"], home)


def test_a_folder_is_told_when_its_chats_left_orange_home_with_another_one(
    shared: tuple[Path, str], copy: Path
) -> None:
    """Both used the cache. The copy takes it into its folder, then back, then along to a new id and so on."""
    root, wid = shared
    home = home_paths().workspace_cache(wid)
    move_cache(copy, wid, "workspace")
    assert not home.exists()
    unregister_workspace(wid)
    assert chats(root) == []
    assert named(root) == [(copy / ".orange-cache", str(copy), True)]
    unregister_workspace(wid)
    move_cache(copy, wid, "home")
    assert named(root) == [(home, str(copy), True)]
    unregister_workspace(wid)
    new = give_new_id(copy).workspace_id
    assert named(root) == [(home_paths().workspace_cache(new), str(copy), True)]
    move_cache(copy, new, "workspace")
    assert named(root) == [(copy / ".orange-cache", str(copy), True)]
    move_cache(copy, new, "home")
    renamed = copy.rename(copy.with_name("renamed"))
    assert chats(renamed) == ["original", "in the copy"] and named(renamed) == []
    assert named(root) == [(home_paths().workspace_cache(new), str(renamed), True)]


def test_a_cache_in_the_folder_is_set_aside_and_named(original: tuple[Path, str]) -> None:
    """Another computer uses the same folder, or it is in a backup from before ``orange cache move``."""
    root, wid = original
    theirs = root / ".orange-cache"
    shutil.copytree(home_paths().workspace_cache(wid), theirs)
    assert named(root) == []  # the same chats
    with closing(sqlite3.connect(theirs / "sessions" / "conversations.sqlite")) as db:
        db.execute("INSERT INTO entries VALUES ('of the other computer')")
        db.commit()
    assert [n[1:] for n in named(root)] == [(None, False)] and named(root)[0][0] == theirs
    assert chats(root) == ["original"]
    for _ in range(2):  # it stays in there, whatever is moved
        move_cache(root, wid, "workspace")
        ((aside, *rest),) = named(root)
        assert aside.parent == theirs / STALE_DIR_NAME and rest == [None, False]
        assert saved(aside) == {"original", "of the other computer"}
        move_cache(root, wid, "home")
        assert [n[0].parent.name for n in named(root)] == [STALE_DIR_NAME]


@pytest.mark.parametrize("to", ["home", "workspace"])
def test_a_chat_that_is_saved_during_the_move_is_not_deleted(
    original: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, to: str
) -> None:
    root, wid = original
    if to == "home":
        move_cache(root, wid, "workspace")
    source = cache_location(root, wid).path
    copy_tree = cache_location_module._copy_tree

    def copy_and_save(src: Path, dst: Path) -> tuple[int, int]:  # another process has it open
        done = copy_tree(src, dst)
        with closing(sqlite3.connect(src / "sessions" / "conversations.sqlite")) as db:
            db.execute("INSERT INTO entries VALUES ('late')")
            db.commit()
        return done

    monkeypatch.setattr(cache_location_module, "_copy_tree", copy_and_save)
    move_cache(root, wid, to)
    assert chats(root) == ["original"]
    assert [n[0] for n in named(root)] == [source] and saved(source) == {"original", "late"}


def test_what_a_stopped_move_leaves_behind_is_named(
    original: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, wid = original
    theirs = root / ".orange-cache" / "sessions"
    theirs.mkdir(parents=True)
    with closing(sqlite3.connect(theirs / "conversations.sqlite")) as db:
        db.execute("CREATE TABLE entries (id TEXT)")
        db.execute("INSERT INTO entries VALUES ('of the other computer')")
        db.commit()
    replace = os.replace

    def stop(src: Path, dst: Path) -> None:
        if Path(dst) == root / ".orange-cache":
            raise KeyboardInterrupt
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(cache_location_module.os, "replace", stop)
        with pytest.raises(KeyboardInterrupt):
            move_cache(root, wid, "workspace")
    assert chats(root) == ["original"]
    (left,) = named(root)
    assert ".moving-" in str(left[0]) and saved(left[0]) == {"of the other computer"}


def test_looking_for_chats_changes_nothing(shared: tuple[Path, str], copy: Path) -> None:
    root, wid = shared
    home = home_paths().workspace_cache(wid)

    def files() -> dict[str, int]:
        return {str(p): p.stat().st_mtime_ns for top in (root, copy, home) for p in top.rglob("*")}

    before = files()
    assert named(root) == [(home, str(copy), True)] and named(copy) == []
    assert files() == before
    db = home / "sessions" / "conversations.sqlite"
    db.write_bytes(b"this is not a database")
    assert [n[0] for n in named(root)] == [home]  # nobody can tell what is in there


# with these seeds the test notices when a note, a set-aside cache or one of the places is forgotten
@pytest.mark.parametrize("seed", [2, 13, 22, 27, 32, 45, 49, 52, 54, 56, 57, 58])
def test_no_order_of_the_commands_loses_a_chat(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Random steps with an original, a copy and a backup. After each one every chat ever written is still in
    some file, and each folder shows, or names a place that has, every chat it has ever shown. Only chats that were
    in a project folder when that was renamed cannot be named elsewhere: Orange does not know its new name."""
    dice = random.Random(seed)
    ws = init_workspace(tmp_path / "original", name="P", git=False)
    ws.close()
    where = {"original": ws.root}
    unplugged: dict[str, Path] = {}
    carried: set[str] = set()  # were in a folder when it was renamed
    shown: dict[str, set[str]] = {"original": set()}
    written: set[str] = set()
    steps: list[str] = []

    def inside(folder: Path) -> set[str]:
        return set().union(*(saved(db.parent.parent) for db in folder.rglob("conversations.sqlite")))

    def write(name: str) -> None:
        text = f"{name} {len(written)}"
        seen = set(use(where[name], text)[0])
        written.add(text)
        shown[name] |= seen

    def run(command: str, name: str) -> None:
        folder, wid = where[name], folder_workspace_id(where[name])
        assert wid is not None
        if command == "open":
            write(name)
        elif command == "remove":
            unregister_workspace(wid)
        elif command == "new-id":
            result = give_new_id(folder)
            told = set().union(*(saved(Path(c["path"])) for c in result.other_chats))
            hidden = carried.union(*map(inside, unplugged.values()))
            assert shown[name] <= saved(Path(result.cache)) | told | hidden, (name, steps)
            shown[name] = saved(Path(result.cache))
        elif command == "unplug":
            unplugged[name] = folder.rename(tmp_path / f"unplugged {name}")
        elif command == "exchange" and (other := dice.choice([n for n in where if n not in unplugged])) != name:
            folder.rename(tmp_path / "between")
            where[other].rename(folder)
            (tmp_path / "between").rename(where[other])
            where[name], where[other] = where[other], folder
            carried.update(inside(folder), inside(where[name]))
        elif command == "other computer":
            with monkeypatch.context() as m:
                m.setenv("ORANGE_HOME", str(tmp_path / "home of the other computer"))
                write(name)
        elif command in ("home", "workspace"):
            write(name)  # the server has it open before it moves the cache
            move_cache(folder, wid, "home" if command == "home" else "workspace")

    run("home", "original")
    commands = ["open", "home", "workspace", "remove", "remove", "unplug"] * 2
    commands += ["new-id", "exchange", "other computer"]
    for step in range(20):
        if step in (0, 4) and "original" not in unplugged:
            name = "copy" if step == 0 else "backup"
            where[name] = Path(shutil.copytree(where["original"], tmp_path / name)).resolve()
            shown[name] = saved(where[name] / ".orange-cache")
        if unplugged and dice.random() < 0.4:
            name = dice.choice(sorted(unplugged))
            unplugged.pop(name).rename(where[name])
            steps.append(f"plug in {name}")
        present = [n for n in where if n not in unplugged]
        if present:
            command, name = dice.choice(commands), dice.choice(present)
            steps.append(f"{command} {name}")
            try:
                run(command, name)
            except (DuplicateWorkspaceId, WorkspaceIdListed, CacheAlreadyThere, CacheInUse) as exc:
                steps[-1] += f": {exc.code}"
        assert written == inside(tmp_path) | inside(orange_home), steps
        hidden = carried.union(*map(inside, unplugged.values()))
        for name in (n for n in where if n not in unplugged):
            wid = folder_workspace_id(where[name])
            here = saved(cache_location(where[name], wid).path).union(*(saved(n[0]) for n in named(where[name])))
            assert shown[name] <= here | hidden, (name, steps)
