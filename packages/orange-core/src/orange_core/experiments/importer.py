"""Reading a folder of results computed elsewhere (``orange run import``), plan §5.10.

The folder (e.g. copied back from a GPU server with ``scp -r`` / ``rsync``) may contain::

    run.json        provenance (Orange's run.json format, or a flat object with the same keys)
    metrics.jsonl   one JSON object per line: {"name", "value", "step"?, "split"?, "seed"?, "unit"?}
                    or "wide" lines {"step": 10, "loss": 0.3, "accuracy": 0.91}
    metrics.json    final values: {"accuracy": 0.93} or {"accuracy": {"value": 0.93, "split": "test"}}
    stdout.log, stderr.log, cmd.sh
    artifacts/…     anything else (every other file also ends up under artifacts/)

At least one of ``run.json``, ``metrics.jsonl``, ``metrics.json`` or ``stdout.log`` must exist.
The imported ``run.json`` is kept unchanged as ``run.source.json`` (listed in ``files``, its hash in
``source.run_json_sha256``); Orange writes its own ``run.json`` next to it.

Two files that would land on the same name (``x.txt`` and ``artifacts/x.txt``; names that differ
only in case or Unicode normalisation, which collide on macOS and Windows) are kept: the later one
goes to ``artifacts/_renamed/<path>`` (``-2``, ``-3`` … if needed) with the warning
``renamed:<new path>``.

When ``run.json`` names no environment lock, Orange looks for one directly in the folder, ``env/``,
``artifacts/`` or ``artifacts/env/`` (in that order): a single lock file (``uv.lock``, ``pixi.lock``,
…) or a fully pinned ``requirements.txt`` is recorded (``env_lock_path`` / ``env_lock_sha256``) with
the warning ``env_lock_detected:<path>``. What ``run.json`` says is never changed; several different
locks are not guessed between.

Safety (plan §5.17): the folder is walked without following links; a symbolic link that points
outside the folder aborts the import (:class:`RunImportSymlinkEscape`), links inside it and special
files are skipped with a warning; ``.git`` / ``__pycache__`` folders are skipped; file count and
sizes are limited (:class:`ImportLimits`). Each file is opened without following links
(``O_NOFOLLOW``) and must still be the file that was scanned (same device and inode) with the
scanned size: a file swapped for a link, or still being written, aborts the import
(``run.import_path_invalid``, reason ``changed``). Unreadable files and folders abort it with reason
``unreadable``; a full disk raises :class:`RunImportStorageFailed`. Values are parsed defensively: an
invalid field of ``run.json`` is dropped with a warning (the run is then ``partial``), never trusted.

Ledger values: one entry per (metric, split, seed) — the value from ``metrics.json`` if present,
else the last value logged in ``metrics.jsonl``. Training curves stay in ``metrics.jsonl``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import os
import re
import stat
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from orange_core.compute.envlock import LOCK_NAMES, is_pinned_requirements
from orange_core.compute.record import (
    BackendRef,
    FileEntry,
    Hardware,
    Provenance,
    RunCost,
    RunRecord,
    RunSource,
    RunStatus,
    status_from_exit_code,
)
from orange_core.compute.spec import RunSpec, check_relative_path
from orange_core.experiments.errors import (
    RunImportInvalid,
    RunImportPathInvalid,
    RunImportStorageFailed,
    RunImportSymlinkEscape,
    RunImportTooLarge,
)
from orange_core.experiments.model import METRIC_NAME_RE, TimeKind

__all__ = [
    "META_FILES",
    "SOURCE_RUN_JSON",
    "CopiedFile",
    "ImportLimits",
    "MetricValue",
    "MetricsResult",
    "ScanResult",
    "ScannedFile",
    "build_record",
    "content_fingerprint",
    "copy_files",
    "destination_name",
    "env_lock_fields",
    "file_entries",
    "metrics_of_line",
    "metrics_summary",
    "parse_metrics",
    "parse_source_record",
    "parse_time",
    "scan_source",
    "sha256_file",
    "single_seed",
    "storage_error",
]

log = logging.getLogger(__name__)

#: Top-level files kept under their own name in the run directory.
META_FILES = ("metrics.jsonl", "metrics.json", "stdout.log", "stderr.log", "cmd.sh")
#: Name of the imported ``run.json`` inside the run directory (Orange writes its own ``run.json``).
SOURCE_RUN_JSON = "run.source.json"
_RENAMED_DIR = "artifacts/_renamed"
_MAX_RENAMES = 100
_MAX_DEST_CHARS = 4000
_SKIP_DIRS = frozenset({".git", "__pycache__", ".ipynb_checkpoints", ".hg", ".svn"})
_SKIP_FILES = frozenset({".DS_Store", "Thumbs.db"})
_UNSAFE_NAME_RE = re.compile(r"[\x00-\x1f\x7f\\]")
_RESERVED_COLUMNS = frozenset(
    {
        "step", "epoch", "iteration", "iter", "time", "timestamp", "wall_time", "ts", "seed", "split",
        "point_id", "run_id", "experiment_id", "unit", "phase", "name", "value",
    }
)  # fmt: skip
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class ImportLimits:
    max_files: int = 10_000
    max_total_bytes: int = 4 * 1024**3
    max_file_bytes: int = 1024**3
    max_meta_file_bytes: int = 64 * 1024**2
    """``run.json``, metrics files and logs."""
    max_ledger_entries: int = 10_000
    max_metric_lines: int = 2_000_000


@dataclass(frozen=True)
class ScannedFile:
    rel: str
    """POSIX path relative to the source folder."""
    path: Path
    size: int
    dest: str = ""
    """Path relative to the run directory (:func:`destination_name`, or a renamed one)."""
    dev: int = 0
    ino: int = 0
    """Device and inode seen by the scan: the copy refuses any other file (``changed``)."""


@dataclass
class ScanResult:
    root: Path
    files: list[ScannedFile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def get(self, rel: str) -> ScannedFile | None:
        return next((f for f in self.files if f.rel == rel), None)


@dataclass(frozen=True)
class CopiedFile:
    rel: str
    """Path relative to the run directory."""
    size: int
    sha256: str


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _inside(child: Path, root: Path) -> bool:
    return child == root or root in child.parents


def _link_escapes(link: Path, root: Path) -> bool:
    """True when the symbolic link ``link`` points outside ``root``. A link loop points nowhere
    (``resolve`` raises ``RuntimeError`` on Python < 3.13, ``OSError`` later): not an escape."""
    try:
        target = link.resolve()
    except (RuntimeError, OSError):
        return False
    return not _inside(target, root)


def scan_source(
    raw: str | os.PathLike[str],
    limits: ImportLimits,
    *,
    workspace_root: Path | None = None,
) -> ScanResult:
    """Validate the source folder and list the files to import (see the module docstring)."""
    src = Path(raw).expanduser()
    if not src.is_absolute():
        raise RunImportPathInvalid(
            "give the folder as an absolute path", details={"path": str(raw), "reason": "not_absolute"}
        )
    if not src.exists():
        raise RunImportPathInvalid(
            "the folder does not exist", details={"path": str(src), "reason": "not_found"}
        )
    root = src.resolve()
    if not root.is_dir():
        raise RunImportPathInvalid("not a folder", details={"path": str(src), "reason": "not_directory"})
    if workspace_root is not None:
        ws = workspace_root.resolve()
        if _inside(ws, root):
            raise RunImportPathInvalid(
                "the folder contains the workspace itself",
                details={"path": str(src), "reason": "contains_workspace"},
            )
        from orange_core.cache_location import workspace_paths_for

        cache = workspace_paths_for(ws).cache_dir
        for state_dir in (ws / ".orange", ws / ".orange-cache", cache, ws / "experiments"):
            if _inside(root, state_dir.resolve()):
                raise RunImportPathInvalid(
                    "the folder is part of Orange's own files in this workspace",
                    details={"path": str(src), "reason": "inside_workspace_state"},
                )
    scan = ScanResult(root=root)
    total = 0

    def walk_error(exc: OSError) -> None:
        where = Path(exc.filename) if exc.filename else root
        rel = where.relative_to(root).as_posix() if _inside(where, root) else str(where)
        raise RunImportPathInvalid(
            "a folder in it cannot be read", details={"path": rel, "reason": "unreadable"}
        ) from exc

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=walk_error):
        here = Path(dirpath)
        keep_dirs = []
        for name in sorted(dirnames):
            full = here / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                if _link_escapes(full, root):
                    raise RunImportSymlinkEscape(
                        "a link in the folder points outside it", details={"path": rel}
                    )
                scan.warnings.append(f"symlink_skipped:{rel}")
                continue
            if name in _SKIP_DIRS:
                scan.warnings.append(f"dir_skipped:{rel}")
                continue
            if _UNSAFE_NAME_RE.search(name):
                scan.warnings.append("unsafe_name_skipped")
                continue
            keep_dirs.append(name)
        dirnames[:] = keep_dirs
        for name in sorted(filenames):
            full = here / name
            rel = full.relative_to(root).as_posix()
            if name in _SKIP_FILES:
                continue
            if _UNSAFE_NAME_RE.search(name):
                scan.warnings.append("unsafe_name_skipped")
                continue
            try:
                st = full.lstat()
            except OSError as exc:
                raise RunImportPathInvalid(
                    f"{rel} cannot be read", details={"path": rel, "reason": "unreadable"}
                ) from exc
            if stat.S_ISLNK(st.st_mode):
                if _link_escapes(full, root):
                    raise RunImportSymlinkEscape(
                        "a link in the folder points outside it", details={"path": rel}
                    )
                scan.warnings.append(f"symlink_skipped:{rel}")
                continue
            if not stat.S_ISREG(st.st_mode):
                scan.warnings.append(f"special_file_skipped:{rel}")
                continue
            meta = "/" not in rel and (name in META_FILES or name == "run.json")
            limit = limits.max_meta_file_bytes if meta else limits.max_file_bytes
            if st.st_size > limit:
                raise RunImportTooLarge(
                    f"{rel} is too large",
                    details={"what": "file", "path": rel, "limit": limit, "value": st.st_size},
                )
            total += st.st_size
            if total > limits.max_total_bytes:
                raise RunImportTooLarge(
                    "the folder is too large",
                    details={"what": "total", "limit": limits.max_total_bytes, "value": total},
                )
            scan.files.append(ScannedFile(rel, full, st.st_size, dev=st.st_dev, ino=st.st_ino))
            if len(scan.files) > limits.max_files:
                raise RunImportTooLarge(
                    "the folder has too many files",
                    details={"what": "files", "limit": limits.max_files, "value": len(scan.files)},
                )
    if not any(scan.get(name) for name in ("run.json", "metrics.jsonl", "metrics.json", "stdout.log")):
        raise RunImportInvalid(
            "the folder has no run.json, metrics.jsonl, metrics.json or stdout.log",
            details={"path": str(src)},
        )
    scan.files = _plan_destinations(scan.files, scan.warnings)
    return scan


def destination_name(rel: str) -> str:
    """Where a source file goes inside the run directory (before collisions are resolved)."""
    if rel == "run.json":
        return SOURCE_RUN_JSON
    if "/" not in rel and rel in META_FILES:
        return rel
    if rel.startswith("artifacts/"):
        return rel
    return f"artifacts/{rel}"


def _name_key(path: str) -> str:
    """Collision key: case-insensitive and normalisation-insensitive (APFS / NTFS defaults)."""
    return unicodedata.normalize("NFC", path).casefold()


class _DestinationPlan:
    """Destination names taken so far: files and the folders above them."""

    def __init__(self) -> None:
        self.files: set[str] = {_name_key("run.json")}  # Orange's own record
        self.dirs: set[str] = set()

    def free(self, dest: str) -> bool:
        key = _name_key(dest)
        if key in self.files or key in self.dirs:
            return False
        parts = key.split("/")
        return not any("/".join(parts[:i]) in self.files for i in range(1, len(parts)))

    def take(self, dest: str) -> None:
        key = _name_key(dest)
        self.files.add(key)
        parts = key.split("/")
        self.dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))


def _plan_destinations(files: list[ScannedFile], warnings: list[str]) -> list[ScannedFile]:
    """Give every file a destination; files that keep their own name (``metrics.jsonl``,
    ``artifacts/…``, ``run.json``) are placed first, so a moved file never displaces them."""
    plan = _DestinationPlan()
    keeps = [f for f in files if destination_name(f.rel) in (f.rel, SOURCE_RUN_JSON)]
    moved = [f for f in files if destination_name(f.rel) not in (f.rel, SOURCE_RUN_JSON)]
    planned: dict[str, ScannedFile] = {}
    for f in [*keeps, *moved]:
        candidates = [destination_name(f.rel)] + [
            f"{_RENAMED_DIR}{'' if n == 1 else f'-{n}'}/{f.rel}" for n in range(1, _MAX_RENAMES + 1)
        ]
        dest = next((c for c in candidates if plan.free(c)), None)
        if dest is None:
            raise RunImportPathInvalid(
                f"{f.rel} collides with other file names", details={"path": f.rel, "reason": "name_collision"}
            )
        if len(dest) > _MAX_DEST_CHARS:
            raise RunImportPathInvalid(
                f"the path of {f.rel} is too long", details={"path": f.rel[:300], "reason": "name_too_long"}
            )
        if dest != candidates[0]:
            warnings.append(f"renamed:{dest}")
        plan.take(dest)
        planned[f.rel] = ScannedFile(f.rel, f.path, f.size, dest=dest, dev=f.dev, ino=f.ino)
    return [planned[f.rel] for f in files]


_NO_SPACE = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def _changed(rel: str) -> RunImportPathInvalid:
    return RunImportPathInvalid(
        f"{rel} changed while it was imported", details={"path": rel, "reason": "changed"}
    )


def _unreadable(rel: str, exc: OSError) -> RunImportPathInvalid:
    log.info("run import: cannot read %s: %s", rel, exc)
    return RunImportPathInvalid(f"{rel} cannot be read", details={"path": rel, "reason": "unreadable"})


def storage_error(exc: OSError) -> RunImportStorageFailed:
    """:class:`RunImportStorageFailed` for an ``OSError`` while writing into the workspace."""
    reason = "no_space" if exc.errno in _NO_SPACE else "write_failed"
    log.warning("run import: writing into the workspace failed: %s", exc)
    return RunImportStorageFailed(f"copying into the workspace failed: {exc}", details={"reason": reason})


def _open_scanned(f: ScannedFile) -> int:
    """File descriptor of exactly the scanned file (no link followed, same device and inode)."""
    try:
        fd = os.open(f.path, _OPEN_FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOENT, errno.ENXIO):
            raise _changed(f.rel) from exc  # replaced by a link / removed / became a FIFO
        raise _unreadable(f.rel, exc) from exc
    try:
        st = os.fstat(fd)
        same_file = not f.ino or (st.st_dev, st.st_ino) == (f.dev, f.ino)
        if not same_file or not stat.S_ISREG(st.st_mode) or st.st_size != f.size:
            raise _changed(f.rel)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _copy_one(f: ScannedFile, target: Path) -> CopiedFile:
    fd = _open_scanned(f)
    with os.fdopen(fd, "rb") as src_fh:
        st = os.fstat(src_fh.fileno())
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            out = open(target, "xb")
        except OSError as exc:
            raise storage_error(exc) from exc
        h = hashlib.sha256()
        size = 0
        with out:
            while size < f.size:
                try:
                    chunk = src_fh.read(min(_CHUNK, f.size - size))
                except OSError as exc:
                    raise _unreadable(f.rel, exc) from exc
                if not chunk:
                    raise _changed(f.rel)  # shorter than scanned
                h.update(chunk)
                try:
                    out.write(chunk)
                except OSError as exc:
                    raise storage_error(exc) from exc
                size += len(chunk)
            try:
                if src_fh.read(1):
                    raise _changed(f.rel)  # still growing: a run that has not finished
            except OSError as exc:
                raise _unreadable(f.rel, exc) from exc
        try:
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.chmod(target, (st.st_mode & 0o777) | 0o600)
        except OSError as exc:
            raise storage_error(exc) from exc
    return CopiedFile(f.dest, size, h.hexdigest())


def copy_files(scan: ScanResult, dest: Path) -> list[CopiedFile]:
    """Copy every scanned file into ``dest`` under its planned name, hashing while copying
    (``run.json`` becomes :data:`SOURCE_RUN_JSON`). Raises ``run.import_path_invalid``
    (``unreadable`` / ``changed``) or :class:`RunImportStorageFailed`."""
    copied: list[CopiedFile] = []
    for f in scan.files:
        planned = f if f.dest else ScannedFile(f.rel, f.path, f.size, destination_name(f.rel), f.dev, f.ino)
        copied.append(_copy_one(planned, dest / PurePosixPath(planned.dest)))
    return copied


def content_fingerprint(copied: list[CopiedFile]) -> str:
    """SHA-256 over the sorted ``(path, size, sha256)`` of the stored files: the same folder imported
    twice (a retry after a client timeout, a second copy of it) has the same fingerprint."""
    lines = sorted(f"{c.rel}\0{c.size}\0{c.sha256}" for c in copied)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ============================================================================================
# run.json
# ============================================================================================

_OWNED_KEYS = frozenset(
    {
        "schema_version",
        "run_id",
        "experiment_id",
        "files",
        "source",
        "provenance_status",
        "missing_provenance",
        "origin",
    }
)
_PROVENANCE_KEYS = (
    "contract_sha256",
    "git_commit",
    "git_dirty",
    "git_dirty_sha256",
    "config_sha256",
    "env_lock_sha256",
    "env_lock_path",
    "data_manifest_sha256",
    "trace_id",
)
_ALIASES = {
    "contract_hash": "contract_sha256",
    "git_sha": "git_commit",
    "commit": "git_commit",
    "git_diff_sha256": "git_dirty_sha256",
    "config_hash": "config_sha256",
    "env_lock_hash": "env_lock_sha256",
    "data_manifest_hash": "data_manifest_sha256",
    "start_time": "started_at",
    "end_time": "ended_at",
    "returncode": "exit_code",
    "argv": "command",
}
_MAX_EXTRA_BYTES = 256 * 1024
_MAX_NOTES = 20_000
_MAX_COMMAND_ARGS = 4096
_MAX_LABELS = 64
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
#: Top-level :class:`RunRecord` fields an import may drop when they still fail validation.
_DROPPABLE = (
    "status", "spec", "command", "started_at", "ended_at", "exit_code", "cost", "provenance",
    "backend", "labels", "notes", "extra",
)  # fmt: skip


#: ISO text that stops at the hour, with or without a zone (``2027-01-02T09``, ``2027-01-02 09+08:00``).
_NO_MINUTES = re.compile(r"[T ]\d\d(?:[+-]|$)", re.IGNORECASE)
_DATE_CHARS = 10


def parse_time(value: Any) -> tuple[datetime | None, TimeKind]:
    """``(time in UTC, how it is written)``: Unix seconds, or ISO text. Without a zone it is read as UTC."""
    if isinstance(value, bool):
        return None, "no_zone"
    if isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value < 1e11:
        return datetime.fromtimestamp(float(value), tz=UTC), "zoned"
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None, "no_zone"
        kind: TimeKind = "no_zone" if dt.tzinfo is None else "zoned"
        if len(text) <= _DATE_CHARS or _NO_MINUTES.search(text):
            kind = "date_only"
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC), kind
    return None, "no_zone"


def _seeds(value: Any) -> dict[str, int] | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return {"seed": value}
    if (
        isinstance(value, list)
        and value
        and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
    ):
        return {"seed" if len(value) == 1 else f"seed_{i}": v for i, v in enumerate(value)}
    if isinstance(value, dict):
        out = {str(k)[:64]: v for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool)}
        return out or None
    return None


def _gpu_vendor(name: str) -> str:
    low = name.lower()
    for vendor, needles in (
        ("nvidia", ("nvidia", "tesla", "geforce", "quadro", "rtx", "a100", "h100", "h200", "v100", "l40")),
        ("apple", ("apple",)),
        ("amd", ("amd", "radeon", "instinct", "mi300", "mi250")),
        ("intel", ("intel", "arc ", "gaudi")),
    ):
        if any(n in low for n in needles):
            return vendor
    return "other"


def _gpu(value: Any) -> Any:
    if isinstance(value, str):
        return {"name": value[:200], "vendor": _gpu_vendor(value)}
    if isinstance(value, dict) and isinstance(value.get("name"), str) and "vendor" not in value:
        return {**value, "vendor": _gpu_vendor(value["name"])}
    return value


def _hardware(value: Any, warnings: list[str]) -> Hardware | None:
    if not isinstance(value, dict):
        return None
    data = dict(value)
    gpus = data.get("gpus")
    if isinstance(gpus, list):
        data["gpus"] = [_gpu(g) for g in gpus[:64]]
    for key in ("memory_gb", "cpus"):
        if isinstance(data.get(key), bool):
            data.pop(key)
    allowed = set(Hardware.model_fields)
    dropped = sorted(set(data) - allowed)
    if dropped:
        warnings.append("hardware_keys_dropped")
    try:
        hw = Hardware.model_validate({k: v for k, v in data.items() if k in allowed})
    except ValidationError:
        warnings.append("invalid_field:hardware")
        return None
    return hw if hw.has_facts() else None  # {} or only a host name is not hardware information


def _drop_invalid(model: type, data: dict[str, Any], warnings: list[str], prefix: str) -> Any:
    """Validate ``data`` as ``model``; fields that fail are dropped one by one (with a warning)."""
    current = dict(data)
    for _ in range(len(current) + 1):
        try:
            return model.model_validate(current)
        except ValidationError as exc:
            bad = {str(err["loc"][0]) for err in exc.errors(include_url=False) if err["loc"]}
            if not bad or not bad & set(current):
                return model()
            for key in sorted(bad & set(current)):
                warnings.append(f"invalid_field:{prefix}{key}")
                current.pop(key)
    return model()


def parse_source_record(raw: bytes | None) -> tuple[dict[str, Any], list[str]]:
    """Fields of an imported ``run.json`` mapped onto :class:`RunRecord` keys, plus warnings."""
    if raw is None:
        return {}, []
    warnings: list[str] = []
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}, ["run_json_unreadable"]
    if not isinstance(data, dict):
        return {}, ["run_json_not_object"]
    flat: dict[str, Any] = {}
    nested = data.get("provenance")
    top = {k: v for k, v in data.items() if k != "provenance"}
    for source in (nested if isinstance(nested, dict) else {}, top):
        for key, value in source.items():
            name = _ALIASES.get(key, key)
            if value is not None or name not in flat:  # an explicit null says nothing
                flat[name] = value
    if "seed" in flat and flat.get("seeds") is None:
        flat["seeds"] = flat.pop("seed")
    lock = flat.get("env_lock")
    if isinstance(lock, dict):
        for key in ("sha256", "path"):
            if flat.get(f"env_lock_{key}") is None:
                flat[f"env_lock_{key}"] = lock.get(key)
        unknown = any(v is not None for k, v in lock.items() if k not in ("sha256", "path"))
        if flat["env_lock_sha256"] is not None or not unknown:
            flat.pop("env_lock")
        # else: it may name the hash in a way Orange does not know; kept, so nothing is detected
    return flat, warnings


def single_seed(fields: dict[str, Any]) -> int | None:
    """The run's seed when ``run.json`` names exactly one seed value (``seed: 3``, or
    ``{"torch": 3, "numpy": 3}``); ledger values without their own seed get it."""
    seeds = _seeds(fields.get("seeds"))
    values = set(seeds.values()) if seeds else set()
    return next(iter(values)) if len(values) == 1 else None


#: Folders searched for an environment lock, in order (directly in the run folder first).
_LOCK_DIRS = ("", "env", "artifacts", "artifacts/env")
_MAX_LOCK_READ_BYTES = 1024 * 1024


def _pinned_requirements_file(path: Path) -> bool:
    """A ``requirements.txt`` copy that is fully pinned (at most 1 MiB, UTF-8; a leading BOM is ok)."""
    try:
        if path.stat().st_size > _MAX_LOCK_READ_BYTES:
            return False
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return False
    return is_pinned_requirements(text)


def env_lock_fields(
    fields: dict[str, Any],
    scan: ScanResult,
    staged: Path,
    sha_of: Mapping[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Environment-lock fields the imported files add to what run.json says, plus warnings."""
    spec = fields.get("spec")
    if (
        fields.get("env_lock_sha256") is not None
        or fields.get("env_lock") is not None
        or (isinstance(spec, dict) and spec.get("env_lock") is not None)
    ):
        return {}, []
    path = fields.get("env_lock_path")
    if path is not None:
        if isinstance(path, str):
            try:
                rel = check_relative_path(path)
            except ValueError:
                return {}, []
            f = scan.get(rel)
            if f is not None:
                return {"env_lock_sha256": sha_of[f.dest]}, []
        return {}, []
    candidates: list[ScannedFile] = []
    for folder in _LOCK_DIRS:
        candidates.extend(
            sorted(
                (
                    f
                    for f in scan.files
                    if f.rel.rpartition("/")[0] == folder and f.rel.rpartition("/")[2] in LOCK_NAMES
                ),
                key=lambda f: f.rel,
            )
        )
    if not candidates:
        for folder in _LOCK_DIRS:
            for f in sorted(
                (
                    f
                    for f in scan.files
                    if f.rel.rpartition("/")[0] == folder and f.rel.rpartition("/")[2] == "requirements.txt"
                ),
                key=lambda f: f.rel,
            ):
                if _pinned_requirements_file(staged / f.dest):
                    candidates.append(f)
    if not candidates:
        return {}, []
    if len({sha_of[f.dest] for f in candidates}) != 1:
        return {}, []  # several different locks: Orange does not guess
    first = candidates[0]
    return (
        {"env_lock_path": first.dest, "env_lock_sha256": sha_of[first.dest]},
        [f"env_lock_detected:{first.dest}"],
    )


def _command(value: Any, fields: dict[str, Any], warnings: list[str]) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list) and all(isinstance(a, str) for a in value):
        if len(value) > _MAX_COMMAND_ARGS or sum(len(a) for a in value) > _MAX_EXTRA_BYTES:
            warnings.append("invalid_field:command")
            return None
        return value
    if isinstance(value, str):
        fields["command_text"] = value[:_MAX_EXTRA_BYTES]
    else:
        warnings.append("invalid_field:command")
    return None


def _labels(value: Any, warnings: list[str]) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        warnings.append("invalid_field:labels")
        return {}
    out: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(raw, (str, int, float)):
            continue
        k, v = str(key)[:64], str(raw)[:500]
        if not k.strip() or _CONTROL_RE.search(k) or _CONTROL_RE.search(v):
            continue
        if len(out) >= _MAX_LABELS:
            warnings.append("labels_truncated")
            break
        out[k] = v
    return out


def _notes(value: Any, warnings: list[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        warnings.append("invalid_field:notes")
        return None
    if len(value) > _MAX_NOTES:
        warnings.append("notes_truncated")
        return value[:_MAX_NOTES]
    return value


def _json_safe(value: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    try:
        text = json.dumps(value, default=str)
    except (ValueError, TypeError, RecursionError):
        warnings.append("extra_dropped")
        return {}
    if len(text) > _MAX_EXTRA_BYTES:
        warnings.append("extra_dropped")
        return {}
    return json.loads(text)


def _record(values: dict[str, Any], warnings: list[str]) -> RunRecord:
    """:class:`RunRecord` from ``values``; a field that still fails validation is dropped with a
    warning (``invalid_field:<name>``) instead of failing the import."""
    current = dict(values)
    for _ in range(len(_DROPPABLE) + 1):
        try:
            return RunRecord.model_validate(current)
        except ValidationError as exc:
            bad = {str(err["loc"][0]) for err in exc.errors(include_url=False) if err["loc"]}
            droppable = sorted(bad & set(_DROPPABLE) & set(current))
            if not droppable:
                raise
            for key in droppable:
                warnings.append(f"invalid_field:{key}")
                current.pop(key)
    return RunRecord.model_validate(current)


def build_record(
    fields: dict[str, Any],
    *,
    run_id: str,
    experiment_id: str,
    point_id: str | None,
    warnings: list[str],
) -> RunRecord:
    """A :class:`RunRecord` from parsed source fields (invalid values dropped with warnings)."""
    fields = dict(fields)
    known = set(RunRecord.model_fields) | set(_PROVENANCE_KEYS) | {"seeds", "hardware", "host", "backend"}
    owned = {k: fields.pop(k) for k in list(fields) if k in _OWNED_KEYS}
    prov_data = {k: fields.pop(k) for k in _PROVENANCE_KEYS if k in fields and fields[k] is not None}
    seeds_raw = fields.pop("seeds", None)
    seeds = _seeds(seeds_raw)
    if seeds_raw is not None and seeds is None:
        warnings.append("invalid_field:seeds")
    if seeds:
        prov_data["seeds"] = seeds
    hw = _hardware(fields.pop("hardware", None), warnings)
    if hw is not None:
        prov_data["hardware"] = hw
    provenance = _drop_invalid(Provenance, prov_data, warnings, "")

    backend_raw = fields.pop("backend", None)
    host = fields.pop("host", None)
    backend_data: dict[str, Any] = {}
    if isinstance(backend_raw, dict):
        backend_data = {k: v for k, v in backend_raw.items() if k in BackendRef.model_fields}
    elif isinstance(backend_raw, str):
        backend_data = {"id": backend_raw}
    if isinstance(host, str) and "host" not in backend_data:
        backend_data["host"] = host
    backend = _drop_invalid(BackendRef, backend_data, warnings, "backend.")

    started, _ = parse_time(fields.pop("started_at", None))
    ended, _ = parse_time(fields.pop("ended_at", None))
    exit_raw = fields.pop("exit_code", None)
    exit_code = exit_raw if isinstance(exit_raw, int) and not isinstance(exit_raw, bool) else None
    if exit_raw is not None and exit_code is None:
        warnings.append("invalid_field:exit_code")
    status_raw = fields.pop("status", None)
    status: RunStatus = status_from_exit_code(exit_code)
    if status_raw in ("succeeded", "failed", "cancelled", "unknown"):
        status = status_raw
    cost = None
    cost_raw = fields.pop("cost", None)
    if isinstance(cost_raw, (int, float)) and not isinstance(cost_raw, bool):
        cost_raw = {"amount": cost_raw}
    if isinstance(cost_raw, dict):
        cost = _drop_invalid(
            RunCost, {k: v for k, v in cost_raw.items() if k in RunCost.model_fields}, warnings, "cost."
        )
    spec = None
    spec_raw = fields.pop("spec", None)
    if isinstance(spec_raw, dict):
        try:
            spec = RunSpec.model_validate(spec_raw)
        except ValidationError:
            warnings.append("invalid_field:spec")
    command = _command(fields.pop("command", None), fields, warnings)
    labels = _labels(fields.pop("labels", None), warnings)
    notes = _notes(fields.pop("notes", None), warnings)
    fields.pop("metrics_summary", None)  # recomputed from the metrics files
    extra = {k: v for k, v in fields.items() if k not in known and v is not None}
    if owned:
        extra["original"] = owned
    return _record(
        {
            "run_id": run_id,
            "experiment_id": experiment_id,
            "point_id": point_id,
            "origin": "import",
            "status": status,
            "spec": spec,
            "command": command,
            "started_at": started,
            "ended_at": ended,
            "exit_code": exit_code,
            "cost": cost,
            "provenance": provenance,
            "backend": backend,
            "labels": labels,
            "notes": notes,
            "extra": _json_safe(extra, warnings),
            "source": RunSource(kind="import"),
        },
        warnings,
    )


# ============================================================================================
# metrics
# ============================================================================================


@dataclass(frozen=True)
class MetricValue:
    name: str
    value: float
    unit: str | None
    split: str | None
    seed: int | None
    step: int | None
    file: str
    """``metrics.jsonl`` / ``metrics.json`` (name inside the run directory)."""
    line: int | None = None
    key: str | None = None

    @property
    def key_tuple(self) -> tuple[str, str | None, int | None]:
        return (self.name, self.split, self.seed)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _opt_str(value: Any, limit: int) -> str | None:
    if isinstance(value, str) and value.strip() and not re.search(r"[\x00-\x1f\x7f]", value):
        return value.strip()[:limit]
    return None


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _metric(
    name: Any,
    value: Any,
    ctx: dict[str, Any],
    file: str,
    line: int | None,
    key: str | None,
    default_seed: int | None = None,
) -> MetricValue | None:
    number = _number(value)
    if number is None or not isinstance(name, str) or not METRIC_NAME_RE.match(name.strip() or "\x00"):
        return None
    seed = _opt_int(ctx.get("seed"))
    return MetricValue(
        name=name.strip(),
        value=number,
        unit=_opt_str(ctx.get("unit"), 32),
        split=_opt_str(ctx.get("split"), 64),
        seed=default_seed if seed is None else seed,
        step=_opt_int(ctx.get("step")),
        file=file,
        line=line,
        key=key,
    )


def metrics_of_line(obj: dict[str, Any], number: int, default_seed: int | None = None) -> list[MetricValue]:
    """The metric values of one ``metrics.jsonl`` line, exactly as the import reads them: the
    ``{"name", "value", …}`` row form, or the wide form whose non-reserved columns are metrics
    (``split``, ``seed``, ``unit``, ``step`` shared by the line). Invalid values are left out;
    a value without its own seed gets ``default_seed``."""
    if "name" in obj and "value" in obj:
        m = _metric(obj.get("name"), obj.get("value"), obj, "metrics.jsonl", number, None, default_seed)
        return [m] if m is not None else []
    out: list[MetricValue] = []
    for col, value in obj.items():
        if col in _RESERVED_COLUMNS:
            continue
        m = _metric(col, value, obj, "metrics.jsonl", number, None, default_seed)
        if m is not None:
            out.append(m)
    return out


@dataclass
class MetricsResult:
    final: dict[tuple[str, str | None, int | None], MetricValue] = field(default_factory=dict)
    lines: int = 0
    skipped: int = 0


def parse_metrics(
    jsonl: Path | None,
    final_json: Path | None,
    limits: ImportLimits,
    *,
    default_seed: int | None = None,
) -> tuple[MetricsResult, list[str]]:
    """Ledger candidates from ``metrics.jsonl`` (last value per key) and ``metrics.json`` (wins).

    A value without its own ``seed`` gets ``default_seed`` (the run's only seed, :func:`single_seed`)."""
    result = MetricsResult()
    warnings: list[str] = []
    if jsonl is not None:
        with open(jsonl, encoding="utf-8", errors="replace") as fh:
            for number, line in enumerate(fh, start=1):
                if number > limits.max_metric_lines:
                    warnings.append("metrics_truncated")
                    break
                text = line.strip()
                if not text:
                    continue
                result.lines += 1
                try:
                    obj = json.loads(text)
                except (ValueError, RecursionError):
                    result.skipped += 1
                    continue
                if not isinstance(obj, dict):
                    result.skipped += 1
                    continue
                found = metrics_of_line(obj, number, default_seed)
                for m in found:
                    result.final[m.key_tuple] = m
                if not found:
                    result.skipped += 1
    if final_json is not None:
        try:
            data = json.loads(final_json.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            warnings.append("metrics_json_unreadable")
            data = None
        if isinstance(data, dict) and isinstance(data.get("metrics"), (dict, list)):
            data = data["metrics"]
        items: list[tuple[Any, Any, dict[str, Any], str | None]] = []
        if isinstance(data, dict):
            for name, value in data.items():
                if isinstance(value, dict):
                    items.append((name, value.get("value"), value, str(name)))
                else:
                    items.append((name, value, {}, str(name)))
        elif isinstance(data, list):
            for i, obj in enumerate(data):
                if isinstance(obj, dict):
                    items.append((obj.get("name"), obj.get("value"), obj, f"[{i}]"))
        for name, value, ctx, key in items:
            m = _metric(name, value, ctx, "metrics.json", None, key, default_seed)
            if m is None:
                result.skipped += 1
                continue
            result.final[m.key_tuple] = m
    if result.skipped:
        warnings.append(f"metrics_skipped:{result.skipped}")
    if len(result.final) > limits.max_ledger_entries:
        raise RunImportTooLarge(
            "too many distinct metrics",
            details={"what": "metrics", "limit": limits.max_ledger_entries, "value": len(result.final)},
        )
    return result, warnings


def metrics_summary(values: list[MetricValue], limit: int = 100) -> dict[str, float]:
    """``name`` (plus ``/split`` and ``#seed`` when several exist) → value, for lists and run.json."""
    by_name: dict[str, int] = {}
    for v in values:
        by_name[v.name] = by_name.get(v.name, 0) + 1
    out: dict[str, float] = {}
    for v in values:
        key = v.name
        if by_name[v.name] > 1:
            if v.split:
                key += f"/{v.split}"
            if v.seed is not None:
                key += f"#{v.seed}"
        out[key] = v.value
        if len(out) >= limit:
            break
    return out


def file_entries(copied: list[CopiedFile]) -> list[FileEntry]:
    return [FileEntry(path=c.rel, bytes=c.size, sha256=c.sha256) for c in copied]
