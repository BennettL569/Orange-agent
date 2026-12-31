"""Where a workspace keeps its rebuildable cache (plan §5.1, §7 "workspace on a sync or external drive").

By default the cache (``state.db``, chat sessions, search index, HTTP / LLM caches, locks, staging and
backups) is ``<workspace>/.orange-cache/``. A workspace in iCloud / Dropbox / Nutstore, on a network
share or on an external drive can keep it on this computer instead, in
``~/.orange/workspaces/<workspace_id>/`` (``orange cache move``, the web storage banner). The folder then
holds the cache files directly plus the marker :data:`MARKER_NAME`::

    {"workspace_id": "…", "workspace_root": "/Volumes/Drive/project", "folder_key": "…",
     "moved_at": "2026-12-04T…Z", "taken_from": [{"workspace_root": "…", "folder_key": "…"}]}

Resolution (:func:`resolve_cache_dir`, used by every :class:`~orange_core.workspace.Workspace`): the home
cache is used when its marker names this workspace folder. When the folder it names no longer holds a
workspace with this id (the drive was mounted under another name, the folder was moved), this folder takes the
cache over and the marker names it. Otherwise - in particular for a *copy* of the workspace with the same id -
the default ``<workspace>/.orange-cache`` is used, so two folders never share one ``state.db``.

A folder that is not there was moved or deleted, or is the original on a drive that is not connected. The
``folder_key`` (:func:`_folder_key`) tells a folder that was only moved, and one that was put in the place of
another. Without a match, the folder that takes the cache over may be a copy: the one before stays in the marker,
in ``taken_from``. Three cases need more:

* a copy took the cache over while the original was away, or before it was opened at its new place: the original
  takes it back when the copy is not (or no longer) the folder on Orange's list. So does a folder that Orange does
  not know, when one that used the cache is missing: it may be that one, moved to another drive;
* a copy that was used beside the folder with the relocated cache has its chats in a ``.orange-cache`` of its own
  and keeps that one, whatever happens to the other folder. Only one without chats, put in the place of the other
  folder, goes on with the relocated cache: it is a backup that was looked at;
* a ``.orange-cache`` can also be there because another computer uses the same folder, or because the folder is a
  backup from before ``orange cache move``. Then it is no reason to leave the relocated cache alone.

A note in every ``.orange-cache`` tells the last two apart: which folder used it last with which Orange home
(:func:`_note_use`). Without one (an older Orange) the list tells a moved project, as it still names the folder in
the marker, from a kept copy.

:func:`move_cache` moves the cache between the two places. The workspace must not be open in this process
(the server closes it first, ``WorkspaceManager.maintenance``); the event-log lock is held while moving so no
other process commits meanwhile. The copy is made next to the target and renamed into place before the
marker switches, and the old folder is deleted last, so a failure leaves the old cache in use.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NamedTuple

import filelock

from orange_core.clock import utcnow
from orange_core.errors import ConflictError, OrangeError
from orange_core.paths import CACHE_DIR_NAME, WorkspacePaths, ensure_private_dir, home_paths

__all__ = [
    "MARKER_NAME",
    "STALE_DIR_NAME",
    "CacheAlreadyThere",
    "CacheInUse",
    "CacheLocation",
    "CacheMoveFailed",
    "CacheMoveResult",
    "ChatsUnderNewId",
    "cache_location",
    "cache_size",
    "cache_under_new_id",
    "move_cache",
    "relocated_to",
    "resolve_cache_dir",
    "workspace_paths_for",
]

log = logging.getLogger(__name__)

MARKER_NAME = "orange-cache.json"
#: Where :func:`move_cache` keeps a stale cache folder it found at the target (inside the new cache).
STALE_DIR_NAME = "stale"
#: A random id of this Orange home, in ``~/.orange/workspaces/`` (:func:`_note_use`).
HOME_ID_NAME = ".home-id"
DB_SIDE_FILES = (".sqlite-wal", ".sqlite-shm", ".sqlite-journal")
LocationKind = Literal["workspace", "home"]


class CacheAlreadyThere(ConflictError):
    """The cache already is where it should be moved to."""

    code = "cache.already_there"


class CacheInUse(ConflictError):
    """``~/.orange/workspaces/<id>/`` holds the cache of another folder with the same workspace id, which may
    also be on a drive that is not connected (``details``: ``path``, ``workspace_root``)."""

    code = "cache.in_use"


class CacheMoveFailed(OrangeError):
    """Copying the cache failed; the old cache is still in use."""

    code = "cache.move_failed"
    http_status = 500


@dataclass(frozen=True)
class CacheLocation:
    kind: LocationKind
    path: Path

    def as_json(self) -> dict[str, Any]:
        return {"location": self.kind, "path": str(self.path)}


@dataclass(frozen=True)
class CacheMoveResult:
    workspace_id: str
    moved_from: Path
    moved_to: Path
    location: LocationKind
    files: int
    bytes: int
    kept_for: str | None = None
    """Another folder that used the same cache: a copy stays in Orange home for it (``--back``). It is the path
    of this folder when another one was there before."""

    def as_json(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "from": str(self.moved_from),
            "to": str(self.moved_to),
            "location": self.location,
            "files": self.files,
            "bytes": self.bytes,
            "kept_for": self.kept_for,
        }


def _home_cache(workspace_id: str) -> Path:
    uuid.UUID(workspace_id)  # Only an identity may be used as a child of Orange home.
    return home_paths(create=False).workspace_cache(workspace_id)


def _cache_lock(workspace_id: str) -> filelock.FileLock:
    """Guards the cache folder of ``workspace_id`` in Orange home while it is moved or copied."""
    home_folder = _home_cache(workspace_id)
    ensure_private_dir(home_folder.parent)
    return filelock.FileLock(home_folder.parent / f".{workspace_id}.lock")


def _read_marker(folder: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((folder / MARKER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _folder_key(root: str | Path) -> str | None:
    """What the file system knows a folder by: it stays when the folder is moved on its drive, and a copy gets
    another one. ``None`` when the folder is not there."""
    try:
        st = os.stat(root)
    except (OSError, ValueError):
        return None
    born = getattr(st, "st_birthtime", None)
    # without a creation time (Linux) the device number, which can change when a drive is connected again
    return f"{st.st_ino}:{born}" if born else f"{st.st_ino}:dev{st.st_dev}"


class _User(NamedTuple):
    """A project folder that uses the cache in Orange home, or did before."""

    root: str
    key: str | None

    def as_json(self) -> dict[str, str]:
        return {"workspace_root": self.root} | ({"folder_key": self.key} if self.key else {})


def _user_at(root: Path) -> _User:
    return _User(str(root), _folder_key(root))


def _read_user(data: Any) -> _User | None:
    root, key = (data.get("workspace_root"), data.get("folder_key")) if isinstance(data, dict) else (None, None)
    if not isinstance(root, str) or not root:
        return None
    return _User(root, key if isinstance(key, str) else None)


def _write_marker(folder: Path, workspace_id: str, user: _User, earlier: Sequence[_User] = ()) -> None:
    payload: dict[str, Any] = {
        "workspace_id": workspace_id,
        **user.as_json(),
        "moved_at": utcnow().replace(microsecond=0).isoformat(),
    }
    if earlier:
        payload["taken_from"] = [u.as_json() for u in earlier]
    _write_json(folder, payload)


def _home_id(*, create: bool = False) -> str | None:
    try:
        path = home_paths(create=create).workspace_caches / HOME_ID_NAME  # Orange home may be new
        if create and not path.exists():
            ensure_private_dir(path.parent)
            with suppress(FileExistsError), open(path, "x", encoding="utf-8") as fh:
                fh.write(uuid.uuid4().hex)
        return path.read_text(encoding="utf-8") or None
    except (OSError, ValueError):
        return None


def _note_use(own_cache: Path, folder_key: str | None, copy_of: str | None = None) -> None:
    """Note in a ``.orange-cache`` which folder uses it with this Orange home::

        {"used_by": {"<id of the Orange home>": {"folder_key": "…", "copy_of": "…"}}}

    ``older_use`` is added when it was in use before it had a note: nobody knows by which computers. ``copy_of`` is
    the state (:func:`_state`) of the cache in Orange home that ``orange cache move --back`` copied and left there."""
    home = _home_id(create=True)
    if home is None or folder_key is None:
        return
    note = _read_note(own_cache)
    if note is None:
        note = {"used_by": {}}
        if (own_cache / "state.db").exists():
            note["older_use"] = True
    before = note["used_by"].get(home)
    entry = {"folder_key": folder_key}
    if copy_of or (isinstance(before, dict) and (copy_of := before.get("copy_of"))):
        entry["copy_of"] = copy_of
    if entry != before:
        _write_json(own_cache, note | {"used_by": note["used_by"] | {home: entry}})


def _read_note(own_cache: Path) -> dict[str, Any] | None:
    note = _read_marker(own_cache)
    return note if note is not None and isinstance(note.get("used_by"), dict) else None


def _write_json(folder: Path, payload: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{MARKER_NAME}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, folder / MARKER_NAME)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _holds_workspace(root: Path, workspace_id: str) -> bool:
    """Whether ``root`` still holds ``workspace_id``, by the rule that also decides whom the id belongs to
    (:func:`orange_core.workspace.still_holds`): a folder that cannot be read keeps its cache."""
    from orange_core.workspace import still_holds

    return still_holds(root, workspace_id)


def _listed_folder(workspace_id: str) -> str | None:
    from orange_core.workspace import listed_folder  # imports this module

    try:
        return listed_folder(workspace_id)
    except OSError:  # the list cannot be read
        return None


def _has_own_cache(root: Path) -> bool:
    own = root / CACHE_DIR_NAME
    return own.is_dir() and not own.is_symlink()


def _own_use(root: Path) -> dict[str, Any] | None:
    """What the note in the folder's own cache has about this Orange home; ``{}`` when only other computers used
    that cache, ``None`` when nobody can tell (an older Orange)."""
    note = _read_note(root / CACHE_DIR_NAME) if _has_own_cache(root) else None
    if note is None:
        return None
    entry = note["used_by"].get(_home_id() or "")
    if isinstance(entry, dict):
        return entry
    return None if note.get("older_use") else {}


def _has_chats(cache: Path) -> bool:
    """Whether a cache folder has chats: listing them makes an empty database. ``True`` when it cannot be read."""
    sessions = (cache / "sessions").absolute()
    try:
        for name in _walk_files(sessions):
            if name.suffix != ".sqlite":
                if not name.name.endswith(DB_SIDE_FILES):
                    return True
                continue
            with closing(sqlite3.connect(f"{(sessions / name).as_uri()}?mode=ro", uri=True)) as db:
                tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                if any(db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() for table in tables):
                    return True
    except (OSError, sqlite3.Error):
        return True
    return False


def _same_path(a: str | Path, b: Path) -> bool:
    try:
        left, right = Path(a).expanduser().resolve(), b.resolve()
        # one folder can have two spellings: a file system that ignores case, a second mount point
        return left == right or os.path.samefile(left, right)
    except (OSError, RuntimeError, ValueError):
        return False


class _HomeCache(NamedTuple):
    """The cache of a workspace id in Orange home: its folder, the project folder that uses it, and those it was
    taken over from."""

    folder: Path
    user: _User
    earlier: list[_User]


def _relocated(workspace_id: str) -> _HomeCache | None:
    """The cache of ``workspace_id`` in Orange home; ``None`` without a valid marker."""
    try:
        folder = _home_cache(workspace_id)
        marker = _read_marker(folder) if folder.is_dir() and not folder.is_symlink() else None
    except (OSError, ValueError):
        return None
    user = _read_user(marker)
    if marker is None or user is None or marker.get("workspace_id") != workspace_id:
        return None
    before = marker.get("taken_from")
    earlier = [_read_user(u) for u in before] if isinstance(before, list) else []
    return _HomeCache(folder, user, [u for u in earlier if u is not None])


def relocated_to(workspace_id: str) -> str | None:
    """The project folder that uses the cache of ``workspace_id`` in Orange home, if there is one."""
    found = _relocated(workspace_id)
    return found.user.root if found else None


def _is(user: _User, root: Path) -> bool:
    """Whether ``root`` is this very folder, and not another one that was put in its place."""
    here = _folder_key(root)
    if user.key is None or here is None:
        return _same_path(user.root, root)
    # in the same place the inode is enough: the rest can change when a drive is connected again
    return user.key == here or (
        user.key.partition(":")[0] == here.partition(":")[0] and _same_path(user.root, root)
    )


def _in_its_place(user: _User, workspace_id: str) -> bool:
    return _holds_workspace(Path(user.root), workspace_id) and _is(user, Path(user.root))


def _relation(
    cache: _HomeCache, root: Path, workspace_id: str
) -> tuple[Literal["user", "earlier", "unknown"], list[_User]]:
    """Whether ``root`` uses the cache, did before, or is not known to have used it; and the other folders that
    did, the present user last."""
    user = cache.user
    others = [u for u in cache.earlier if not _is(u, root)]
    in_place = _same_path(user.root, root)
    if _is(user, root):
        place = Path(user.root)
        if in_place or not _holds_workspace(place, workspace_id) or _is_apart(cache, place):
            return "user", others
        # moved, and another folder is in its place by now, which may have been used with this cache
        return "earlier", [*others, _User(user.root, _folder_key(place))]
    if user.key is None:  # written by an older Orange
        user = _User(user.root, _folder_key(user.root))
    # Another folder is in the place of one that used the cache: a backup that was put back, or a copy, and the
    # one before was moved. It counts as the same project, unless it is a copy with chats of its own.
    by_path = not _is_apart(cache, root)
    if in_place and by_path:
        return "user", [*(u for u in others if u.root != user.root), user]  # one of them is enough
    used = len(others) < len(cache.earlier) or (by_path and any(_same_path(u.root, root) for u in others))
    return "earlier" if used else "unknown", [*others, user]


def _keeps_its_own(cache: _HomeCache, root: Path) -> bool | None:
    """Whether the chats that ``root``, which is not the present user of the cache in Orange home, had here are in
    its own ``.orange-cache``. ``None`` when nobody can tell (:func:`_own_use`)."""
    if not _has_own_cache(root):
        return False
    use = _own_use(root)
    if not use:
        return None if use is None else False
    # its own, or that of a kept copy (this one is a copy of it, or was moved to another drive). Only a folder that
    # uses the cache in Orange home had its chats here before it moved them there
    return all(u.key != use.get("folder_key") for u in (*cache.earlier, cache.user))


def _is_apart(cache: _HomeCache, root: Path) -> bool:
    """Whether ``root`` keeps its own ``.orange-cache`` even in the place of a folder that used the cache in Orange
    home: it left that one with ``orange cache move --back``, or it is a copy that has chats of its own."""
    use = _own_use(root) or {}
    if "copy_of" in use and use.get("folder_key") == _folder_key(root):
        return True
    return _keeps_its_own(cache, root) is True and _has_chats(root / CACHE_DIR_NAME)


def _stays_out(
    cache: _HomeCache, relation: Literal["earlier", "unknown"], others: list[_User], root: Path, workspace_id: str
) -> bool:
    """Whether ``root``, which is not the present user of the cache, uses its own ``.orange-cache``."""
    listed = _listed_folder(workspace_id)
    user_listed = listed is not None and _same_path(listed, Path(cache.user.root))
    there = _holds_workspace(Path(cache.user.root), workspace_id)
    if there and user_listed:
        return True
    own = _keeps_its_own(cache, root)
    if relation == "earlier":
        return not there and own is not False and listed is not None and _same_path(listed, root)
    if own or (own is None and listed is not None and not user_listed):
        return True
    # not known: it can only be one that used the cache and is missing, moved to another drive
    return there and all(_in_its_place(u, workspace_id) for u in others)


def resolve_cache_dir(root: Path, workspace_id: str | None, *, adopt: bool = True) -> Path | None:
    """The relocated cache folder of the workspace at ``root``, or ``None`` for ``<root>/.orange-cache``.

    See the module docstring for the rules. Never raises (an unreadable marker means "not relocated").
    ``adopt=False`` (only looking) leaves the marker, and the note in ``.orange-cache``, as they are.
    """
    if workspace_id is None:
        return None
    cache = _relocated(workspace_id)
    relation, others = _relation(cache, root, workspace_id) if cache is not None else ("unknown", [])
    if cache is None or (relation != "user" and _stays_out(cache, relation, others, root, workspace_id)):
        if adopt and relation == "unknown" and _has_own_cache(root):
            with suppress(OSError):  # without it, the list has to tell
                _note_use(root / CACHE_DIR_NAME, _folder_key(root))
        return None
    user = _user_at(root.resolve())
    if not adopt or (user, others) == (cache.user, cache.earlier):
        return cache.folder
    try:
        _write_marker(cache.folder, workspace_id, user, others)
        log.info("workspace %s: %s uses the cache of %s", workspace_id, root, cache.user.root)
    except OSError as exc:
        log.warning("cannot update the cache marker of %s: %s", workspace_id, exc)
    return cache.folder


def _present_last(users: list[_User], workspace_id: str) -> list[_User]:
    return sorted(users, key=lambda u: _in_its_place(u, workspace_id))


class ChatsUnderNewId(NamedTuple):
    """Where the chats in Orange home are after a project got a new id, when another folder is involved."""

    copied_from: str | None = None
    """This folder has a copy; the originals stay in the cache of the old id, for this other folder."""
    left_with: str | None = None
    """They stay there for this other folder. The one with the new id has none, or those in its ``.orange-cache``."""


@contextmanager
def cache_under_new_id(root: Path, old: str, new: str) -> Iterator[ChatsUnderNewId]:
    """The cache in Orange home for the time that the workspace at ``root`` changes its id from ``old`` to
    ``new`` (the block writes ``orange.toml``). When only this folder used the cache of ``old``, it becomes the
    one of ``new``. When another folder used it too, or nobody can say whether this one did, the cache stays for
    the other one and ``new`` gets a cache with a copy of the chats (``sessions/``; everything else can be made
    again). A cache in the project folder stays there. When the block fails, everything is as before."""
    source, target = _home_cache(old), _home_cache(new)
    with _cache_lock(old):
        claim, others = _claim(root, old)
        if target.is_dir() and not source.exists():
            claim = "own"  # an earlier try was stopped after it moved the cache
        other = others[-1].root if others and _has_chats(source) else None
        try:
            if claim == "own":
                if not target.exists():
                    os.rename(source, target)
                _write_marker(target, new, _user_at(root))
            elif claim == "shared" and not target.exists():
                _copy_chats(source, target, new, root)
            yield ChatsUnderNewId(copied_from=other) if claim == "shared" else ChatsUnderNewId(left_with=other)
        except BaseException:
            if claim == "own" and target.exists():
                os.rename(target, source)
                _write_marker(source, old, _user_at(root))
            elif claim == "shared":
                shutil.rmtree(target, ignore_errors=True)
            raise
        if claim == "shared":
            with suppress(OSError):  # this folder has its own now
                _write_marker(source, old, others[-1], others[:-1])


def _claim(root: Path, workspace_id: str) -> tuple[Literal["own", "shared", "none"], list[_User]]:
    """Whether the chats in the cache of ``workspace_id`` in Orange home are those of ``root`` alone, may be those
    of others too, or are not its own; and the others, one that is there last."""
    cache = _relocated(workspace_id)
    if cache is None:
        return "none", []
    relation, others = _relation(cache, root, workspace_id)
    others = _present_last(others, workspace_id)
    if relation == "user" and not others:
        return "own", []
    if relation == "unknown":
        all_there = _in_its_place(others[0], workspace_id)
        own = _keeps_its_own(cache, root)
        if own:
            return "none", []
        if own is None or all_there:  # nobody can tell; or they are theirs, and this is none of them
            return "none", others
        # one is missing: it may be this one, moved to another drive
    return "shared", others


def _copy_chats(source: Path, target: Path, workspace_id: str, root: Path) -> None:
    """Make ``target`` a cache of ``workspace_id`` at ``root`` with the chats of ``source``, which may be in use:
    databases are copied by SQLite. Links are left out."""
    staging = Path(tempfile.mkdtemp(prefix=f".{workspace_id}.copying-", dir=target.parent))
    try:
        for name in _walk_files(source / "sessions"):
            src, dst = source / "sessions" / name, staging / "sessions" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix == ".sqlite":
                with closing(sqlite3.connect(src)) as db, closing(sqlite3.connect(dst)) as copy:
                    db.backup(copy)
            elif not src.name.endswith(DB_SIDE_FILES):
                shutil.copy2(src, dst)
        _write_marker(staging, workspace_id, _user_at(root))
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _walk_files(folder: Path) -> Iterator[Path]:
    """The regular files below ``folder``, relative to it. A folder that cannot be read raises."""

    def failed(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            raise exc

    for here, _, names in os.walk(folder, onerror=failed):
        for name in names:
            path = Path(here, name)
            if path.is_file() and not path.is_symlink():
                yield path.relative_to(folder)


def workspace_paths_for(root: str | os.PathLike[str]) -> WorkspacePaths:
    """:class:`~orange_core.paths.WorkspacePaths` of the workspace folder ``root`` with its cache where it
    lives, for code that has a folder rather than an open :class:`~orange_core.workspace.Workspace`
    (the workspace id is read from ``orange.toml``; a missing or unreadable file means the default)."""
    from orange_core.config import read_toml

    folder = Path(root)
    workspace_id = None
    try:
        project = read_toml(folder / "orange.toml").get("project")
        if isinstance(project, dict) and isinstance(project.get("workspace_id"), str):
            workspace_id = project["workspace_id"]
    except (OSError, OrangeError):
        workspace_id = None
    return WorkspacePaths(folder, cache_root=resolve_cache_dir(folder, workspace_id))


def cache_location(root: Path, workspace_id: str | None) -> CacheLocation:
    folder = resolve_cache_dir(root, workspace_id, adopt=False)
    if folder is not None:
        return CacheLocation("home", folder)
    return CacheLocation("workspace", root / CACHE_DIR_NAME)


def cache_size(folder: Path, *, max_entries: int = 200_000) -> int | None:
    """Total size of the files under ``folder`` (``None`` when the walk was cut short)."""
    total = 0
    seen = 0
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        seen += len(dirnames)
        if seen > max_entries:
            return None
        for name in filenames:
            seen += 1
            if seen > max_entries:
                return None
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += st.st_size
    return total


def _copy_tree(src: Path, dst: Path) -> tuple[int, int]:
    """Copy the files of ``src`` into the new folder ``dst`` (symlinks are not followed and not copied)."""
    files = 0
    size = 0

    def failed(exc: OSError) -> None:
        raise exc

    for dirpath, dirnames, filenames in os.walk(src, followlinks=False, onerror=failed):
        here = Path(dirpath)
        target = dst / here.relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
        for name in filenames:
            source = here / name
            if source.is_symlink() or not source.is_file():
                continue
            if here == src and name == MARKER_NAME:
                continue
            shutil.copy2(source, target / name)
            files += 1
            size += source.stat().st_size
    return files, size


def _state(cache: Path) -> str:
    """What is in a cache folder, without its marker: names, sizes and times."""
    files = []
    for name in _walk_files(cache):
        if name != Path(MARKER_NAME):
            st = os.stat(cache / name)
            files.append(f"{name} {st.st_size} {st.st_mtime_ns}")
    return hashlib.sha256("\n".join(sorted(files)).encode("utf-8", "surrogateescape")).hexdigest()


def _has_all_of(cache: Path, root: Path) -> bool:
    """Whether the folder's own cache has everything that ``cache``, from Orange home, has: it is a copy, and
    nobody changed the other one since. The marker cannot tell: another process may have that cache open."""
    copy_of = (_own_use(root) or {}).get("copy_of")
    try:
        return copy_of is not None and copy_of == _state(cache)
    except OSError:
        return False


def move_cache(root: Path, workspace_id: str, to: LocationKind) -> CacheMoveResult:
    """Move the cache of the workspace at ``root`` to ``to`` (``home`` or back into the ``workspace``). When
    another folder used the cache in Orange home too, it stays there for that one; moving there again then
    replaces it, as long as nobody changed it in between.

    The workspace must not be open in this process. Raises :class:`CacheAlreadyThere`,
    :class:`CacheInUse` or :class:`CacheMoveFailed` (the old cache then stays in use).
    """
    from orange_core.events import EventStore

    root = Path(root).expanduser().resolve()
    if to not in ("home", "workspace"):
        raise ValueError(f"unknown cache location {to!r}")
    home_folder = _home_cache(workspace_id)
    in_workspace = root / CACHE_DIR_NAME
    with (
        EventStore(WorkspacePaths(root).events_dir).locked(),
        _cache_lock(workspace_id),
    ):
        current = cache_location(root, workspace_id)
        if current.kind == to:
            raise CacheAlreadyThere(
                "cache already at the requested location", details={"location": to, "path": str(current.path)}
            )
        if home_folder.is_symlink() or in_workspace.is_symlink():
            raise CacheMoveFailed(
                "cache path is a symbolic link", details={"from": str(current.path), "to": to}
            )
        cache = _relocated(workspace_id)
        others = _relation(cache, root, workspace_id)[1] if cache is not None else []
        if to == "home":
            # another folder's, also when that one is not there: its drive may only not be connected
            if cache is not None and not _has_all_of(home_folder, root):
                raise CacheInUse(
                    "the cache folder on this computer belongs to another copy of this workspace",
                    details={"path": str(home_folder), "workspace_root": cache.user.root},
                )
            source, target = in_workspace, home_folder
            ensure_private_dir(home_paths().workspace_caches)
        else:
            source, target = home_folder, in_workspace
            others = _present_last(others, workspace_id)
        staging = None
        aside = None
        installed = False
        try:
            staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.moving-", dir=target.parent))
            copy_of = _state(source) if to == "workspace" and others else None  # before it is read
            files, size = _copy_tree(source, staging)
            if to == "home":
                _write_marker(staging, workspace_id, _user_at(root), others)
            else:
                _note_use(staging, _folder_key(root), copy_of)
            if target.exists():
                aside = staging / STALE_DIR_NAME / staging.name
                aside.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, aside)
            os.replace(staging, target)
            installed = True
            if to == "workspace" and others:
                _write_marker(home_folder, workspace_id, others[-1], others[:-1])
            elif to == "workspace":
                (home_folder / MARKER_NAME).unlink()
        except OSError as exc:
            if installed:
                os.replace(target, staging)
            if aside is not None and aside.exists():
                os.replace(aside, target)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            raise CacheMoveFailed(
                "copying the cache failed", details={"from": str(source), "to": str(target)}
            ) from exc
        if to == "home" and others and aside is not None:
            old = target / STALE_DIR_NAME / aside.name
            if _has_all_of(old, root):  # still
                shutil.rmtree(old, ignore_errors=True)
                with suppress(OSError):  # others may be in there
                    old.parent.rmdir()
        if source.exists() and (to == "home" or not others):
            shutil.rmtree(source, ignore_errors=True)
    return CacheMoveResult(
        workspace_id=workspace_id,
        moved_from=source,
        moved_to=target,
        location=to,
        files=files,
        bytes=size,
        kept_for=others[-1].root if to == "workspace" and others else None,
    )
