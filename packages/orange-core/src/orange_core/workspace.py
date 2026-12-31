"""Workspaces: creation, opening, transactions and the machine-level registry (ARCHITECTURE.md §3).

A :class:`Workspace` bundles the layout (:class:`~orange_core.paths.WorkspacePaths`), the validated
``orange.toml`` (:class:`~orange_core.config.ProjectConfig`), the authoritative event log
(:class:`~orange_core.events.EventStore`) and the projected state
(:class:`~orange_core.events.StateContainer`).

Writing
-------
All writes go through :meth:`Workspace.commit`, normally inside :meth:`Workspace.transaction`::

    with ws.transaction():
        pid = ws.allocate_display_id("P")          # "P0007", unique even across threads/processes
        if ws.state.points.get(...) ...            # read-your-writes consistent state
        ws.commit([NewEvent(type="point.created", actor=Actor.user(), subject=pid,
                            data={"display_id": pid, ...})])

The transaction holds the event-log lock (re-entrant ``RLock`` + cross-process file lock), so state
reads, display-id allocation and the append are consistent. ``commit`` appends, applies reducers,
updates the ``state.db`` mirror and — after the outermost transaction releases the lock — notifies
subscribers in ``seq`` order. Subscriber exceptions are logged, never raised.

Reading ``ws.state`` outside a transaction is fine for display purposes; values may change between
two reads while another thread commits.

Configuration
-------------
``ws.config`` follows ``orange.toml``: when a ``config.changed`` event written by another process
(or ``Workspace`` object) is projected, the file is re-read. :meth:`Workspace.save_config` re-reads the
file under the lock and refuses (:class:`~orange_core.config.ConfigConflict`) to overwrite changes
made by hand that were not loaded with :meth:`Workspace.reload_config` yet. A file whose
``schema_version`` is newer than this program switches the workspace to read-only on the spot
(plan §5.19), whichever way it is noticed.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib
import unicodedata
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

import filelock
from pydantic import BaseModel

from orange_core import __version__
from orange_core.cache_location import resolve_cache_dir
from orange_core.clock import utcnow
from orange_core.config import (
    SUPPORTED_SCHEMA_VERSION,
    ConfigConflict,
    ConfigError,
    ConfigNotFound,
    LocaleSection,
    ProjectConfig,
    ProjectSection,
    changed_keys,
    config_schema_version,
    has_config,
    read_toml,
    save_project_config,
    validate_project_config,
)
from orange_core.errors import ConflictError, NotFoundError, ReadOnlyWorkspace, ValidationFailed
from orange_core.events import (
    ENVELOPE_VERSION,
    Actor,
    Event,
    EventStore,
    NewEvent,
    Projector,
    StateContainer,
    load_all_slices,
)
from orange_core.events.store import probe_event_log_version
from orange_core.ids import format_display_id
from orange_core.paths import WorkspacePaths, home_paths

__all__ = [
    "ARTIFACTS_GITIGNORE_LINE",
    "PACKS_GITIGNORE_LINE",
    "PAPER_BUILD_GITIGNORE_LINE",
    "PAPER_EXPORT_GITIGNORE_LINE",
    "STORAGE_WARNING_CODES",
    "DuplicateWorkspaceId",
    "RegisteredWorkspace",
    "Workspace",
    "WorkspaceAmbiguous",
    "WorkspaceClosed",
    "WorkspaceExists",
    "WorkspaceFolderMissing",
    "WorkspaceFolderReplaced",
    "WorkspaceJobsActive",
    "WorkspaceNeedsMigration",
    "WorkspaceNotFound",
    "detect_storage_warnings",
    "ensure_gitignore_line",
    "ensure_not_a_copy",
    "folder_holds_workspace",
    "folder_replaced_by_other",
    "folder_workspace_id",
    "init_workspace",
    "is_listed_at",
    "list_registered_workspaces",
    "listed_folder",
    "match_registered_workspace",
    "open_workspace",
    "register_workspace",
    "relisting",
    "resolve_workspace",
    "same_folder",
    "still_holds",
    "unregister_workspace",
    "workspace_home_cache",
]

log = logging.getLogger(__name__)

ENV_STRICT_REDUCERS = "ORANGE_STRICT_REDUCERS"

Subscriber = Callable[[list[Event]], None]


class WorkspaceExists(ConflictError):
    code = "workspace.already_exists"


class WorkspaceNotFound(NotFoundError):
    code = "workspace.not_found"


class WorkspaceAmbiguous(ConflictError):
    """More than one registered workspace matches a path, name or id prefix."""

    code = "workspace.ambiguous"


class DuplicateWorkspaceId(ConflictError):
    """The folder has the ``workspace_id`` of the project at another folder that is still there: one is a
    copy of the other (``details``: ``workspace_id``, ``open_path`` the folder the id belongs to,
    ``requested_path``). ``orange workspace new-id`` makes the copy a project of its own."""

    code = "workspace.duplicate_id"


class WorkspaceFolderMissing(NotFoundError):
    """A project on the list was named, but its folder is gone (moved, deleted, drive not connected)."""

    code = "workspace.folder_missing"


class WorkspaceFolderReplaced(NotFoundError):
    """A project on the list was named, but its folder now holds another project."""

    code = "workspace.folder_replaced"


class WorkspaceNeedsMigration(ConflictError):
    """``orange.toml`` has an older ``schema_version``: run ``orange migrate`` (it backs up first)."""

    code = "workspace.needs_migration"


class WorkspaceJobsActive(ConflictError):
    """The operation (rollback, moving the cache) needs every job of the workspace to be finished
    (``details.jobs``: the active job ids; ``details.ids``: the same, as text for the message)."""

    code = "workspace.jobs_active"


class WorkspaceClosed(ConflictError):
    """A write on a :class:`Workspace` object that was closed (the server reopened the workspace, e.g.
    after moving its cache or a rollback): the request should simply be repeated."""

    code = "workspace.closed"


# ============================================================================================
# templates
# ============================================================================================

ORANGE_MD_TEMPLATE = """\
# ORANGE.md — notes for Orange's agents

This file is written **for the agents** that work in this project. Orange reads it at the start of
every task. Put here what the agents cannot infer from the files: background, constraints,
preferences, terminology, things to avoid. Keep it short and factual; edit it any time.

> 中文说明：这个文件是写给 Orange 的 agent 看的项目说明，每次任务开始时都会读取。
> 可以用中文或英文书写，随时修改。`AGENTS.md` 是它的别名，供其他编码 agent 使用。

## Project

- Name: {name}
- Research direction: see `direction/direction.md`

## Context and constraints

- (e.g. available compute, datasets you may or may not use, deadlines)

## Preferences

- (e.g. preferred methods, writing style, terms to use or avoid)
"""

AGENTS_MD_TEMPLATE = """\
# AGENTS.md

The instructions for AI agents working in this project live in [ORANGE.md](ORANGE.md).
Read that file first. (This file is an alias kept for tools that look for AGENTS.md.)
"""

#: Run artifacts (checkpoints, large outputs) stay out of the workspace's git history; ``run.json``
#: lists every artifact with its size and SHA-256, so they can still be verified.
ARTIFACTS_GITIGNORE_LINE = "experiments/*/runs/*/artifacts/"
#: Writing packages (``orange paper pack``) are derived from the workspace state and can always be
#: exported again, so the default destination stays out of the history too.
PACKS_GITIGNORE_LINE = "papers/packs/"
#: Paper build folders (``papers/<ID>/build/``) are rebuilt from the sources at every build.
PAPER_BUILD_GITIGNORE_LINE = "papers/*/build/"
#: Word exports are derived from the LaTeX sources and are regenerated on request.
PAPER_EXPORT_GITIGNORE_LINE = "papers/*/export/"
#: Registered data can be many GB (``orange data import``); ``data/MANIFEST.sha256`` and
#: ``data/DATASHEET.md`` stay tracked as the integrity record of what was there. An import copies into
#: a hidden staging folder in ``data/`` first, which a snapshot taken meanwhile must not commit either.
DATA_GITIGNORE_LINES = ("data/raw/", "data/processed/", "data/.orange-staging-*/")
#: Reproduction packages (``orange repro export``) are derived from the workspace and can be exported again.
REPRO_GITIGNORE_LINE = "results/repro/"

#: The lock of the project's own venue profiles (``orange_core.venues.own``).
PROFILES_LOCK_GITIGNORE_LINE = ".orange/venues/.profiles.lock"

GITIGNORE_LINES = [
    "# Orange workspace (written by `orange init`)",
    ".orange-cache/",
    ".orange/events/.lock",
    PROFILES_LOCK_GITIGNORE_LINE,
    "references/pdf/",
    "references/parsed/",
    "experiments/*/code/",
    ARTIFACTS_GITIGNORE_LINE,
    PACKS_GITIGNORE_LINE,
    PAPER_BUILD_GITIGNORE_LINE,
    PAPER_EXPORT_GITIGNORE_LINE,
    *DATA_GITIGNORE_LINES,
    REPRO_GITIGNORE_LINE,
    ".DS_Store",
]


def _write_gitignore(path: Path) -> None:
    """Create ``.gitignore`` or append the Orange lines that are missing from an existing one."""
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        present = {line.strip() for line in existing.splitlines()}
        missing = [line for line in GITIGNORE_LINES if line.strip() not in present]
        if missing:
            sep = "" if existing.endswith("\n") or not existing else "\n"
            path.write_text(existing + sep + "\n".join(missing) + "\n", encoding="utf-8")
    else:
        path.write_text("\n".join(GITIGNORE_LINES) + "\n", encoding="utf-8")


def ensure_gitignore_line(path: Path, line: str) -> bool:
    """Append ``line`` to ``.gitignore`` (created if missing) unless it is already there.

    Unlike ``_write_gitignore`` only this one line is added, so other default lines the user removed
    stay removed. Returns True when the file was changed.
    """
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if line.strip() in {x.strip() for x in existing.splitlines()}:
        return False
    sep = "" if existing.endswith("\n") or not existing else "\n"
    path.write_text(existing + sep + line + "\n", encoding="utf-8")
    return True


def _clean_env() -> dict[str, str]:
    """Minimal environment for subprocesses (plan §5.17 item 8: never pass Orange's secrets on)."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "TMPDIR", "SYSTEMROOT")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _git_init(root: Path) -> str:
    """Run ``git init``; returns ``initialized`` | ``existing`` | ``unavailable`` | ``failed``. Never raises.

    Only a repository rooted at ``root`` itself counts as ``existing``. A workspace created inside some
    other repository (a thesis repo, a dotfiles-tracked home directory …) gets its own nested
    repository, so Orange's automatic snapshots never land in the enclosing project's history.
    """
    if (root / ".git").exists():
        return "existing"
    exe = shutil.which("git")
    if exe is None:
        log.info("git not found; workspace %s created without version control", root)
        return "unavailable"
    try:
        subprocess.run(
            [exe, "init", "-q"], cwd=root, env=_clean_env(), check=True, capture_output=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("git init failed in %s: %s", root, exc)
        return "failed"
    return "initialized"


# ============================================================================================
# storage warnings
# ============================================================================================

#: Codes returned by :func:`detect_storage_warnings`; message keys are ``workspace.storage.<suffix>``.
STORAGE_WARNING_CODES = (
    "storage.icloud",
    "storage.dropbox",
    "storage.onedrive",
    "storage.google_drive",
    "storage.nutstore",
    "storage.network_fs",
    "storage.external_drive",
)

_SYNC_MARKERS: list[tuple[str, tuple[str, ...]]] = [
    ("storage.icloud", ("mobile documents", "com~apple~clouddocs", "icloud drive", "iclouddrive")),
    ("storage.dropbox", ("dropbox",)),
    ("storage.onedrive", ("onedrive",)),
    ("storage.google_drive", ("google drive", "googledrive", "my drive", "我的云端硬盘")),
    ("storage.nutstore", ("nutstore", "坚果云", "jianguoyun")),
]

NETWORK_FILESYSTEMS = frozenset(
    {
        "nfs", "nfs4", "smbfs", "cifs", "smb3", "afpfs", "webdav", "davfs", "fuse.davfs2", "sshfs",
        "fuse.sshfs", "fuse.rclone", "fuse.s3fs", "9p", "ceph", "fuse.ceph", "glusterfs",
        "fuse.glusterfs", "lustre", "gpfs", "beegfs", "afs", "ncpfs", "coda", "virtiofs",
    }
)  # fmt: skip

_DARWIN_MOUNT_RE = re.compile(r"^(?P<dev>.+?) on (?P<mnt>.+) \((?P<fs>[^,)]+)")

#: ``(mount_point, fstype)`` or ``(mount_point, fstype, device)``.
MountEntry = tuple[str, str] | tuple[str, str, str | None]
#: ``(mount_point, fstype, device) -> bool``: whether a mount is an external / removable drive.
ExternalProbe = Callable[[str, str, str | None], bool]

#: Filesystems of removable media (USB sticks, SD / CFexpress cards, drives shared with Windows).
_REMOVABLE_FILESYSTEMS = frozenset(
    {"exfat", "msdos", "vfat", "fat", "fat32", "ntfs", "ntfs3", "ufsd_ntfs", "tuxera_ntfs", "fuseblk"}
)


def _mount_table() -> list[tuple[str, str, str | None]]:
    """``[(mount_point, fstype, device)]`` for the running system, best effort (empty on failure)."""
    mounts: list[tuple[str, str, str | None]] = []
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/mounts", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 3:
                        mnt = parts[1].encode().decode("unicode_escape")  # \040 → space
                        mounts.append((mnt, parts[2], parts[0]))
        elif sys.platform == "darwin":
            out = subprocess.run(
                ["/sbin/mount"], capture_output=True, text=True, timeout=5, env=_clean_env(), check=False
            ).stdout
            for line in out.splitlines():
                m = _DARWIN_MOUNT_RE.match(line)
                if m:
                    mounts.append((m.group("mnt"), m.group("fs").strip(), m.group("dev")))
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        log.debug("could not read mount table: %s", exc)
    return mounts


def _containing_mount(path: Path, mounts: Sequence[MountEntry]) -> tuple[str, str, str | None] | None:
    """``(mount_point, fstype, device)`` of the longest mount point containing ``path``."""
    best: tuple[int, tuple[str, str, str | None]] | None = None
    text = str(path)
    for entry in mounts:
        mnt, fstype = entry[0], entry[1]
        device = entry[2] if len(entry) > 2 else None  # type: ignore[misc]
        prefix = mnt.rstrip("/")
        contains = prefix == "" or text == prefix or text.startswith(prefix + "/")
        if contains and (best is None or len(prefix) > best[0]):
            best = (len(prefix), (mnt, fstype, device))
    return best[1] if best else None


def _filesystem_type(path: Path, mounts: Sequence[MountEntry]) -> str | None:
    """fstype of the longest mount point containing ``path``."""
    found = _containing_mount(path, mounts)
    return found[1] if found else None


def _guess_external(mount_point: str, fstype: str, device: str | None) -> bool:
    """External drive judged from the mount alone (no system calls): ``/Volumes/<x>`` with a
    removable-media filesystem (macOS), or a mount under ``/media`` / ``/run/media`` (Linux)."""
    if mount_point.startswith("/Volumes/"):
        return fstype.lower() in _REMOVABLE_FILESYSTEMS
    return mount_point.startswith(("/media/", "/run/media/"))


@functools.lru_cache(maxsize=64)
def _darwin_disk_info(mount_point: str) -> dict[str, Any] | None:
    try:
        proc = subprocess.run(
            ["/usr/sbin/diskutil", "info", "-plist", mount_point],
            capture_output=True,
            timeout=5,
            env=_clean_env(),
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        info = plistlib.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError) as exc:
        log.debug("diskutil info %s failed: %s", mount_point, exc)
        return None
    return info if isinstance(info, dict) else None


def _linux_removable(device: str | None) -> bool:
    """A block device that sysfs marks removable or that hangs off a USB bus."""
    if not device or not device.startswith("/dev/"):
        return False
    try:
        name = os.path.basename(os.path.realpath(device))
        node = Path("/sys/class/block") / name
        if not node.exists():
            return False
        real = node.resolve()
        if "/usb" in str(real):
            return True
        for candidate in (real / "removable", real.parent / "removable"):
            if candidate.is_file() and candidate.read_text(encoding="ascii", errors="replace").strip() == "1":
                return True
    except OSError:
        return False
    return False


def _probe_external(mount_point: str, fstype: str, device: str | None) -> bool:
    """Ask the system whether a mount is an external or removable drive (never raises)."""
    if sys.platform == "darwin":
        if not mount_point.startswith("/Volumes/"):
            return False
        info = _darwin_disk_info(mount_point)
        if info is None:
            return _guess_external(mount_point, fstype, device)
        if info.get("Internal") is False:
            return True
        keys = ("RemovableMediaOrExternalDevice", "RemovableMedia", "Removable", "Ejectable")
        return any(bool(info.get(k)) for k in keys)
    if sys.platform.startswith("linux"):
        return _guess_external(mount_point, fstype, device) or _linux_removable(device)
    return False


def detect_storage_warnings(
    path: str | os.PathLike[str],
    *,
    mounts: Sequence[MountEntry] | None = None,
    is_external: ExternalProbe | None = None,
) -> list[str]:
    """Risky storage locations for a workspace (plan §5.1, §7): sync drives, network filesystems and
    external / removable drives.

    Returns codes from :data:`STORAGE_WARNING_CODES` (empty list = fine). ``mounts`` overrides the
    system mount table and ``is_external`` the external-drive probe (tests); with ``mounts`` given and
    no probe, external drives are judged from the mount alone (no ``diskutil`` / sysfs calls).
    """
    resolved = Path(path).expanduser().resolve()
    codes: list[str] = []
    components = [c.casefold() for c in resolved.parts]
    for code, markers in _SYNC_MARKERS:
        if any(c.startswith(m) for c in components for m in markers):
            codes.append(code)
    table = _mount_table() if mounts is None else mounts
    found = _containing_mount(resolved, table)
    if found is not None:
        mount_point, fstype, device = found
        if fstype.lower() in NETWORK_FILESYSTEMS:
            codes.append("storage.network_fs")
        else:
            probe = is_external or (_probe_external if mounts is None else _guess_external)
            try:
                external = probe(mount_point, fstype, device)
            except Exception:  # a probe must never break opening a workspace
                log.debug("external-drive probe failed for %s", mount_point, exc_info=True)
                external = False
            if external:
                codes.append("storage.external_drive")
    return codes


# ============================================================================================
# folder identity (cached by orange.toml stat signature)
# ============================================================================================

_WORKSPACE_ID_CACHE_MAX = 512
_workspace_id_cache_lock = threading.Lock()
_workspace_id_cache: dict[str, tuple[tuple[int, int, int, int, int], str | None]] = {}


def _probe_folder_workspace(root: str | os.PathLike[str]) -> tuple[bool, str | None]:
    """Return ``(has_toml, workspace_id)`` for ``root / "orange.toml"``.

    ``has_toml`` is False on any ``OSError`` from ``stat`` (missing folder, ``PermissionError``, dead
    mount, …) or when ``orange.toml`` is not a regular file. When ``has_toml`` is True, ``workspace_id``
    is ``project.workspace_id`` from the TOML (cached by ``(st_dev, st_ino, st_size, st_mtime_ns,
    st_ctime_ns)``), or ``None`` if it names no id. A file that cannot be read/parsed (a hand edit in
    progress) keeps the id it had when this process last read it, ``None`` if it never did.
    """
    toml_path = Path(root) / "orange.toml"
    try:
        st = os.stat(toml_path)
    except (OSError, ValueError):  # ValueError: a NUL character in a damaged registry entry
        return False, None
    if not stat.S_ISREG(st.st_mode):
        return False, None
    sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    key = str(toml_path)
    with _workspace_id_cache_lock:
        cached = _workspace_id_cache.get(key)
        if cached is not None and cached[0] == sig:
            return True, cached[1]
    try:
        with open(toml_path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return False, None
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        found_id = cached[1] if cached is not None else None
    else:
        project = data.get("project") if isinstance(data, dict) else None
        raw_id = project.get("workspace_id") if isinstance(project, dict) else None
        found_id = raw_id if isinstance(raw_id, str) and raw_id.strip() else None
    with _workspace_id_cache_lock:
        if len(_workspace_id_cache) >= _WORKSPACE_ID_CACHE_MAX and key not in _workspace_id_cache:
            _workspace_id_cache.clear()
        _workspace_id_cache[key] = (sig, found_id)
    return True, found_id


def folder_workspace_id(root: str | os.PathLike[str]) -> str | None:
    """The workspace id ``root / "orange.toml"`` names (``None`` without a readable one)."""
    return _probe_folder_workspace(root)[1]


def folder_holds_workspace(root: str | os.PathLike[str], workspace_id: str) -> bool:
    """True when ``root / "orange.toml"`` is a regular file and does not name a different id.

    A file that cannot be read or parsed, or names no id, counts as the same project (a hand edit in
    progress must not make an open project "missing"). Any ``OSError`` from ``stat`` (missing folder,
    ``PermissionError``, dead mount, …) returns ``False``.
    """
    has_toml, found_id = _probe_folder_workspace(root)
    return has_toml and (found_id is None or found_id == workspace_id)


def folder_replaced_by_other(root: str | os.PathLike[str], workspace_id: str) -> bool:
    """True when ``root / "orange.toml"`` is a regular file and names a different workspace id."""
    has_toml, found_id = _probe_folder_workspace(root)
    return has_toml and found_id is not None and found_id != workspace_id


# ============================================================================================
# registry (~/.orange/workspaces.json)
# ============================================================================================


class RegisteredWorkspace(BaseModel):
    id: str
    path: str
    name: str | None = None
    last_opened: datetime | None = None

    @property
    def exists(self) -> bool:
        return folder_holds_workspace(self.path, self.id)


def _registry_file() -> Path:
    return home_paths().workspaces_json


@contextmanager
def _registry_locked() -> Iterator[Path]:
    path = _registry_file()
    with filelock.FileLock(str(path) + ".lock", timeout=30):
        yield path


def _read_registry(path: Path, *, repair: bool = False) -> dict[str, dict[str, Any]]:
    """Read the registry; a corrupt file reads as empty and, with ``repair`` (caller holds the registry
    lock), is moved aside to ``workspaces.json.corrupt-<time>`` so the next write starts clean."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        if repair:
            backup = path.with_name(f"{path.name}.corrupt-{utcnow():%Y%m%dT%H%M%S}")
            log.warning("workspace registry %s is corrupt (%s); moved to %s", path, exc, backup)
            path.replace(backup)
        else:
            log.warning("workspace registry %s is corrupt (%s)", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _write_registry(path: Path, data: dict[str, dict[str, Any]]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".workspaces.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def same_folder(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    """Whether two paths name one folder: the same resolved path, or the same folder on disk under two
    spellings (a file system that ignores case, a second mount point)."""
    left, right = _safe_resolve_path(a), _safe_resolve_path(b)
    if left is None or right is None:
        return False
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


def still_holds(root: str | os.PathLike[str], workspace_id: str) -> bool:
    """:func:`folder_holds_workspace`, but a folder that is there and cannot be read counts as holding the
    project: nobody can tell that it was moved."""
    if folder_holds_workspace(root, workspace_id):
        return True
    try:
        os.stat(Path(root) / "orange.toml")
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return False
    except OSError:
        return True
    return False


def _refuse_copy(data: Mapping[str, Any], workspace_id: str, path: Path) -> None:
    entry = data.get(workspace_id)
    listed = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(listed, str) or same_folder(listed, path) or not still_holds(listed, workspace_id):
        return
    raise DuplicateWorkspaceId(
        f"two folders have the workspace id {workspace_id}",
        details={"workspace_id": workspace_id, "open_path": listed, "requested_path": str(path)},
    )


def ensure_not_a_copy(workspace_id: str, path: Path) -> None:
    """Raise :class:`DuplicateWorkspaceId` when the registry lists ``workspace_id`` at another folder that
    still holds it.

    A workspace id is copied with its folder, so it names one project only as long as one folder has it.
    The folder on the list keeps it; ``path`` may take it over only when that folder is gone or holds
    another project (the project was moved)."""
    _refuse_copy(_read_registry(_registry_file()), workspace_id, path)


def _registry_entry(path: Path, name: str | None) -> dict[str, Any]:
    return {"path": str(path), "name": name, "last_opened": utcnow().isoformat()}


def register_workspace(workspace_id: str, path: Path, name: str | None) -> None:
    """Add or update a registry entry (``last_opened`` = now). A copy never takes the entry of the original
    (:func:`ensure_not_a_copy`), and a folder is never listed under an id that its ``orange.toml`` does not
    have (any more): :class:`WorkspaceNotFound`."""
    with _registry_locked() as reg:
        if folder_replaced_by_other(path, workspace_id):
            raise WorkspaceNotFound(
                f"the folder no longer holds the workspace {workspace_id}",
                details={"workspace_id": workspace_id, "path": str(path), "missing": True},
            )
        data = _read_registry(reg, repair=True)
        _refuse_copy(data, workspace_id, path)
        data[workspace_id] = _registry_entry(path, name)
        _write_registry(reg, data)


def listed_folder(workspace_id: str) -> str | None:
    """The folder that the registry has for ``workspace_id``, which may be gone."""
    entry = _read_registry(_registry_file()).get(workspace_id)
    path = entry.get("path") if isinstance(entry, dict) else None
    return path if isinstance(path, str) else None


def is_listed_at(workspace_id: str, path: str | os.PathLike[str]) -> bool:
    """Whether the registry lists ``workspace_id`` at this very folder."""
    listed = listed_folder(workspace_id)
    return listed is not None and same_folder(listed, path)


@contextmanager
def relisting() -> Iterator[Callable[[str, Path, str | None], None]]:
    """Lock the registry while a folder gets another id, so that no other process lists it under its old id
    between a check and the change; the function yielded enters it under the new one. When only that entry
    cannot be written, the change stands: the folder is listed when it is opened next.
    Take the event-log lock (:meth:`Workspace.transaction`) first, never inside."""
    with _registry_locked() as reg:

        def enlist(workspace_id: str, path: Path, name: str | None) -> None:
            try:
                data = _read_registry(reg, repair=True)
                data[workspace_id] = _registry_entry(path, name)
                _write_registry(reg, data)
            except OSError as exc:
                log.warning("cannot add %s (%s) to the workspace list: %s", workspace_id, path, exc)

        yield enlist


def _rename_listed(workspace_id: str, path: Path, name: str) -> None:
    """The list shows, and ``--workspace`` finds, a project by its present name."""
    try:
        with _registry_locked() as reg:
            data = _read_registry(reg, repair=True)
            entry = data.get(workspace_id)
            if entry is not None and entry.get("name") != name and same_folder(str(entry.get("path")), path):
                entry["name"] = name
                _write_registry(reg, data)
    except (OSError, filelock.Timeout) as exc:  # the name is saved; the list follows at the next opening
        log.warning("cannot update the name of %s in the workspace list: %s", workspace_id, exc)


def unregister_workspace(workspace_id: str) -> bool:
    with _registry_locked() as reg:
        data = _read_registry(reg, repair=True)
        if data.pop(workspace_id, None) is None:
            return False
        _write_registry(reg, data)
        return True


def list_registered_workspaces() -> list[RegisteredWorkspace]:
    """Registered workspaces, most recently opened first (entries whose folder vanished included)."""
    data = _read_registry(_registry_file())
    items = []
    for wid, entry in data.items():
        try:
            items.append(
                RegisteredWorkspace(id=wid, **{k: entry.get(k) for k in ("path", "name", "last_opened")})
            )
        except (TypeError, ValueError):
            log.warning("ignoring malformed registry entry %s", wid)
    epoch = datetime.min.replace(tzinfo=utcnow().tzinfo)
    return sorted(items, key=lambda w: w.last_opened or epoch, reverse=True)


def workspace_home_cache(workspace_id: str) -> Path | None:
    """Relocated cache folder ``~/.orange/workspaces/<id>/`` when it exists on disk, else ``None``."""
    cache = home_paths(create=False).workspace_cache(workspace_id)
    return cache if cache.is_dir() else None


def _safe_resolve_path(path: str | os.PathLike[str]) -> Path | None:
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _ambiguous_workspace(query: str, matches: Sequence[RegisteredWorkspace]) -> WorkspaceAmbiguous:
    structured = [{"id": w.id, "name": w.name or Path(w.path).name, "path": w.path} for w in matches]
    readable = "; ".join(f"{c['name']} — {c['path']} ({c['id']})" for c in structured)
    return WorkspaceAmbiguous(
        f"more than one workspace matches {query!r}: {readable}",
        details={"query": query, "candidates": readable, "matches": structured},
    )


def _match_name_or_prefix(
    text: str, registered: Sequence[RegisteredWorkspace]
) -> RegisteredWorkspace | None:
    """The entry with this unique name or unique id prefix (>= 4 chars); :class:`WorkspaceAmbiguous` when
    several match, ``None`` when none does."""
    norm_text = unicodedata.normalize("NFC", text)
    matches = [
        w
        for w in registered
        if unicodedata.normalize("NFC", w.name or Path(w.path).name) == norm_text
    ]
    if not matches and len(text) >= 4:
        matches = [w for w in registered if w.id.startswith(text)]
    if len(matches) > 1:
        raise _ambiguous_workspace(text, matches)
    return matches[0] if matches else None


def match_registered_workspace(id_or_path: str | os.PathLike[str]) -> RegisteredWorkspace:
    """Registered workspace matching ``id_or_path``: exact id, resolved path (even when the folder no
    longer exists), unique name, or unique id prefix (>= 4 chars). Raises :class:`WorkspaceAmbiguous`
    when path, name or prefix matches several entries, and :class:`WorkspaceNotFound` otherwise."""
    text = os.fspath(id_or_path)
    if not text.strip():
        raise WorkspaceNotFound(f"no workspace matches {text!r}", details={"query": text})
    registered = list_registered_workspaces()
    for w in registered:
        if w.id == text:
            return w
    target_path = _safe_resolve_path(text)
    if target_path is not None:
        by_path = [w for w in registered if _safe_resolve_path(w.path) == target_path]
        if not by_path:
            try:
                target_exists = target_path.exists()
            except OSError:
                target_exists = False
            if target_exists:
                by_path = [w for w in registered if same_folder(target_path, w.path)]
        if len(by_path) == 1:
            return by_path[0]
        if len(by_path) > 1:
            raise _ambiguous_workspace(text, by_path)
    entry = _match_name_or_prefix(text, registered)
    if entry is None:
        raise WorkspaceNotFound(f"no workspace matches {text!r}", details={"query": text})
    return entry


def _registered_root(entry: RegisteredWorkspace) -> Path:
    """The folder of a registry entry, only while it holds that project."""
    if entry.exists:
        return Path(entry.path)
    details = {"workspace_id": entry.id, "name": entry.name or Path(entry.path).name, "path": entry.path}
    if not folder_replaced_by_other(entry.path, entry.id):
        raise WorkspaceFolderMissing(
            f"the folder of workspace {entry.id!r} cannot be found", details=details
        )
    project: Any = None
    try:
        project = read_toml(Path(entry.path) / "orange.toml").get("project")
    except (OSError, ConfigError, ConfigNotFound):
        pass
    other = project.get("name") if isinstance(project, dict) else None
    raise WorkspaceFolderReplaced(
        f"the folder of workspace {entry.id!r} holds another project",
        details={**details, "other_name": str(other or Path(entry.path).name)},
    )


def resolve_workspace(id_or_path: str | os.PathLike[str]) -> Path:
    """Workspace root for a registry id, a path, a unique registered name, or a unique id prefix (≥ 4 chars).

    An entry of the list is used only while its folder holds that project: :class:`WorkspaceFolderMissing`
    or :class:`WorkspaceFolderReplaced` otherwise, so ``-w <id>`` never works on the project that took the
    place of the one named. Several matches raise :class:`WorkspaceAmbiguous`."""
    text = os.fspath(id_or_path)
    registered = list_registered_workspaces()
    for w in registered:
        if w.id == text:
            return _registered_root(w)
    candidate = Path(text).expanduser()
    if has_config(candidate):
        return candidate.resolve()
    entry = _match_name_or_prefix(text, registered)
    if entry is None:
        raise WorkspaceNotFound(f"no workspace matches {text!r}", details={"query": text})
    return _registered_root(entry)


# ============================================================================================
# Workspace
# ============================================================================================


def _strict_default(strict: bool | None) -> bool:
    if strict is not None:
        return strict
    return os.environ.get(ENV_STRICT_REDUCERS, "").lower() in {"1", "true", "yes"}


class Workspace:
    """An opened workspace. Create with :func:`init_workspace` or :func:`open_workspace`."""

    def __init__(
        self,
        root: Path,
        config: ProjectConfig,
        *,
        read_only: bool = False,
        strict_reducers: bool = False,
        cache_root: Path | None = None,
    ):
        self.root = root
        cache = cache_root or resolve_cache_dir(root, config.project.workspace_id, adopt=not read_only)
        self.paths = WorkspacePaths(root, cache_root=cache)
        self.config = config
        self.read_only = read_only
        self.read_only_reason: str | None = "schema" if read_only else None
        """Why the workspace is read-only: ``schema`` (newer orange.toml) or ``events`` (newer event log)."""
        self._closed = False
        self._schema_version_seen = config.schema_version
        self._event_version_seen = ENVELOPE_VERSION
        # signature of the orange.toml that ``config`` reflects (see :meth:`config_file_changed`)
        self._config_sig: tuple[int, int, int] | None = self._config_file_signature()
        self.events = EventStore(self.paths.events_dir, read_only=read_only)
        self._projector = Projector(
            self.events, None if read_only else self.paths.state_db, strict=strict_reducers
        )
        # Replays without the lock, then catches up and syncs state.db under it (see Projector.load).
        self.state: StateContainer = self._projector.load()
        self._log_generation = self.events.generation
        self._txn_depth = 0
        self._txn_owner: int | None = None
        self._reserved: dict[str, int] = {}
        self._read_lock = threading.Lock()
        self._subscribers: list[Subscriber] = []
        self._subscribers_lock = threading.Lock()
        self._pending: deque[list[Event]] = deque()
        self._notify_lock = threading.RLock()
        self._tls = threading.local()
        self._storage_warnings: list[str] | None = None

    # --- identity -----------------------------------------------------------------------------
    @property
    def id(self) -> str:
        return self.config.project.workspace_id

    @property
    def name(self) -> str:
        return self.config.project.name

    def folder_present(self) -> bool:
        """True when ``self.root`` still holds this workspace (not gone, unreadable, or replaced)."""
        return folder_holds_workspace(self.root, self.id)

    @property
    def storage_warnings(self) -> list[str]:
        """:func:`detect_storage_warnings` for this workspace (computed once)."""
        if self._storage_warnings is None:
            self._storage_warnings = detect_storage_warnings(self.root)
        return self._storage_warnings

    def __repr__(self) -> str:
        flag = " read-only" if self.read_only else ""
        return f"<Workspace {self.name!r} {self.id} at {self.root}{flag}>"

    def __enter__(self) -> Workspace:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def closed(self) -> bool:
        """True after :meth:`close`: writes raise :class:`WorkspaceClosed` (SSE streams end on it)."""
        return self._closed

    def close(self) -> None:
        """Close the workspace: later writes raise :class:`WorkspaceClosed` and ``state.db`` is no longer
        written through this object (after a cache move it must not recreate files at the old place).
        Taken under the write lock so a commit in flight on another thread finishes first; if the lock
        cannot be had (timeout), the object is closed anyway."""

        def shut() -> None:
            self._closed = True
            self._projector.detach_mirror()

        try:  # no lock file is created in a folder that is gone, unreadable or another project's
            use_read_lock = self.read_only or not self.folder_present() or not self.paths.events_dir.is_dir()
        except OSError:
            use_read_lock = True
        try:
            with self._read_lock if use_read_lock else self.events.locked():
                shut()
        except Exception:  # never let closing fail (e.g. the event-log lock timed out)
            log.warning("workspace %s: closing without the write lock", self.root, exc_info=True)
            shut()

    # --- transactions -------------------------------------------------------------------------
    def ensure_writable(self) -> None:
        """Raise :class:`ReadOnlyWorkspace` if this workspace is read-only (public for other modules)."""
        self._ensure_writable()

    def _ensure_writable(self) -> None:
        if self._closed:
            raise WorkspaceClosed(
                "this workspace was closed (it was reopened by Orange); try again",
                details={"path": str(self.root)},
            )
        if self.read_only:
            if self.read_only_reason == "events":
                raise ReadOnlyWorkspace(
                    "this workspace's event log was written by a newer Orange; upgrade Orange to modify it",
                    details={
                        "event_version": self._event_version_seen,
                        "supported_event_version": ENVELOPE_VERSION,
                        "path": str(self.root),
                    },
                )
            raise ReadOnlyWorkspace(
                "this workspace was written by a newer Orange; upgrade Orange to modify it",
                details={
                    "schema_version": self._schema_version_seen,
                    "supported": SUPPORTED_SCHEMA_VERSION,
                    "path": str(self.root),
                },
            )

    def _enter_read_only(self, reason: str, version: int) -> None:
        """A newer Orange bumped a format version while we had the workspace open (plan §5.19):
        ``reason`` is ``schema`` (orange.toml) or ``events`` (the event log's envelope ``v``)."""
        if reason == "events":
            self._event_version_seen = max(self._event_version_seen, version)
            self.events.note_newer_version(version)
        else:
            self._schema_version_seen = max(self._schema_version_seen, version)
        if self.read_only:
            return
        if reason == "events":
            log.warning(
                "workspace %s: event log now has envelope v%s > %s (written by a newer Orange); "
                "switching to read-only",
                self.root,
                version,
                ENVELOPE_VERSION,
            )
        else:
            log.warning(
                "workspace %s: orange.toml now has schema_version %s > %s (written by a newer Orange); "
                "switching to read-only",
                self.root,
                version,
                SUPPORTED_SCHEMA_VERSION,
            )
        self.read_only = True
        self.read_only_reason = reason
        self.events.read_only = True
        self._projector.detach_mirror()

    @property
    def read_only_event_version(self) -> int:
        """The newer event envelope ``v`` that made the workspace read-only (``ENVELOPE_VERSION`` when
        the log is not the reason). Recorded even when the offending line was never indexed."""
        return self._event_version_seen

    def _read_disk_config(self) -> ProjectConfig:
        """``orange.toml`` as it is on disk now. A newer ``schema_version`` switches the workspace to
        read-only (and raises :class:`ReadOnlyWorkspace` if this version cannot even parse the file)."""
        path = self.paths.orange_toml
        raw = read_toml(path)
        version = config_schema_version(raw, path)
        if version <= SUPPORTED_SCHEMA_VERSION:
            return validate_project_config(raw, path)
        self._enter_read_only("schema", version)
        try:
            return validate_project_config(raw, path)
        except ConfigError as exc:
            raise ReadOnlyWorkspace(
                "this workspace needs a newer Orange (its orange.toml cannot be read by this version)",
                details={"schema_version": version, "supported": SUPPORTED_SCHEMA_VERSION, **exc.details},
            ) from exc

    def _config_file_signature(self) -> tuple[int, int, int] | None:
        """``(inode, mtime_ns, size)`` of ``orange.toml`` (``None`` when it cannot be stat'ed)."""
        try:
            st = os.stat(self.paths.orange_toml)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def config_file_changed(self) -> bool:
        """Whether ``orange.toml`` on disk differs from the version :attr:`config` was last loaded from,
        saved as or followed to (plan §5.1: the file is user-editable). Cheap (one ``stat``), never
        raises; a missing file is not a change. A hand edit is taken in with :meth:`reload_config` -
        the local server does so on the next request; :meth:`mark_config_file_seen` skips a version
        that could not be read until the file changes again."""
        sig = self._config_file_signature()
        return sig is not None and sig != self._config_sig

    def mark_config_file_seen(self) -> None:
        """Treat the current ``orange.toml`` as seen without taking it in (it could not be read: it is
        not retried until it changes again; :attr:`config` keeps the last valid settings)."""
        self._config_sig = self._config_file_signature()

    def _follow_config_file(self) -> None:
        """A ``config.changed`` event was projected: pick up the file another writer saved."""
        sig = self._config_file_signature()
        try:
            self.config = self._read_disk_config()
            self._config_sig = sig
        except ReadOnlyWorkspace:
            pass  # already switched to read-only; keep the last config this version could read
        except (ConfigError, ConfigNotFound) as exc:
            log.warning(
                "workspace %s: could not re-read orange.toml after config.changed: %s", self.root, exc
            )

    @property
    def in_transaction(self) -> bool:
        """True if the current thread is inside :meth:`transaction`."""
        return self._txn_owner == threading.get_ident()

    @contextmanager
    def transaction(self) -> Iterator[Workspace]:
        """Hold the workspace write lock (re-entrant). On entry, events appended by other processes are
        projected first so state and display counters are current. Notifications are delivered after
        the outermost transaction exits (even if the block raised after committing)."""
        self._ensure_writable()
        if folder_replaced_by_other(self.root, self.id):  # before the lock: nothing is written there
            raise WorkspaceNotFound(
                f"workspace {self.id!r} folder at {self.root} now holds another project",
                details={"path": str(self.root), "workspace_id": self.id, "missing": True},
            )
        outer = False
        try:
            with self.events.locked():
                self._ensure_writable()
                outer = self._txn_depth == 0
                if outer:
                    self._txn_owner = threading.get_ident()
                self._txn_depth += 1
                try:
                    if outer:
                        self._refresh_locked()
                        # the refresh may have switched to read-only (a newer event log): do not run the block
                        self._ensure_writable()
                    yield self
                finally:
                    self._txn_depth -= 1
                    if outer:
                        self._reserved.clear()
                        self._txn_owner = None
        finally:
            if outer:
                self._drain_notifications()

    def _refresh_locked(self) -> list[Event]:
        try:
            applied = self._projector.catch_up(self.state)
            if self.events.generation != self._log_generation:
                # The log shrank or was replaced underneath us: replay from scratch and follow orange.toml
                # (the folder may now be another copy of the same workspace).
                log.warning("workspace %s: the event log was rewritten; replaying it", self.root)
                self._log_generation = self.events.generation
                self.state = self._projector.rebuild()
                self._follow_config_file()
                self._check_event_version()
                return []
        except ReadOnlyWorkspace as exc:
            # An unparseable line written by a newer Orange (EventStore._parse): switch to read-only and
            # keep the state at the last readable event. Any other ReadOnlyWorkspace propagates.
            version = exc.details.get("event_version")
            if not isinstance(version, int):
                raise
            self._enter_read_only("events", version)
            return []
        if applied:
            # Subscribers get their own copies: a subscriber mutating ``event.data`` must not reach
            # objects that reducers may have stored in the projection.
            self._pending.append([e.model_copy(deep=True) for e in applied])
            if any(e.type in ("config.changed", "workspace.rolled_back") for e in applied):
                self._follow_config_file()  # a rollback restored orange.toml with the files
        self._check_event_version()
        return applied

    def _check_event_version(self) -> None:
        """A newer event appended by another process (seen on refresh / transaction) switches the
        workspace to read-only, exactly like a newer orange.toml (plan §5.19). The caller has just
        refreshed, so read the indexed value without scanning again."""
        version = self.events.indexed_event_version
        if version > ENVELOPE_VERSION:
            self._enter_read_only("events", version)

    def refresh(self) -> list[Event]:
        """Project events appended by other processes / ``Workspace`` objects; returns them (and notifies)."""
        if not self.folder_present():  # gone or another project's: do not read it, or lock in it
            return []
        if self.read_only:
            with self._read_lock:
                if self.closed:
                    return []
                applied = self._refresh_locked()
        else:
            with self.events.locked():
                if self.closed:
                    return []
                applied = self._refresh_locked()
        self._drain_notifications()
        return applied

    def allocate_display_id(self, prefix: str) -> str:
        """Next display id (``P0007``) for ``prefix``. Must be called inside :meth:`transaction`; ids
        allocated in one transaction are distinct even before they are committed. An id that is never
        committed is simply reused by the next transaction."""
        self._ensure_writable()
        if not self.in_transaction:
            raise RuntimeError("allocate_display_id() must be called inside `with workspace.transaction():`")
        counters: dict[str, int] = self.state.counters
        number = max(counters.get(prefix, 0), self._reserved.get(prefix, 0)) + 1
        display_id = format_display_id(prefix, number)
        self._reserved[prefix] = number
        return display_id

    def commit(self, new_events: NewEvent | Iterable[NewEvent]) -> list[Event]:
        """Append events, project them, mirror to ``state.db`` and (after the lock is released) notify
        subscribers. Returns one :class:`Event` per input (idempotent duplicates return the earlier event)."""
        batch = [new_events] if isinstance(new_events, NewEvent) else list(new_events)
        self._ensure_writable()
        if not batch:
            return []
        with self.transaction():
            written = self.events.append(batch)
            self._refresh_locked()
            return written

    # --- subscriptions ------------------------------------------------------------------------
    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        """Call ``callback(events)`` after every commit / refresh that projected new events.

        Callbacks run synchronously in the committing thread, after the lock is released, in ``seq``
        order across threads. Keep them quick (e.g. hand off to a queue). Returns an unsubscribe function.
        """
        with self._subscribers_lock:
            self._subscribers = [*self._subscribers, callback]

        def unsubscribe() -> None:
            with self._subscribers_lock:
                self._subscribers = [s for s in self._subscribers if s is not callback]

        return unsubscribe

    def _drain_notifications(self) -> None:
        if self.in_transaction or getattr(self._tls, "draining", False):
            return  # the outermost transaction / the running drain loop will deliver
        with self._notify_lock:
            self._tls.draining = True
            try:
                while self._pending:
                    batch = self._pending.popleft()
                    for callback in self._subscribers:
                        try:
                            callback(batch)
                        except Exception:
                            log.exception("workspace subscriber %r failed", callback)
            finally:
                self._tls.draining = False

    # --- configuration ------------------------------------------------------------------------
    def save_config(self, new_config: ProjectConfig, *, actor: Actor | None = None) -> list[Event]:
        """Write ``orange.toml`` and commit ``config.changed`` (no-op if nothing changed).

        Under the lock the file is re-read first: changes saved by other Orange processes are already
        reflected in ``self.config`` (they arrive as ``config.changed`` events), but a hand edit that
        was not loaded with :meth:`reload_config` raises :class:`~orange_core.config.ConfigConflict`
        instead of being overwritten. A file with a newer ``schema_version`` switches the workspace
        to read-only and raises :class:`~orange_core.errors.ReadOnlyWorkspace`.
        """
        self._ensure_writable()
        if not isinstance(new_config, ProjectConfig):
            raise TypeError("save_config() expects a ProjectConfig")
        with self.transaction():
            try:
                on_disk: ProjectConfig | None = self._read_disk_config()
            except ConfigNotFound:
                on_disk = None  # deleted: writing it again restores it
            self._ensure_writable()
            old = self.config
            if on_disk is not None:
                drift = changed_keys(old, on_disk)
                if drift:
                    raise ConfigConflict(
                        "orange.toml was changed on disk since it was loaded; reload it before saving",
                        details={"path": str(self.paths.orange_toml), "keys": drift},
                    )
            if new_config.project.workspace_id != old.project.workspace_id:
                raise ValidationFailed(
                    "project.workspace_id cannot be changed", details={"key": "project.workspace_id"}
                )
            if new_config.schema_version > SUPPORTED_SCHEMA_VERSION:
                raise ValidationFailed(
                    "schema_version is newer than this program supports",
                    details={
                        "schema_version": new_config.schema_version,
                        "supported": SUPPORTED_SCHEMA_VERSION,
                    },
                )
            keys = changed_keys(old, new_config)
            if not keys:
                return []
            save_project_config(self.paths.orange_toml, new_config)
            self.config = new_config
            self._config_sig = self._config_file_signature()
            events = self.commit(self._config_changed_event(keys, "api", actor))
            if "project.name" in keys:
                _rename_listed(self.id, self.root, self.name)
            return events

    def reload_config(self, *, actor: Actor | None = None) -> list[str]:
        """Re-read ``orange.toml`` after a manual edit; commits ``config.changed`` (source ``file``) if it
        differs. Returns the changed dotted keys.

        A file whose ``schema_version`` is newer than this program switches the workspace to read-only
        (nothing is committed), exactly as :func:`open_workspace` would open it.
        """
        if self.read_only:
            with self._read_lock:
                sig = self._config_file_signature()
                new_config = self._read_disk_config()
                keys = changed_keys(self.config, new_config)
                self.config = new_config
                self._config_sig = sig
                return keys
        with self.transaction():
            sig = self._config_file_signature()  # before reading: a later edit is seen as a change
            new_config = self._read_disk_config()
            if new_config.project.workspace_id != self.config.project.workspace_id:
                raise ValidationFailed(
                    "project.workspace_id cannot be changed", details={"key": "project.workspace_id"}
                )
            keys = changed_keys(self.config, new_config)
            self.config = new_config
            self._config_sig = sig
            if keys and not self.read_only:
                self.commit(self._config_changed_event(keys, "file", actor))
                if "project.name" in keys:
                    _rename_listed(self.id, self.root, self.name)
            return keys

    def _config_changed_event(self, keys: list[str], source: str, actor: Actor | None) -> NewEvent:
        data: dict[str, Any] = {"changed": keys, "source": source}
        if "project.name" in keys:
            data["name"] = self.config.project.name
        return NewEvent(type="config.changed", actor=actor or Actor.system(), subject=self.id, data=data)

    # --- projection ---------------------------------------------------------------------------
    def rebuild_state(self) -> StateContainer:
        """Replay the log and rewrite ``state.db`` in one transaction (``orange doctor --rebuild``)."""
        with self.transaction() if not self.read_only else nullcontext():
            self.state = self._projector.rebuild()
            self._log_generation = self.events.generation
        return self.state

    def query_entities(self, kind: str, status: str | None = None) -> list[dict[str, Any]]:
        """Rows of the ``state.db`` mirror (``[]`` for read-only workspaces, which keep no mirror)."""
        return self._projector.query(kind, status)


# ============================================================================================
# init / open
# ============================================================================================


def _refuse_existing_workspace(root: Path, paths: WorkspacePaths) -> None:
    if paths.orange_toml.exists():
        raise WorkspaceExists(f"{root} already contains an Orange workspace", details={"path": str(root)})
    if paths.events_dir.is_dir() and any(paths.events_dir.glob("*.jsonl")):
        raise WorkspaceExists(
            f"{root} has an Orange event log but no orange.toml; restore orange.toml instead of re-initialising",
            details={"path": str(root)},
        )


def init_workspace(
    path: str | os.PathLike[str],
    name: str | None = None,
    locale: str = "en",
    git: bool = True,
    *,
    actor: Actor | None = None,
    strict_reducers: bool | None = None,
    register: bool = True,
) -> Workspace:
    """Create a workspace at ``path`` (the directory may exist and contain other files).

    Refuses a directory that already holds ``orange.toml`` (or an event log). Creates the §5.1
    layout, ``orange.toml``, ``ORANGE.md``, ``AGENTS.md``, ``.gitignore``; runs ``git init`` when
    ``git`` is true and git is installed (never fails because of git); commits
    ``workspace.initialized``; registers the workspace in ``~/.orange/workspaces.json``.
    """
    root = Path(path).expanduser().resolve()
    paths = WorkspacePaths(root)
    _refuse_existing_workspace(root, paths)  # fast path: fail before creating anything
    if root.exists() and not root.is_dir():
        raise ValidationFailed(f"{root} is not a directory", details={"path": str(root)})
    try:
        config = ProjectConfig(
            project=ProjectSection(name=name or root.name or "Untitled project"),
            locale=LocaleSection(ui_locale=locale, agent_language=locale),  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc), details={"locale": locale}) from exc

    root.mkdir(parents=True, exist_ok=True)
    load_all_slices()
    # The event-log lock makes check-and-create atomic: of two concurrent inits of one folder (a
    # double-submitted form, CLI + server) exactly one succeeds, the other raises WorkspaceExists.
    with EventStore(paths.events_dir).locked():
        _refuse_existing_workspace(root, paths)
        paths = WorkspacePaths(root, cache_root=resolve_cache_dir(root, config.project.workspace_id))
        paths.ensure_layout()
        save_project_config(paths.orange_toml, config)
        if not paths.orange_md.exists():
            paths.orange_md.write_text(ORANGE_MD_TEMPLATE.format(name=config.project.name), encoding="utf-8")
        if not paths.agents_md.exists():
            paths.agents_md.write_text(AGENTS_MD_TEMPLATE, encoding="utf-8")
        _write_gitignore(paths.gitignore)
        git_status = _git_init(root) if git else "skipped"

        ws = Workspace(root, config, strict_reducers=_strict_default(strict_reducers))
        ws.commit(
            NewEvent(
                type="workspace.initialized",
                actor=actor or Actor.system("init"),
                subject=ws.id,
                data={
                    "workspace_id": ws.id,
                    "name": config.project.name,
                    "locale": locale,
                    "schema_version": config.schema_version,
                    "orange_version": __version__,
                    "git": git_status,
                },
            )
        )
    if register:
        register_workspace(ws.id, root, ws.name)
    return ws


def open_workspace(
    path: str | os.PathLike[str],
    *,
    strict_reducers: bool | None = None,
    register: bool = True,
    cache_root: Path | None = None,
) -> Workspace:
    """Open an existing workspace: validate ``orange.toml``, import slice modules, replay the log.

    A workspace whose ``schema_version`` is newer than this program opens **read-only** (writes raise
    :class:`~orange_core.errors.ReadOnlyWorkspace`, no cache files are written); an older one raises
    :class:`WorkspaceNeedsMigration` (``orange migrate`` backs it up and migrates it, plan §5.19). The cache
    is used where it lives (``<root>/.orange-cache`` or a relocated ``~/.orange/workspaces/<id>/``), or in
    ``cache_root``: the workspace's own cache is then neither opened nor created. With ``register`` a copy of a
    listed workspace is refused (:class:`DuplicateWorkspaceId`).
    """
    root = Path(path).expanduser().resolve()
    paths = WorkspacePaths(root)
    if not has_config(root):
        raise WorkspaceNotFound(
            f"{root} is not an Orange workspace (no orange.toml)", details={"path": str(root)}
        )
    raw = read_toml(paths.orange_toml)
    version = config_schema_version(raw, paths.orange_toml)
    if version < SUPPORTED_SCHEMA_VERSION:
        raise WorkspaceNeedsMigration(
            f"{root} was written by an older Orange (format {version}; this version uses "
            f"{SUPPORTED_SCHEMA_VERSION}); run `orange migrate` in it (Orange backs it up first)",
            details={"schema_version": version, "supported": SUPPORTED_SCHEMA_VERSION, "path": str(root)},
        )
    read_only = version > SUPPORTED_SCHEMA_VERSION
    reason: str | None = "schema" if read_only else None
    event_version = probe_event_log_version(paths.events_dir)
    if not read_only and event_version > ENVELOPE_VERSION:
        read_only = True
        reason = "events"
    try:
        config = validate_project_config(raw, paths.orange_toml)
        if "workspace_id" not in raw.get("project", {}):  # the default is a new random id at every opening
            error = {"loc": "project.workspace_id", "msg": "missing"}
            raise ConfigError(
                f"{paths.orange_toml}: project.workspace_id: missing",
                details={"path": str(paths.orange_toml), "errors": [error]},
            )
    except ConfigError as exc:
        if read_only and reason == "schema":
            raise ReadOnlyWorkspace(
                "this workspace needs a newer Orange (its orange.toml cannot be read by this version)",
                details={"schema_version": version, "supported": SUPPORTED_SCHEMA_VERSION, **exc.details},
            ) from exc
        raise
    if register:  # before anything is created in the folder
        ensure_not_a_copy(config.project.workspace_id, root)
    if read_only:
        if reason == "events":
            log.warning(
                "workspace %s: event log envelope v%s > %s (written by a newer Orange): opened read-only",
                root,
                event_version,
                ENVELOPE_VERSION,
            )
        else:
            log.warning(
                "workspace %s has schema_version %s > %s: opened read-only",
                root,
                version,
                SUPPORTED_SCHEMA_VERSION,
            )
    else:
        # e.g. empty directories are not kept by git clones; a relocated cache is created where it lives
        cache = cache_root or resolve_cache_dir(root, config.project.workspace_id)
        WorkspacePaths(root, cache_root=cache).ensure_layout()
    load_all_slices()
    ws = Workspace(
        root,
        config,
        read_only=read_only,
        strict_reducers=_strict_default(strict_reducers),
        cache_root=cache_root,
    )
    if reason is not None:
        ws.read_only_reason = reason
        if reason == "events":
            ws._event_version_seen = max(ws._event_version_seen, event_version)
    # The probe only reads the tail; a newer event elsewhere in the log is caught after the full replay
    # (Projector.load has refreshed, so read the indexed value without scanning again).
    max_event_version = ws.events.indexed_event_version
    if max_event_version > ENVELOPE_VERSION:
        ws._enter_read_only("events", max_event_version)
    meta = ws.state.workspace
    if meta.workspace_id and meta.workspace_id != ws.id:
        log.warning(
            "workspace %s: orange.toml id %s differs from the initialised id %s (copied workspace?)",
            root,
            ws.id,
            meta.workspace_id,
        )
    if register:
        register_workspace(ws.id, root, ws.name)
    return ws
