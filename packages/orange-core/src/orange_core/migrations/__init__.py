"""Workspace format migrations (plan §5.19: forward only, back up first, ``--dry-run`` on a copy).

The top-level ``migrations/README.md`` documents the format versions, the rules and the step table;
this module is the framework that runs the steps (which ship inside the package).

The workspace format is versioned by ``schema_version`` in ``orange.toml``
(:data:`orange_core.config.SUPPORTED_SCHEMA_VERSION`). One version number covers every file of the
workspace (``orange.toml``, ``run.json``, ledgers, ``paper.toml`` …): a step from version N to N+1 may rewrite
any of them.

Adding a step
-------------
1. Bump ``SUPPORTED_SCHEMA_VERSION`` in ``orange_core/config.py``.
2. Write ``orange_core/migrations/vNNNN.py`` with a function ``apply(root: Path) -> None`` that rewrites the
   files of the workspace rooted at ``root`` in place, deterministically and idempotently. It runs on a copy or
   on a freshly imported archive, so it must not assume that empty folders exist (archives keep none).
3. List it in :data:`MIGRATIONS` as ``Migration(from_version=N, description="…", apply=vNNNN.apply)``.
4. Add unit tests, and freeze a sample workspace of the release before the bump
   (``scripts/make_sample_workspace.py``): ``tests/foundation/test_sample_workspaces.py`` migrates every
   release's sample to the current format.

Rules the framework enforces
----------------------------
* **The event log is never rewritten.** ``.orange/events/`` is append-only (ARCHITECTURE.md §4); a step that
  changes a byte of it is refused (:class:`MigrationEventsModified`) before the real workspace is touched.
  Event-format changes are handled when events are read (upcasting by the reducers / the envelope's ``v``).
* The framework, not the step, writes the new ``schema_version`` into ``orange.toml`` after each step
  (an in-place edit that keeps the user's comments).
* Steps never run on the workspace itself: :func:`migrate_workspace` copies the workspace (without the cache,
  ``.git``, PDFs and experiment code, like ``orange export``), runs every step on the copy and opens the
  copy to verify it. ``dry_run`` stops there. A real run first **backs the workspace up**
  (:func:`backup_workspace`: an export archive in the cache's ``backups/`` folder), then copies the changed
  files over - ``orange.toml`` last, so the workspace reads as the old version until everything else is in
  place - and records ``workspace.migrated``.

A workspace with an older ``schema_version`` is not opened (``workspace.needs_migration``); a newer one
opens read-only.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orange_core.errors import ConflictError, OrangeError

__all__ = [
    "MIGRATIONS",
    "Migration",
    "MigrationEventsModified",
    "MigrationFailed",
    "MigrationInstallFailed",
    "MigrationPathMissing",
    "MigrationReport",
    "StepReport",
    "apply_migrations",
    "backup_workspace",
    "migrate_workspace",
    "plan_migrations",
    "workspace_status",
]

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Migration:
    """One forward step of the workspace format: ``from_version`` → ``from_version + 1``."""

    from_version: int
    description: str
    apply: Callable[[Path], None]

    @property
    def to_version(self) -> int:
        return self.from_version + 1


#: The registry of steps, oldest first. Empty while every format is still at version 1.
MIGRATIONS: tuple[Migration, ...] = ()


class MigrationPathMissing(ConflictError):
    """No chain of steps leads from the workspace's version to the target version."""

    code = "migrate.path_missing"


class MigrationEventsModified(OrangeError):
    """A step changed the append-only event log; the migration was stopped before touching the workspace."""

    code = "migrate.events_modified"
    http_status = 500


class MigrationFailed(OrangeError):
    """The migration failed on the copy (a step raised, or the result does not replay); the workspace was
    not changed. ``details`` name the step and the error (and the backup, if one was made)."""

    code = "migrate.failed"
    http_status = 500


class MigrationInstallFailed(OrangeError):
    """Copying the migrated files into the workspace failed: it may be partly migrated; ``details.backup``
    is the archive made before (restore it with ``orange import``)."""

    code = "migrate.install_failed"
    http_status = 500


@dataclass
class StepReport:
    from_version: int
    to_version: int
    description: str
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "from": self.from_version,
            "to": self.to_version,
            "description": self.description,
            "added": self.added,
            "changed": self.changed,
            "removed": self.removed,
        }


@dataclass
class MigrationReport:
    workspace: Path
    schema_version: int
    supported: int
    status: str
    """``current`` | ``older`` | ``newer``."""
    dry_run: bool = False
    steps: list[StepReport] = field(default_factory=list)
    changed: bool = False
    backup: Path | None = None
    verified: bool | None = None
    to_version: int | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "schema_version": self.schema_version,
            "supported": self.supported,
            "status": self.status,
            "migrations": [s.as_json() for s in self.steps],
            "dry_run": self.dry_run,
            "changed": self.changed,
            "backup": str(self.backup) if self.backup else None,
            "verified": self.verified,
            "to_version": self.to_version,
        }


def _supported() -> int:
    from orange_core import config

    return config.SUPPORTED_SCHEMA_VERSION


def plan_migrations(
    from_version: int, to_version: int, migrations: Sequence[Migration] | None = None
) -> list[Migration]:
    """The contiguous chain of steps from ``from_version`` to ``to_version`` (empty when equal)."""
    registry = MIGRATIONS if migrations is None else tuple(migrations)
    by_from = {m.from_version: m for m in registry}
    chain: list[Migration] = []
    version = from_version
    while version < to_version:
        step = by_from.get(version)
        if step is None:
            raise MigrationPathMissing(
                f"no migration from format {version} (needed to reach {to_version})",
                details={"from": from_version, "to": to_version, "missing": version},
            )
        chain.append(step)
        version = step.to_version
    return chain


# --- file helpers -------------------------------------------------------------------------------


def _skip(rel: Path, *, is_dir: bool = False) -> bool:
    from orange_core.archive import is_excluded

    return is_excluded(rel, is_dir=is_dir)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _walk(root: Path) -> dict[str, str]:
    """Content hashes of portable files, including changes with preserved size and mtime."""
    out: dict[str, str] = {}
    for here, dirs, names in os.walk(root):
        folder = Path(here)
        rel = folder.relative_to(root)
        dirs[:] = [d for d in dirs if not _skip(rel / d, is_dir=True) and not (folder / d).is_symlink()]
        for name in names:
            path = folder / name
            if not _skip(rel / name) and not path.is_symlink() and path.is_file():
                out[(rel / name).as_posix()] = _digest(path)
    return out


def _copy_workspace(root: Path, dest: Path) -> None:
    """Copy what a migration may touch (folders included, so steps see the usual layout)."""
    for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(root)
        dirnames[:] = [
            d for d in dirnames if not _skip(rel_dir / d, is_dir=True) and not (here / d).is_symlink()
        ]
        (dest / rel_dir).mkdir(parents=True, exist_ok=True)
    for rel in _walk(root):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target)


def _events_digest(root: Path) -> dict[str, str]:
    events = root / ".orange" / "events"
    digests: dict[str, str] = {}
    if events.is_dir():
        for path in events.rglob("*"):
            if path.is_file() and path.name != ".lock":
                digests[path.relative_to(events).as_posix()] = _digest(path)
    return digests


def _diff(before: dict[str, str], after: dict[str, str]) -> tuple[list[str], ...]:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(p for p in set(before) & set(after) if before[p] != after[p])
    return added, changed, removed


def apply_migrations(
    root: Path, from_version: int, to_version: int, migrations: Sequence[Migration] | None = None
) -> list[StepReport]:
    """Run the steps from ``from_version`` to ``to_version`` **in place** on the folder ``root`` (a copy:
    :func:`migrate_workspace`, or a freshly extracted import). Enforces the framework rules."""
    from orange_core.config import set_schema_version

    root = Path(root)
    reports: list[StepReport] = []
    for step in plan_migrations(from_version, to_version, migrations):
        events_before = _events_digest(root)
        before = _walk(root)
        try:
            step.apply(root)
        except Exception as exc:
            raise MigrationFailed(
                f"the migration from format {step.from_version} to {step.to_version} failed: "
                f"{type(exc).__name__}: {exc}",
                details={
                    "step": step.description,
                    "from": step.from_version,
                    "error": f"{type(exc).__name__}",
                },
            ) from exc
        if _events_digest(root) != events_before:
            raise MigrationEventsModified(
                f"the migration from format {step.from_version} changed the event log, which is append-only",
                details={"step": step.description, "from": step.from_version},
            )
        set_schema_version(root / "orange.toml", step.to_version)
        added, changed, removed = _diff(before, _walk(root))
        reports.append(
            StepReport(step.from_version, step.to_version, step.description, added, changed, removed)
        )
    return reports


def workspace_status(root: Path) -> tuple[int, int, str]:
    """``(schema_version, supported, status)`` of the workspace at ``root``."""
    from orange_core.config import config_schema_version, read_toml

    toml = Path(root) / "orange.toml"
    version = config_schema_version(read_toml(toml), toml)
    supported = _supported()
    status = "current" if version == supported else ("newer" if version > supported else "older")
    return version, supported, status


def _workspace_paths(root: Path) -> Any:
    from orange_core.cache_location import workspace_paths_for

    return workspace_paths_for(root)


def backup_workspace(root: str | os.PathLike[str], *, reason: str, label: str | None = None) -> Path:
    """Back the workspace up as an ``orange export`` archive in its cache's ``backups/`` folder (honours a
    relocated cache) and return the archive path. Used before every migration; the update flow may use it
    before an upgrade. Registered datasets, reproduction packages and writing packs are left out
    (:data:`~orange_core.archive.BACKUP_EXCLUDED_PATTERNS`): every update would otherwise copy every
    dataset; nothing in a backup's flow deletes them from the workspace."""
    from orange_core.archive import EXPORT_SUFFIX, export_workspace
    from orange_core.clock import utcnow
    from orange_core.config import read_toml

    root = Path(root).expanduser().resolve()
    paths = _workspace_paths(root)
    raw = read_toml(paths.orange_toml)
    project = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    suffix = f"-{label}" if label else ""
    out = paths.backups / f"{root.name}-{stamp}{suffix}{EXPORT_SUFFIX}"
    n = 1
    while out.exists():
        n += 1
        out = paths.backups / f"{root.name}-{stamp}{suffix}-{n}{EXPORT_SUFFIX}"
    export_workspace(
        root,
        out,
        without_data=True,
        manifest={
            "reason": reason,
            "workspace_id": project.get("workspace_id"),
            "name": project.get("name"),
            "schema_version": raw.get("schema_version"),
        },
    )
    return out


def _verify(copy: Path) -> bool:
    from orange_core.errors import ReadOnlyWorkspace
    from orange_core.events.envelope import ENVELOPE_VERSION
    from orange_core.paths import CACHE_DIR_NAME
    from orange_core.workspace import open_workspace

    # a cache in Orange home belongs to the workspace, not to this copy
    ws = open_workspace(copy, register=False, cache_root=copy / CACHE_DIR_NAME)
    try:
        if ws.read_only and ws.read_only_reason == "events":
            # a newer event the tail probe missed (followed by current ones): the full replay caught it
            raise ReadOnlyWorkspace(
                "this workspace's event log was written by a newer Orange; upgrade Orange before migrating",
                details={
                    "event_version": ws.read_only_event_version,
                    "supported_event_version": ENVELOPE_VERSION,
                    "path": str(copy),
                },
            )
        return not ws.state.errors
    finally:
        ws.close()


def migrate_workspace(
    root: str | os.PathLike[str],
    *,
    dry_run: bool = False,
    migrations: Sequence[Migration] | None = None,
    target: int | None = None,
    actor: Any = None,
) -> MigrationReport:
    """Bring the workspace at ``root`` to ``target`` (default: the supported version); see the module
    docstring. ``current`` / ``newer`` workspaces are left alone (no backup, no event)."""
    from orange_core.events import Actor, EventStore, NewEvent

    root = Path(root).expanduser().resolve()
    from orange_core.errors import ReadOnlyWorkspace
    from orange_core.events.envelope import ENVELOPE_VERSION
    from orange_core.events.store import probe_event_log_version

    event_version = probe_event_log_version(root / ".orange" / "events")
    if event_version > ENVELOPE_VERSION:
        raise ReadOnlyWorkspace(
            "this workspace's event log was written by a newer Orange; upgrade Orange before migrating",
            details={
                "event_version": event_version,
                "supported_event_version": ENVELOPE_VERSION,
                "path": str(root),
            },
        )
    version, supported, status = workspace_status(root)
    goal = supported if target is None else target
    status = "current" if version == goal else ("newer" if version > goal else "older")
    report = MigrationReport(root, version, supported, status, dry_run=dry_run, to_version=goal)
    if status != "older":
        return report
    plan_migrations(version, goal, migrations)  # fail early on a missing step
    paths = _workspace_paths(root)
    work = Path(tempfile.mkdtemp(prefix="orange-migrate-"))
    copy = work / root.name
    try:
        with EventStore(paths.events_dir).locked():
            if workspace_status(root)[0] != version:  # migrated by someone else meanwhile: start over
                return migrate_workspace(
                    root, dry_run=dry_run, migrations=migrations, target=target, actor=actor
                )
            if not dry_run:
                report.backup = backup_workspace(root, reason="migration", label=f"schema-v{version}")
            # 1. run every step on a copy and check the result (the workspace is not touched yet)
            _copy_workspace(root, copy)
            original = _walk(copy)
            report.steps = apply_migrations(copy, version, goal, migrations)
            migrated = _walk(copy)
            if goal == supported:
                report.verified = _verify(copy)
                if not report.verified:
                    raise MigrationFailed(
                        "the migrated copy of the workspace does not replay cleanly",
                        details={"step": "verify", "error": "projection errors"},
                    )
            if dry_run:
                return report
            # 2. install the changed files; orange.toml last, so the workspace reads as the old version
            #    until everything else is in place
            try:
                _install(root, copy, *_diff(original, migrated))
            except OSError as exc:
                raise MigrationInstallFailed(
                    f"installing the migrated files failed: {type(exc).__name__}: {exc}",
                    details={"error": f"{type(exc).__name__}: {exc}", "backup": str(report.backup)},
                ) from exc
            report.changed = True
            if goal == supported:
                _record(root, report, actor or Actor.user("cli"), NewEvent)
    except (MigrationFailed, MigrationEventsModified) as exc:
        if report.backup is not None:
            exc.details = {**exc.details, "backup": str(report.backup)}
        raise
    except OSError as exc:  # copying the workspace or writing the backup
        raise MigrationFailed(
            f"the migration failed: {type(exc).__name__}: {exc}",
            details={"step": "copy", "error": f"{type(exc).__name__}: {exc}"},
        ) from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return report


def _install(root: Path, copy: Path, added: list[str], changed: list[str], removed: list[str]) -> None:
    """Copy the files a migration added or changed from ``copy`` into the workspace ``root`` and delete the
    ones it removed; ``orange.toml`` is replaced last (atomically)."""
    for rel in removed:
        (root / rel).unlink(missing_ok=True)
    for rel in sorted(set(added + changed) - {"orange.toml"}):
        dst = root / rel
        if dst.resolve() != dst:
            raise OSError(f"the migration would write through a symbolic link: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(copy / rel, dst)
    if "orange.toml" in changed or "orange.toml" in added:
        tmp_toml = root / ".orange.toml.migrating"
        shutil.copy2(copy / "orange.toml", tmp_toml)
        os.replace(tmp_toml, root / "orange.toml")


def _record(root: Path, report: MigrationReport, actor: Any, new_event: Any) -> None:
    """Rebuild ``state.db`` and record ``workspace.migrated`` in the migrated workspace."""
    from orange_core import __version__
    from orange_core.workspace import open_workspace

    ws = open_workspace(root, register=False)
    try:
        ws.rebuild_state()
        backup = report.backup.name if report.backup is not None else None
        ws.commit(
            new_event(
                type="workspace.migrated",
                actor=actor,
                subject=ws.id,
                data={
                    "from": report.schema_version,
                    "to": report.to_version,
                    "steps": [s.description for s in report.steps],
                    "backup": backup,
                    "orange_version": __version__,
                },
                idem=f"workspace.migrated:{report.schema_version}->{report.to_version}:{backup}",
            )
        )
    finally:
        ws.close()
