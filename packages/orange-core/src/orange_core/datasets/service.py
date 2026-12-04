"""DatasetService — the dataset registry of one workspace (plan §5.10 "数据集登记", §5.1 ``data/``).

::

    svc = DatasetService(ws)
    outcome = svc.import_dataset(Path("/Volumes/lab/mnist"), DatasetMeta(name="MNIST", license="CC-BY-SA-3.0",
                                 source="http://yann.lecun.com/exdb/mnist/", version="1998"))
    outcome.dataset.id       # "D0001", stored in data/raw/mnist/ (files read-only)
    svc.register("data/processed/mnist-norm", DatasetMeta(name="MNIST normalised"))
    svc.manifest_status()    # data/MANIFEST.sha256 against the files

**Import** copies an absolute local file or folder into ``data/<kind>/<slug>/`` (a single file keeps its
name inside that folder): validate and list it (:func:`~orange_core.datasets.files.scan_source`), check
the free space, copy into a hidden staging folder inside ``data/`` while hashing (outside the workspace
lock), then in one ``Workspace.transaction`` allocate the ``D`` id, rename the staging folder into place,
commit ``dataset.created`` and regenerate ``data/MANIFEST.sha256`` and ``data/DATASHEET.md``. A failure
removes what was copied. **Register** takes a file or folder already under ``data/raw/`` or
``data/processed/`` (workspace-relative; links refused). The files of a **raw** dataset are made
read-only (write bits removed; folders stay writable so git, rollback and import keep working).

The data are kept out of the workspace's git history (``data/raw/``, ``data/processed/`` and the staging
folders are added to ``.gitignore`` before the first import or registration copies or hashes anything:
datasets can be many GB and the workspace is committed after every change); ``MANIFEST.sha256`` and ``DATASHEET.md`` stay tracked as the integrity
record. Orange never downloads data: ``source`` is text.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from orange_core.datasets import events as dev
from orange_core.datasets.datasheet import render_datasheet
from orange_core.datasets.errors import (
    DataImportTooLarge,
    DataInvalid,
    DataPathInvalid,
    DatasetAlreadyRegistered,
    DatasetNotFound,
)
from orange_core.datasets.files import (
    DataImportLimits,
    HashCache,
    copy_files,
    fingerprint,
    make_read_only,
    scan_source,
    storage_error,
    walk_data,
)
from orange_core.datasets.manifest import (
    DATASHEET_NAME,
    compare_recorded,
    data_root,
    hash_cache,
    manifest_status,
    write_atomic,
    write_manifest,
)
from orange_core.datasets.model import DATASET_PREFIX, Dataset, DatasetKind, DatasetMeta
from orange_core.errors import ConflictError, OrangeError, ReadOnlyWorkspace
from orange_core.events import Actor, NewEvent
from orange_core.ids import DISPLAY_ID_RE, format_display_id, new_ulid

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = ["DatasetService", "ImportOutcome", "normalize_dataset_id"]

log = logging.getLogger(__name__)

_STAGING_PREFIX = ".orange-staging-"
_SLUG_MAX = 40
_CJK_RE = re.compile(r"[　-鿿가-힯豈-﫿]")


def normalize_dataset_id(value: str | None) -> str | None:
    """``"d1"`` / ``"D0001"`` → ``"D0001"``; ``None`` for anything else."""
    if not isinstance(value, str):
        return None
    m = re.match(rf"^{DATASET_PREFIX}(\d+)$", value.strip().upper())
    if m is None or int(m.group(1)) < 1:
        return None
    return format_display_id(DATASET_PREFIX, int(m.group(1)))


def _slug(name: str) -> str:
    if _CJK_RE.search(name):
        return "dataset"
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = ""
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > _SLUG_MAX:
            slug = slug or word[:_SLUG_MAX]
            break
        slug = candidate
    return slug.strip("-") or "dataset"


@dataclass
class ImportOutcome:
    dataset: Dataset
    warnings: list[str] = field(default_factory=list)

    def as_json(self, status: dict[str, Any] | None = None) -> dict[str, Any]:
        data = self.dataset.as_json()
        if status is not None:
            data.update(status)
        return {"dataset": data, "warnings": self.warnings}


class DatasetService:
    """Datasets of one workspace. Reads take no lock; writes run in a transaction."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    # --- reads ---------------------------------------------------------------------------------
    def _state(self) -> dev.DatasetsState:
        return self.ws.state.datasets

    def list(self) -> list[Dataset]:
        return sorted(tuple(self._state().datasets.values()), key=lambda d: d.id)

    def get(self, dataset_id: str) -> Dataset:
        key = normalize_dataset_id(dataset_id)
        found = self._state().datasets.get(key or "")
        if found is None:
            raise DatasetNotFound(f"dataset {dataset_id!r} does not exist", details={"dataset": dataset_id})
        return found

    def _cache(self) -> HashCache:
        return hash_cache(self.ws.paths)

    def _abs(self, ds: Dataset) -> Path:
        return self.ws.paths.root / PurePosixPath(ds.path)

    def _fingerprint(
        self, path: Path, cache: HashCache, *, hash_changed: bool
    ) -> tuple[str | None, int, int]:
        """``(fingerprint, files, bytes)`` of the files at ``path``. Without ``hash_changed`` a file whose
        stat changed since it was hashed gives ``None`` (changed, not read again)."""
        root = data_root(self.ws.paths)
        walk = walk_data(path, path)
        entries: list[tuple[str, int, str]] = []
        total = 0
        for rel, full, st in walk.files:
            try:
                key = full.relative_to(root).as_posix()
            except ValueError:
                key = rel
            sha = cache.known(key, st)
            if sha is None:
                if not hash_changed and cache.entries.get(key) is not None:
                    return None, len(walk.files), sum(s.st_size for _, _, s in walk.files)
                try:
                    sha = cache.sha256(key, full, st)
                except OSError as exc:
                    raise DataPathInvalid(
                        f"{rel} cannot be read", details={"path": rel, "reason": "unreadable"}
                    ) from exc
            name = rel if path.is_dir() else path.name
            entries.append((name, st.st_size, sha))
            total += st.st_size
        return fingerprint(entries), len(entries), total

    def status(self, ds: Dataset, cache: HashCache | None = None) -> dict[str, Any]:
        """``{status: ok | changed | missing, files_now?, bytes_now?}`` (cheap: unchanged files are not read)."""
        path = self._abs(ds)
        if not path.exists() and not path.is_symlink():
            return {"status": "missing"}
        cache = cache or self._cache()
        try:
            sha, files, total = self._fingerprint(path, cache, hash_changed=False)
        except DataPathInvalid:
            return {"status": "changed"}
        finally:
            cache.save()
        return {"status": "ok" if sha == ds.sha256 else "changed", "files_now": files, "bytes_now": total}

    def list_with_status(self) -> list[dict[str, Any]]:
        cache = self._cache()
        return [{**ds.as_json(), **self.status(ds, cache)} for ds in self.list()]

    def manifest_status(self) -> dict[str, Any]:
        return manifest_status(self.ws.paths, self._cache())

    def check_run(self, recorded: str | None) -> dict[str, Any]:
        return compare_recorded(self.ws.paths, recorded)

    # --- helpers for writes --------------------------------------------------------------------
    def _writable(self) -> None:
        if self.ws.read_only:
            raise ReadOnlyWorkspace(
                "this workspace was written by a newer Orange; upgrade Orange to change its datasets",
                details={"workspace": self.ws.id},
            )

    def _meta(self, meta: DatasetMeta | dict[str, Any]) -> DatasetMeta:
        if isinstance(meta, DatasetMeta):
            return meta
        try:
            return DatasetMeta.model_validate(meta)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            name = ".".join(str(p) for p in first.get("loc", ())) or "?"
            raise DataInvalid(f"invalid {name}", details={"field": name}) from None

    def _ensure_gitignore(self) -> None:
        from orange_core.workspace import DATA_GITIGNORE_LINES, ensure_gitignore_line

        for line in DATA_GITIGNORE_LINES:
            try:
                ensure_gitignore_line(self.ws.paths.gitignore, line)
            except OSError as exc:
                log.warning("could not update .gitignore: %s", exc)

    def _refresh_views(self, cache: HashCache | None = None) -> dict[str, Any]:
        """Regenerate ``MANIFEST.sha256`` and ``DATASHEET.md`` (inside the caller's transaction)."""
        try:
            status = write_manifest(self.ws.paths, cache or self._cache())
            text = render_datasheet(self.list(), status.get("sha256"), self.ws.config.locale.ui_locale)
            write_atomic(data_root(self.ws.paths) / DATASHEET_NAME, text.encode("utf-8"))
        except OSError as exc:
            raise storage_error(exc) from exc
        return status

    def _refresh_after_commit(self, warnings: list[str], cache: HashCache | None = None) -> None:
        """The change is committed: a manifest that cannot be written is a warning (``orange data manifest
        --refresh`` writes it later), never a failure of the change."""
        try:
            self._refresh_views(cache)
        except (OrangeError, OSError) as exc:
            log.warning("data: cannot regenerate data/MANIFEST.sha256 / DATASHEET.md: %s", exc)
            warnings.append("manifest_not_written")

    def _taken(self) -> set[str]:
        return {ds.path for ds in self.list()}

    def _overlap(self, rel: str) -> Dataset | None:
        for ds in self.list():
            if rel == ds.path or rel.startswith(ds.path + "/") or ds.path.startswith(rel + "/"):
                return ds
        return None

    def _target(self, kind: DatasetKind, name: str) -> tuple[str, str]:
        base = _slug(name)
        taken = self._taken()
        parent = data_root(self.ws.paths) / kind
        for n in range(1, 10_000):
            slug = base if n == 1 else f"{base}-{n}"
            rel = f"data/{kind}/{slug}"
            if rel not in taken and not (parent / slug).exists() and not (parent / slug).is_symlink():
                return slug, rel
        raise DataPathInvalid("no free folder name", details={"path": base, "reason": "name_collision"})

    def _created_event(
        self, did: str, slug: str, kind: str, rel: str, meta: DatasetMeta, *, files: int, total: int, sha: str,
        imported: bool, original_name: str | None, actor: Actor | None,
    ) -> NewEvent:  # fmt: skip
        return NewEvent(
            type=dev.DATASET_CREATED,
            actor=actor or Actor.user(),
            subject=did,
            data={
                "display_id": did,
                "slug": slug,
                "kind": kind,
                "path": rel,
                **meta.model_dump(),
                "files": files,
                "bytes": total,
                "sha256": sha,
                "imported": imported,
                "original_name": original_name,
            },
        )

    # --- import --------------------------------------------------------------------------------
    def import_dataset(
        self,
        source: str | os.PathLike[str],
        meta: DatasetMeta | dict[str, Any],
        *,
        kind: str = "raw",
        actor: Actor | None = None,
        limits: DataImportLimits | None = None,
    ) -> ImportOutcome:
        """Copy an absolute local file or folder into ``data/<kind>/<slug>/`` (see the module docstring)."""
        self._writable()
        clean = self._meta(meta)
        if kind not in ("raw", "processed"):
            raise DataInvalid(f"unknown kind {kind!r}", details={"field": "kind"})
        limits = limits or DataImportLimits()
        scan = scan_source(source, limits, workspace_root=self.ws.root)
        warnings = list(scan.warnings)
        root = data_root(self.ws.paths)
        try:
            root.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(root).free
        except OSError as exc:
            raise storage_error(exc) from exc
        # before anything is copied: a snapshot taken during the copy must not commit the data
        self._ensure_gitignore()
        if scan.total_bytes + limits.reserve_bytes > free:
            raise DataImportTooLarge(
                "not enough free space for these data",
                details={"what": "free_space", "limit": free, "value": scan.total_bytes},
            )
        staging = root / f"{_STAGING_PREFIX}{new_ulid()}"
        moved: Path | None = None
        try:
            try:
                staging.mkdir()
            except OSError as exc:
                raise storage_error(exc) from exc
            copied = copy_files(scan, staging)
            sha = fingerprint([(c.rel, c.size, c.sha256) for c in copied])
            total = sum(c.size for c in copied)
            with self.ws.transaction():
                slug, rel = self._target(kind, clean.name)  # type: ignore[arg-type]
                did = self.ws.allocate_display_id(DATASET_PREFIX)
                target = self.ws.paths.root / rel
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(staging, target)
                except OSError as exc:
                    raise storage_error(exc) from exc
                moved = target
                cache = self._cache()
                for c in copied:
                    cache.remember(f"{kind}/{slug}/{c.rel}", target / PurePosixPath(c.rel), c.sha256)
                if kind == "raw":
                    make_read_only([target / PurePosixPath(c.rel) for c in copied])
                    for c in copied:  # chmod changes no stat field the cache keys on; keep it anyway
                        cache.remember(f"{kind}/{slug}/{c.rel}", target / PurePosixPath(c.rel), c.sha256)
                self.ws.commit(
                    self._created_event(
                        did, slug, kind, rel, clean, files=len(copied), total=total, sha=sha, imported=True,
                        original_name=scan.root.name[:255], actor=actor,
                    )
                )  # fmt: skip
                moved = None  # committed: the files belong to the dataset now
                self._refresh_after_commit(warnings, cache)
            return ImportOutcome(self.get(did), warnings)
        finally:
            for leftover in (staging, moved):
                if leftover is not None and (leftover.exists() or leftover.is_symlink()):
                    _rmtree(leftover)

    # --- register in place ---------------------------------------------------------------------
    def _check_in_data(self, raw: str) -> tuple[str, Path, DatasetKind]:
        text = str(raw or "").strip().replace("\\", "/")
        if not text or text.startswith("/") or text.startswith("~") or re.match(r"^[A-Za-z]:", text):
            raise DataPathInvalid(
                "give a path relative to the workspace, under data/raw/ or data/processed/",
                details={"path": text, "reason": "not_inside_data"},
            )
        parts = [p for p in PurePosixPath(text).parts if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise DataPathInvalid(
                "the path leaves data/", details={"path": text, "reason": "not_inside_data"}
            )
        if len(parts) < 3 or parts[0] != "data" or parts[1] not in ("raw", "processed"):
            raise DataPathInvalid(
                "register a file or folder under data/raw/ or data/processed/",
                details={"path": text, "reason": "not_inside_data"},
            )
        if any(p.startswith(".") for p in parts):
            raise DataPathInvalid(
                "hidden files are not registered", details={"path": text, "reason": "hidden"}
            )
        rel = "/".join(parts)
        full = self.ws.paths.root / rel
        probe = self.ws.paths.root
        for part in parts:
            probe = probe / part
            if probe.is_symlink():
                raise DataPathInvalid("the path is or passes a link", details={"path": rel, "reason": "link"})
        if not full.exists():
            raise DataPathInvalid("the path does not exist", details={"path": rel, "reason": "not_found"})
        try:
            real = full.resolve()
            inside = real.is_relative_to((data_root(self.ws.paths) / parts[1]).resolve())
        except OSError:
            inside = False
        if not inside:
            raise DataPathInvalid("the path leaves data/", details={"path": rel, "reason": "not_inside_data"})
        return rel, full, parts[1]  # type: ignore[return-value]

    def register(
        self, path: str, meta: DatasetMeta | dict[str, Any], *, actor: Actor | None = None
    ) -> ImportOutcome:
        """Register a file or folder that is already under ``data/raw/`` or ``data/processed/``."""
        self._writable()
        clean = self._meta(meta)
        rel, full, kind = self._check_in_data(path)
        self._ensure_gitignore()
        clash = self._overlap(rel)
        if clash is not None:
            raise DatasetAlreadyRegistered(
                f"{rel} overlaps dataset {clash.id}", details={"path": rel, "dataset": clash.id}
            )
        cache = self._cache()
        walk = walk_data(full, full)
        warnings = [f"symlink_skipped:{x}" for x in walk.links[:50]] + [
            "unsafe_name_skipped" for _ in walk.unsafe[:1]
        ]
        sha, files, total = self._fingerprint(full, cache, hash_changed=True)
        cache.save()
        if not files:
            raise DataPathInvalid("there is no file to register", details={"path": rel, "reason": "empty"})
        with self.ws.transaction():
            clash = self._overlap(rel)
            if clash is not None:
                raise DatasetAlreadyRegistered(
                    f"{rel} overlaps dataset {clash.id}", details={"path": rel, "dataset": clash.id}
                )
            did = self.ws.allocate_display_id(DATASET_PREFIX)
            slug = PurePosixPath(rel).name
            if kind == "raw":
                make_read_only([f for _, f, _ in walk.files])
            self.ws.commit(
                self._created_event(
                    did, slug, kind, rel, clean, files=files, total=total, sha=sha or "", imported=False,
                    original_name=None, actor=actor,
                )
            )  # fmt: skip
            self._refresh_after_commit(warnings, cache)
        return ImportOutcome(self.get(did), warnings)

    # --- edits ---------------------------------------------------------------------------------
    def update(
        self,
        dataset_id: str,
        changes: dict[str, Any],
        *,
        expected_revision: int | None = None,
        actor: Actor | None = None,
    ) -> Dataset:
        """Change the metadata (``name``, ``source``, ``license``, ``version``, ``description``,
        ``citation``); a stale ``expected_revision`` → 409 ``conflict``."""
        self._writable()
        unknown = [k for k in changes if k not in dev.EDITABLE_FIELDS]
        if unknown:
            raise DataInvalid(f"cannot edit {unknown[0]}", details={"field": unknown[0]})
        with self.ws.transaction():
            ds = self.get(dataset_id)
            if expected_revision is not None and expected_revision != ds.revision:
                raise ConflictError(
                    "the dataset changed since it was read",
                    details={
                        "dataset": ds.id,
                        "revision": ds.revision,
                        "expected_revision": expected_revision,
                    },
                )
            current = {k: getattr(ds, k) for k in dev.EDITABLE_FIELDS}
            merged = self._meta({**current, **{k: v for k, v in changes.items() if v is not None}})
            changed = {k: v for k, v in merged.model_dump().items() if v != current[k]}
            if not changed:
                return ds
            self.ws.commit(
                NewEvent(
                    type=dev.DATASET_UPDATED,
                    actor=actor or Actor.user(),
                    subject=ds.id,
                    data={"changed": changed},
                )
            )
            self._refresh_after_commit([])
            return self.get(ds.id)

    def rehash(self, dataset_id: str, *, actor: Actor | None = None) -> tuple[Dataset, bool]:
        """Hash the dataset's files again (after ``processed`` data changed); ``(dataset, changed)``."""
        self._writable()
        ds = self.get(dataset_id)
        path = self._abs(ds)
        if path.is_symlink() or not path.exists():
            raise DataPathInvalid(
                "the dataset's files are gone", details={"path": ds.path, "reason": "not_found"}
            )
        cache = self._cache()
        sha, files, total = self._fingerprint(path, cache, hash_changed=True)
        cache.save()
        with self.ws.transaction():
            ds = self.get(ds.id)
            changed = sha != ds.sha256
            if changed:
                self.ws.commit(
                    NewEvent(
                        type=dev.DATASET_REHASHED,
                        actor=actor or Actor.user(),
                        subject=ds.id,
                        data={"sha256": sha, "files": files, "bytes": total, "previous": ds.sha256},
                    )
                )
            self._refresh_after_commit([], cache)
            return self.get(ds.id), changed

    def remove(self, dataset_id: str, *, actor: Actor | None = None) -> Dataset:
        """Unregister a dataset (its files stay where they are)."""
        self._writable()
        with self.ws.transaction():
            ds = self.get(dataset_id)
            self.ws.commit(
                NewEvent(
                    type=dev.DATASET_REMOVED,
                    actor=actor or Actor.user(),
                    subject=ds.id,
                    data={"path": ds.path},
                )
            )
            self._refresh_after_commit([])
            return ds

    def refresh_manifest(self) -> dict[str, Any]:
        """Regenerate ``data/MANIFEST.sha256`` and ``data/DATASHEET.md``; returns the manifest status."""
        self._writable()
        with self.ws.transaction():
            return self._refresh_views()

    # --- for other modules ---------------------------------------------------------------------
    def registry_json(self) -> list[dict[str, Any]]:
        return [ds.as_json() for ds in self.list()]


def _rmtree(path: Path) -> None:
    """Remove a folder Orange made, read-only files included."""

    def onexc(func: Any, target: str, exc: BaseException) -> None:
        if isinstance(exc, PermissionError) or getattr(exc, "errno", None) == errno.EACCES:
            try:
                os.chmod(os.path.dirname(target), 0o700)
                os.chmod(target, 0o600)
                func(target)
                return
            except OSError:
                pass
        log.warning("data: cannot remove %s: %s", target, exc)

    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError as exc:
            log.warning("data: cannot remove %s: %s", path, exc)
        return
    shutil.rmtree(path, onexc=onexc)  # type: ignore[call-arg]


def dataset_ids(values: Iterable[str]) -> list[str]:
    """Normalized dataset ids (unknown spellings dropped)."""
    out = []
    for v in values:
        key = normalize_dataset_id(v)
        if key and DISPLAY_ID_RE.match(key):
            out.append(key)
    return out
