"""Where a workspace keeps its rebuildable cache (plan §5.1, §7 "workspace on a sync or external drive").

By default the cache (``state.db``, chat sessions, search index, HTTP / LLM caches, locks, staging and
backups) is ``<workspace>/.orange-cache/``. A workspace in iCloud / Dropbox / Nutstore, on a network
share or on an external drive can keep it on this computer instead, in
``~/.orange/workspaces/<workspace_id>/`` (``orange cache move``, the web storage banner). The folder then
holds the cache files directly plus the marker :data:`MARKER_NAME`::

    {"workspace_id": "…", "workspace_root": "/Volumes/Drive/project", "moved_at": "2026-12-04T…Z"}

Resolution (:func:`resolve_cache_dir`, used by every :class:`~orange_core.workspace.Workspace`): the home
cache is used when its marker names this workspace folder, or when the folder it names no longer holds a
workspace with this id (the drive was mounted under another name or the folder was moved; the marker is
then updated). Otherwise - in particular for a *copy* of the workspace with the same id - the default
``<workspace>/.orange-cache`` is used, so two folders never share one ``state.db``.

:func:`move_cache` moves the cache between the two places. The workspace must not be open in this process
(the server closes it first, ``WorkspaceManager.maintenance``); the event-log lock is held while moving so no
other process commits meanwhile. The copy is made next to the target and renamed into place before the
marker switches, and the old folder is deleted last, so a failure leaves the old cache in use.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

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
    "cache_location",
    "cache_size",
    "move_cache",
    "resolve_cache_dir",
    "workspace_paths_for",
]

log = logging.getLogger(__name__)

MARKER_NAME = "orange-cache.json"
#: Where :func:`move_cache` keeps a stale cache folder it found at the target (inside the new cache).
STALE_DIR_NAME = "stale"
LocationKind = Literal["workspace", "home"]


class CacheAlreadyThere(ConflictError):
    """The cache already is where it should be moved to."""

    code = "cache.already_there"


class CacheInUse(ConflictError):
    """``~/.orange/workspaces/<id>/`` holds the cache of another folder with the same workspace id."""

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

    def as_json(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "from": str(self.moved_from),
            "to": str(self.moved_to),
            "location": self.location,
            "files": self.files,
            "bytes": self.bytes,
        }


def _home_cache(workspace_id: str) -> Path:
    uuid.UUID(workspace_id)  # Only an identity may be used as a child of Orange home.
    return home_paths(create=False).workspace_cache(workspace_id)


def _read_marker(folder: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((folder / MARKER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_marker(folder: Path, workspace_id: str, root: Path) -> None:
    payload = {
        "workspace_id": workspace_id,
        "workspace_root": str(root),
        "moved_at": utcnow().replace(microsecond=0).isoformat(),
    }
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


def _same_path(a: str | Path, b: Path) -> bool:
    try:
        left, right = Path(a).expanduser().resolve(), b.resolve()
        # one folder can have two spellings: a file system that ignores case, a second mount point
        return left == right or os.path.samefile(left, right)
    except (OSError, RuntimeError, ValueError):
        return False


def resolve_cache_dir(root: Path, workspace_id: str | None, *, adopt: bool = True) -> Path | None:
    """The relocated cache folder of the workspace at ``root``, or ``None`` for ``<root>/.orange-cache``.

    See the module docstring for the rules. Never raises (an unreadable marker means "not relocated").
    ``adopt=False`` (only looking) leaves the marker of a moved workspace as it is.
    """
    if not workspace_id:
        return None
    try:
        folder = _home_cache(workspace_id)
        marker = None if folder.is_symlink() else _read_marker(folder)
    except (OSError, ValueError):
        return None
    if marker is None or marker.get("workspace_id") != workspace_id:
        return None
    recorded = marker.get("workspace_root")
    if not isinstance(recorded, str) or not recorded:
        return None
    if _same_path(recorded, root):
        return folder
    if _holds_workspace(Path(recorded), workspace_id):
        return None  # another live folder (a copy) owns the relocated cache
    if not adopt:
        return folder
    try:  # the workspace moved (e.g. the drive was mounted under another name): adopt the cache
        _write_marker(folder, workspace_id, root.resolve())
        log.info("workspace %s moved from %s to %s; its cache follows", workspace_id, recorded, root)
    except OSError as exc:
        log.warning("cannot update the cache marker of %s: %s", workspace_id, exc)
    return folder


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


def move_cache(root: Path, workspace_id: str, to: LocationKind) -> CacheMoveResult:
    """Move the cache of the workspace at ``root`` to ``to`` (``home`` or back into the ``workspace``).

    The workspace must not be open in this process. Raises :class:`CacheAlreadyThere`,
    :class:`CacheInUse` or :class:`CacheMoveFailed` (the old cache then stays in use).
    """
    from orange_core.events import EventStore

    root = Path(root).expanduser().resolve()
    if to not in ("home", "workspace"):
        raise ValueError(f"unknown cache location {to!r}")
    home_folder = _home_cache(workspace_id)
    in_workspace = root / CACHE_DIR_NAME
    ensure_private_dir(home_folder.parent)
    with (
        EventStore(WorkspacePaths(root).events_dir).locked(),
        filelock.FileLock(home_folder.parent / f".{workspace_id}.lock"),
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
        if to == "home":
            marker = _read_marker(home_folder) if home_folder.exists() else None
            if marker is not None:
                owner = marker.get("workspace_root")
                if (
                    isinstance(owner, str)
                    and not _same_path(owner, root)
                    and _holds_workspace(Path(owner), workspace_id)
                ):
                    raise CacheInUse(
                        "the cache folder on this computer belongs to another copy of this workspace",
                        details={"path": str(home_folder), "workspace_root": owner},
                    )
            source, target = in_workspace, home_folder
            ensure_private_dir(home_paths().workspace_caches)
        else:
            source, target = home_folder, in_workspace
        staging = None
        aside = None
        installed = False
        try:
            staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.moving-", dir=target.parent))
            files, size = _copy_tree(source, staging)
            if to == "home":
                _write_marker(staging, workspace_id, root)
            if target.exists():
                aside = staging / STALE_DIR_NAME / staging.name
                aside.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, aside)
            os.replace(staging, target)
            installed = True
            if to == "workspace":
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
        if source.exists():
            shutil.rmtree(source, ignore_errors=True)
    return CacheMoveResult(
        workspace_id=workspace_id, moved_from=source, moved_to=target, location=to, files=files, bytes=size
    )
