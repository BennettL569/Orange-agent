"""The backup made before an update (plan §5.16: "更新前先备份，再做 schema 迁移") or by ``orange self backup``.

One folder ``<ORANGE_HOME>/backups/<UTC stamp>-<reason>-<version>[-to-<target>]/`` (mode 0700) with

* ``orange-home.tar.gz`` — the Orange home without what can be re-created or is not state:
  :data:`HOME_EXCLUDED` (the installed program and optional components in ``runtime/``, caches,
  earlier backups, relocated workspace caches, the running server's files) and top-level ``*.lock``
  files. It holds ``config.toml``, ``workspaces.json``, ``durable.sqlite`` (the job database), the
  user-level skills, knowledge, memory, prompt overrides and imported ranking lists, external reviews
  and the passphrase-encrypted secrets file of headless Linux (keys in the system keyring are not files
  and stay where they are). Symbolic links, sockets and other special files are not followed: they
  are listed in the manifest as ``skipped``.
* ``manifest.json`` — :class:`BackupManifest` (schema ``schemas/updates/backup-manifest.schema.json``).

Each registered workspace that exists is backed up as an ``orange export`` archive in its own cache's
``backups/`` folder (:func:`orange_core.migrations.backup_workspace`, the same as before a migration),
unless ``include_workspaces`` is off. A workspace whose folder is missing (a drive that is not connected)
is recorded as ``missing``; a workspace that cannot be backed up fails the whole backup
(:class:`~orange_core.updates.errors.BackupFailed`, after the manifest is written), so an update never
starts without it.

The server must be stopped (``orange self backup`` / ``orange self update`` check it): the job database
and the event logs are then not being written while they are copied.

Restore: stop the server, unpack ``orange-home.tar.gz`` into the Orange home (``tar -xzf … -C ~/.orange``),
and ``orange import`` a workspace archive (or unpack it over the workspace folder).

Retention (:func:`prune_update_backups`): ``orange self update`` keeps the newest ``[updates] keep_backups``
(default 3; 0 keeps all) backups of reason ``update`` and removes older ones together with the workspace
archives their manifests list. Backups of reason ``manual``, folders without a readable manifest and
anything else in ``backups/`` are never removed; any backup folder may also be deleted by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tarfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.errors import OrangeError
from orange_core.paths import HomePaths, ensure_private_dir, orange_home
from orange_core.updates.errors import BackupFailed

__all__ = [
    "BACKUP_FORMAT",
    "HOME_ARCHIVE",
    "HOME_EXCLUDED",
    "MANIFEST_NAME",
    "BackupManifest",
    "WorkspaceBackup",
    "make_backup",
    "prune_update_backups",
]

BACKUP_FORMAT = 1
HOME_ARCHIVE = "orange-home.tar.gz"
MANIFEST_NAME = "manifest.json"
#: Top-level entries of the Orange home that a backup leaves out.
HOME_EXCLUDED = frozenset(
    {"runtime", "cache", "backups", "workspaces", "server.json", "server.sock", "server.lock"}
)


class WorkspaceBackup(BaseModel):
    """One registered workspace in a backup."""

    id: str
    name: str | None = None
    path: str
    status: Literal["ok", "missing", "error"]
    """``ok``: archived; ``missing``: its folder was not found; ``error``: the archive failed."""
    archive: str | None = None
    """Absolute path of the ``orange export`` archive (in the workspace cache's ``backups/``)."""
    bytes: int | None = None
    error: str | None = None


class BackupManifest(BaseModel):
    """``manifest.json`` of a backup folder."""

    format: int = BACKUP_FORMAT
    created_at: datetime
    reason: Literal["update", "manual"]
    """``update``: made by ``orange self update`` before it installed; ``manual``: ``orange self backup``."""
    orange_version: str
    """The Orange version that made the backup (the version before the update)."""
    target_version: str | None = None
    """The version ``orange self update`` was about to install."""
    channel: str | None = None
    home: str
    """The Orange home that was backed up."""
    home_archive: str = HOME_ARCHIVE
    home_bytes: int = 0
    """Size of the archive."""
    home_files: int = 0
    """Files in the archive."""
    excluded: list[str] = Field(default_factory=lambda: sorted(HOME_EXCLUDED))
    skipped: list[str] = Field(default_factory=list)
    """Symbolic links and special files that were not archived (paths relative to the home)."""
    include_workspaces: bool = True
    workspaces: list[WorkspaceBackup] = Field(default_factory=list)


def _backup_folder(paths: HomePaths, name: str) -> Path:
    ensure_private_dir(paths.root)
    ensure_private_dir(paths.backups)
    folder = paths.backups / name
    n = 1
    while folder.exists():
        n += 1
        folder = paths.backups / f"{name}-{n}"
    folder.mkdir(mode=0o700)
    os.chmod(folder, 0o700)
    return folder


def _skip_top(name: str) -> bool:
    return name in HOME_EXCLUDED or name.endswith(".lock")


def _archive_home(home: Path, target: Path) -> tuple[int, list[str]]:
    """Write the home (minus exclusions) to ``target``; returns ``(files, skipped)``."""
    files = 0
    skipped: list[str] = []
    tmp = target.with_name(f".{target.name}.partial")

    def unreadable(exc: OSError) -> None:
        where = Path(exc.filename) if exc.filename else home
        skipped.append(where.relative_to(home).as_posix() if where.is_relative_to(home) else str(where))

    with tarfile.open(tmp, "w:gz") as tar:
        for dirpath, dirnames, filenames in os.walk(home, followlinks=False, onerror=unreadable):
            here = Path(dirpath)
            rel_dir = PurePosixPath(here.relative_to(home).as_posix())
            top = str(rel_dir) == "."
            names = sorted(dirnames + filenames)
            dirnames[:] = []  # walked by hand below, so links and exclusions are decided per entry
            for name in names:
                if top and _skip_top(name):
                    continue
                path = here / name
                rel = name if top else str(rel_dir / name)
                try:
                    mode = path.lstat().st_mode
                except OSError:
                    skipped.append(rel)
                    continue
                if stat.S_ISDIR(mode):
                    tar.add(path, arcname=rel, recursive=False)
                    dirnames.append(name)
                elif stat.S_ISREG(mode):
                    tar.add(path, arcname=rel, recursive=False)
                    files += 1
                else:  # symbolic link, socket, FIFO, device
                    skipped.append(rel)
            dirnames.sort()
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return files, skipped


def _write_manifest(folder: Path, manifest: BackupManifest) -> None:
    path = folder / MANIFEST_NAME
    path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n", "utf-8"
    )
    os.chmod(path, 0o600)


def make_backup(
    *,
    reason: Literal["update", "manual"],
    orange_version: str,
    target_version: str | None = None,
    channel: str | None = None,
    include_workspaces: bool = True,
    home: Path | None = None,
    now: datetime | None = None,
) -> tuple[Path, BackupManifest]:
    """Back up the Orange home (and the registered workspaces); returns the folder and its manifest.

    Raises :class:`BackupFailed` when the home cannot be archived or a workspace backup fails."""
    from orange_core.migrations import backup_workspace
    from orange_core.workspace import list_registered_workspaces

    home = (home if home is not None else orange_home()).absolute()
    paths = HomePaths(home)
    now = now or utcnow()
    name = f"{now.strftime('%Y%m%d-%H%M%SZ')}-{reason}-{orange_version}"
    if target_version:
        name += f"-to-{target_version}"
    try:
        folder = _backup_folder(paths, name)
        archive = folder / HOME_ARCHIVE
        files, skipped = _archive_home(home, archive)
    except (OSError, tarfile.TarError) as exc:
        raise BackupFailed(
            f"the Orange home could not be backed up: {exc}",
            details={"step": "home", "error": type(exc).__name__, "path": str(paths.backups)},
        ) from exc
    manifest = BackupManifest(
        created_at=now,
        reason=reason,
        orange_version=orange_version,
        target_version=target_version,
        channel=channel,
        home=str(home),
        home_bytes=archive.stat().st_size,
        home_files=files,
        skipped=skipped,
        include_workspaces=include_workspaces,
    )
    failed: list[str] = []
    if include_workspaces:
        label = f"before-{target_version}" if target_version else "manual"
        for entry in list_registered_workspaces():
            item = WorkspaceBackup(id=entry.id, name=entry.name, path=entry.path, status="missing")
            if entry.exists:
                try:
                    out = backup_workspace(entry.path, reason=reason, label=label)
                    item = item.model_copy(
                        update={"status": "ok", "archive": str(out), "bytes": out.stat().st_size}
                    )
                except (OrangeError, OSError) as exc:
                    message = exc.message if isinstance(exc, OrangeError) else f"{type(exc).__name__}: {exc}"
                    item = item.model_copy(update={"status": "error", "error": message})
                    failed.append(entry.name or entry.path)
            manifest.workspaces.append(item)
    _write_manifest(folder, manifest)
    if failed:
        raise BackupFailed(
            f"workspaces could not be backed up: {', '.join(failed)}",
            details={"step": "workspaces", "workspaces": ", ".join(failed), "path": str(folder)},
        )
    return folder, manifest


def _update_backups(backups: Path) -> list[tuple[datetime, Path, BackupManifest]]:
    """The backup folders of reason ``update`` directly in ``backups`` whose manifest can be read."""
    try:
        entries = list(backups.iterdir())
    except OSError:
        return []
    found: list[tuple[datetime, Path, BackupManifest]] = []
    for folder in entries:
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            manifest = BackupManifest.model_validate_json((folder / MANIFEST_NAME).read_bytes())
        except (OSError, ValueError):  # no or a broken manifest: not ours to remove
            continue
        if manifest.reason != "update":
            continue
        created = manifest.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        found.append((created, folder, manifest))
    found.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    return found


def _remove_workspace_archive(item: WorkspaceBackup) -> None:
    """Delete a workspace archive a manifest lists, only if it still looks like one: a regular file named
    ``*.orange.zip`` in a ``backups/`` folder (never a link, never anything else the manifest might name)."""
    from orange_core.archive import EXPORT_SUFFIX

    if item.status != "ok" or not item.archive:
        return
    path = Path(item.archive)
    try:
        if (
            path.is_absolute()
            and path.name.endswith(EXPORT_SUFFIX)
            and path.parent.name == "backups"
            and not path.is_symlink()
            and path.is_file()
        ):
            path.unlink()
    except OSError:
        return


def prune_update_backups(
    keep: int, *, home: Path | None = None, keep_folder: Path | None = None
) -> list[Path]:
    """Keep the newest ``keep`` backups of reason ``update`` and remove older ones with the workspace
    archives their manifests list; returns the removed folders. ``keep <= 0`` keeps all. ``keep_folder``
    (the backup just made) always counts as kept. Backups of reason ``manual``, folders without a readable
    manifest and other entries are never touched. Never raises: what cannot be removed stays."""
    if keep <= 0:
        return []
    home = (home if home is not None else orange_home(create=False)).absolute()
    found = _update_backups(HomePaths(home).backups)
    protected = keep_folder.resolve() if keep_folder is not None else None
    kept = sum(1 for _, folder, _ in found if folder.resolve() == protected)
    removed: list[Path] = []
    for _, folder, manifest in found:
        if folder.resolve() == protected:
            continue
        if kept < keep:
            kept += 1
            continue
        try:
            shutil.rmtree(folder)
        except OSError:
            continue
        for item in manifest.workspaces:
            _remove_workspace_archive(item)
        removed.append(folder)
    return removed
