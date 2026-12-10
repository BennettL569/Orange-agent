"""Reading, copying and hashing data files (plan §5.10 "数据集登记", §5.17).

* :func:`scan_source` validates a file or folder outside the workspace that the user imports and lists
  its files. The walk never follows links: a link that points outside the folder aborts the import
  (:class:`~orange_core.datasets.errors.DataImportSymlinkEscape`), links inside it, special files and
  ``.git`` / ``__pycache__`` folders are skipped with a warning. Hidden files and folders (``.x``:
  ``.gitattributes``, ``.zenodo.json``, ``.cache/``) are skipped with a warning too, because
  :func:`walk_data` — the fingerprint, the status and ``MANIFEST.sha256`` — never counts hidden names:
  one rule for both, so a dataset is ``ok`` right after its import. Limits: :class:`DataImportLimits`.
* :func:`copy_files` copies the scanned files, hashing while copying. Each file is opened with
  ``O_NOFOLLOW | O_NONBLOCK`` and must still be the scanned file (same device and inode, regular, the
  scanned size; one more byte must not exist): a file swapped for a link or still being written aborts
  the copy (``data.path_invalid``, reason ``changed``).
* :func:`walk_data` lists the regular files below a folder of the workspace's ``data/`` without following
  links (links and names Orange cannot write into a manifest are reported, never hashed).
* :class:`HashCache` (``<cache>/data-hashes.json``, rebuildable) remembers the SHA-256 of a file by its
  path, size, modification time and inode, so unchanged files are not hashed again.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from orange_core.datasets.errors import (
    DataImportSymlinkEscape,
    DataImportTooLarge,
    DataPathInvalid,
    DataStorageFailed,
)

__all__ = [
    "CopiedFile",
    "DataImportLimits",
    "DataWalk",
    "HashCache",
    "ScanResult",
    "ScannedFile",
    "copy_files",
    "fingerprint",
    "make_read_only",
    "scan_source",
    "storage_error",
    "walk_data",
]

log = logging.getLogger(__name__)

_CHUNK = 1024 * 1024
_SKIP_DIRS = frozenset({".git", "__pycache__", ".ipynb_checkpoints", ".hg", ".svn"})
_SKIP_FILES = frozenset({".DS_Store", "Thumbs.db"})
#: At most this many ``hidden_skipped`` warnings per import (a folder copied from a macOS external disk can
#: hold one ``._name`` file per data file; the register path caps its link warnings the same way).
_HIDDEN_WARNINGS_CAP = 50
#: Names a ``sha256sum`` manifest line cannot carry as they are (control characters, backslash).
_UNSAFE_NAME_RE = re.compile(r"[\x00-\x1f\x7f\\]")
_NO_SPACE = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)
HASH_CACHE_VERSION = 1


@dataclass(frozen=True)
class DataImportLimits:
    max_files: int = 100_000
    max_total_bytes: int = 64 * 1024**3
    #: Bytes that must stay free on the workspace's disk after the copy.
    reserve_bytes: int = 256 * 1024**2


@dataclass(frozen=True)
class ScannedFile:
    rel: str
    """POSIX path relative to the imported folder (the file name for a single file)."""
    path: Path
    size: int
    dev: int = 0
    ino: int = 0


@dataclass
class ScanResult:
    root: Path
    single_file: bool
    files: list[ScannedFile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


@dataclass(frozen=True)
class CopiedFile:
    rel: str
    size: int
    sha256: str


def _hidden(name: str) -> bool:
    """Hidden names (``.x``) are never data: :func:`scan_source` skips them and :func:`walk_data` does
    not count them (one rule, so an import and its fingerprint agree)."""
    return name.startswith(".")


def _inside(child: Path, root: Path) -> bool:
    return child == root or root in child.parents


def _link_escapes(link: Path, root: Path) -> bool:
    try:
        target = link.resolve()
    except (RuntimeError, OSError):
        return False
    return not _inside(target, root)


def storage_error(exc: OSError) -> DataStorageFailed:
    reason = "no_space" if exc.errno in _NO_SPACE else "write_failed"
    log.warning("data: writing into the workspace failed: %s", exc)
    return DataStorageFailed(f"writing into data/ failed: {exc}", details={"reason": reason})


def _check_source_location(src: Path, root: Path, workspace_root: Path | None) -> None:
    if workspace_root is None:
        return
    ws = workspace_root.resolve()
    if _inside(ws, root):
        raise DataPathInvalid(
            "the folder contains the workspace itself",
            details={"path": str(src), "reason": "contains_workspace"},
        )
    from orange_core.cache_location import workspace_paths_for

    cache = workspace_paths_for(ws).cache_dir
    for state_dir in (ws / ".orange", ws / ".orange-cache", cache, ws / ".git", ws / "data"):
        try:
            resolved = state_dir.resolve()
        except OSError:
            continue
        if _inside(root, resolved):
            raise DataPathInvalid(
                "the path is part of this workspace's own files (register files under data/ instead)",
                details={"path": str(src), "reason": "inside_workspace_state"},
            )


def scan_source(
    raw: str | os.PathLike[str], limits: DataImportLimits, *, workspace_root: Path | None = None
) -> ScanResult:
    """Validate the file or folder to import and list its files (see the module docstring)."""
    src = Path(raw).expanduser()
    if not src.is_absolute():
        raise DataPathInvalid(
            "give the path as an absolute path", details={"path": str(raw), "reason": "not_absolute"}
        )
    if src.is_symlink():
        raise DataPathInvalid("the path is a link", details={"path": str(src), "reason": "link"})
    if not src.exists():
        raise DataPathInvalid("the path does not exist", details={"path": str(src), "reason": "not_found"})
    root = src.resolve()
    _check_source_location(src, root, workspace_root)
    if root.is_file():
        st = root.lstat()
        if root.name in _SKIP_FILES or _UNSAFE_NAME_RE.search(root.name) or _hidden(root.name):
            raise DataPathInvalid(
                "this file name cannot be imported", details={"path": root.name, "reason": "unsafe_name"}
            )
        _check_total(limits, 1, st.st_size)
        return ScanResult(
            root=root,
            single_file=True,
            files=[ScannedFile(root.name, root, st.st_size, st.st_dev, st.st_ino)],
        )
    if not root.is_dir():
        raise DataPathInvalid(
            "neither a file nor a folder", details={"path": str(src), "reason": "not_directory"}
        )
    scan = ScanResult(root=root, single_file=False)
    total = 0
    hidden = 0

    def skip_hidden(rel: str) -> None:
        nonlocal hidden
        hidden += 1
        if hidden <= _HIDDEN_WARNINGS_CAP:
            scan.warnings.append(f"hidden_skipped:{rel}")

    def walk_error(exc: OSError) -> None:
        where = Path(exc.filename) if exc.filename else root
        rel = where.relative_to(root).as_posix() if _inside(where, root) else str(where)
        raise DataPathInvalid(
            "a folder in it cannot be read", details={"path": rel, "reason": "unreadable"}
        ) from exc

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=walk_error):
        here = Path(dirpath)
        keep = []
        for name in sorted(dirnames):
            full = here / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                if _link_escapes(full, root):
                    raise DataImportSymlinkEscape(
                        "a link in the folder points outside it", details={"path": rel}
                    )
                scan.warnings.append(f"symlink_skipped:{rel}")
                continue
            if name in _SKIP_DIRS:
                scan.warnings.append(f"dir_skipped:{rel}")
                continue
            if _hidden(name):  # walk_data never counts hidden names: the import must not copy them
                skip_hidden(rel)
                continue
            if _UNSAFE_NAME_RE.search(name):
                scan.warnings.append("unsafe_name_skipped")
                continue
            keep.append(name)
        dirnames[:] = keep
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
                raise DataPathInvalid(
                    f"{rel} cannot be read", details={"path": rel, "reason": "unreadable"}
                ) from exc
            if stat.S_ISLNK(st.st_mode):
                if _link_escapes(full, root):
                    raise DataImportSymlinkEscape(
                        "a link in the folder points outside it", details={"path": rel}
                    )
                scan.warnings.append(f"symlink_skipped:{rel}")
                continue
            if _hidden(name):
                skip_hidden(rel)
                continue
            if not stat.S_ISREG(st.st_mode):
                scan.warnings.append(f"special_file_skipped:{rel}")
                continue
            total += st.st_size
            scan.files.append(ScannedFile(rel, full, st.st_size, st.st_dev, st.st_ino))
            _check_total(limits, len(scan.files), total)
    if not scan.files:
        raise DataPathInvalid(
            "the folder holds no file to import", details={"path": str(src), "reason": "empty"}
        )
    return scan


def _check_total(limits: DataImportLimits, files: int, total: int) -> None:
    if files > limits.max_files:
        raise DataImportTooLarge(
            "the folder has too many files",
            details={"what": "files", "limit": limits.max_files, "value": files},
        )
    if total > limits.max_total_bytes:
        raise DataImportTooLarge(
            "the data are too large",
            details={"what": "total", "limit": limits.max_total_bytes, "value": total},
        )


def _changed(rel: str) -> DataPathInvalid:
    return DataPathInvalid(f"{rel} changed while it was copied", details={"path": rel, "reason": "changed"})


def _unreadable(rel: str, exc: OSError) -> DataPathInvalid:
    log.info("data import: cannot read %s: %s", rel, exc)
    return DataPathInvalid(f"{rel} cannot be read", details={"path": rel, "reason": "unreadable"})


def _open_scanned(f: ScannedFile) -> int:
    try:
        fd = os.open(f.path, _OPEN_FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOENT, errno.ENXIO):
            raise _changed(f.rel) from exc
        raise _unreadable(f.rel, exc) from exc
    try:
        st = os.fstat(fd)
        same = not f.ino or (st.st_dev, st.st_ino) == (f.dev, f.ino)
        if not same or not stat.S_ISREG(st.st_mode) or st.st_size != f.size:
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
                    raise _changed(f.rel)
                h.update(chunk)
                try:
                    out.write(chunk)
                except OSError as exc:
                    raise storage_error(exc) from exc
                size += len(chunk)
            try:
                if src_fh.read(1):
                    raise _changed(f.rel)
            except OSError as exc:
                raise _unreadable(f.rel, exc) from exc
        try:
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.chmod(target, (st.st_mode & 0o777) | 0o600)
        except OSError as exc:
            raise storage_error(exc) from exc
    return CopiedFile(f.rel, size, h.hexdigest())


def copy_files(scan: ScanResult, dest: Path) -> list[CopiedFile]:
    """Copy every scanned file to ``dest / rel``, hashing while copying."""
    return [_copy_one(f, dest / PurePosixPath(f.rel)) for f in scan.files]


def fingerprint(entries: list[tuple[str, int, str]]) -> str:
    """SHA-256 over the sorted ``(path, size, sha256)`` lines (as ``experiments.importer.content_fingerprint``)."""
    lines = sorted(f"{rel}\0{size}\0{sha}" for rel, size, sha in entries)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def make_read_only(paths: list[Path]) -> None:
    """Remove the write bits of regular files (``data/raw`` is read-only; folders stay writable)."""
    for path in paths:
        try:
            st = path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_mode & 0o222:  # never a link (lstat)
                os.chmod(path, stat.S_IMODE(st.st_mode) & ~0o222)
        except OSError as exc:
            log.warning("data: cannot make %s read-only: %s", path, exc)


# ============================================================================================
# walking data/ and the hash cache
# ============================================================================================


@dataclass
class DataWalk:
    files: list[tuple[str, Path, os.stat_result]] = field(default_factory=list)
    """``(rel, path, lstat)`` of every regular file, sorted by ``rel``."""
    links: list[str] = field(default_factory=list)
    unsafe: list[str] = field(default_factory=list)


def walk_data(folder: Path, base: Path, *, exclude_top: frozenset[str] = frozenset()) -> DataWalk:
    """Regular files below ``folder`` (or ``folder`` itself when it is a file), with paths relative to
    ``base``. Links are listed, never followed; hidden names (``.x``) are skipped; names a manifest line
    cannot carry are listed as ``unsafe``. ``exclude_top``: names directly in ``folder`` to leave out."""
    out = DataWalk()
    try:
        st = folder.lstat()
    except OSError:
        return out
    if stat.S_ISLNK(st.st_mode):
        out.links.append(folder.relative_to(base).as_posix())
        return out
    if stat.S_ISREG(st.st_mode):
        out.files.append((folder.relative_to(base).as_posix(), folder, st))
        return out
    if not stat.S_ISDIR(st.st_mode):
        return out
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        here = Path(dirpath)
        keep = []
        for name in sorted(dirnames):
            full = here / name
            rel = full.relative_to(base).as_posix()
            if _hidden(name) or (here == folder and name in exclude_top):
                continue
            if full.is_symlink():
                out.links.append(rel)
                continue
            if _UNSAFE_NAME_RE.search(name):
                out.unsafe.append(rel)
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            if _hidden(name) or name in _SKIP_FILES or (here == folder and name in exclude_top):
                continue
            full = here / name
            rel = full.relative_to(base).as_posix()
            if _UNSAFE_NAME_RE.search(name):
                out.unsafe.append(rel)
                continue
            try:
                fst = full.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(fst.st_mode):
                out.links.append(rel)
            elif stat.S_ISREG(fst.st_mode):
                out.files.append((rel, full, fst))
    out.files.sort(key=lambda item: item[0])
    out.links.sort()
    out.unsafe.sort()
    return out


def _sha256_nofollow(path: Path) -> str:
    fd = os.open(path, _OPEN_FLAGS)
    h = hashlib.sha256()
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _stat_key(st: os.stat_result) -> list[int]:
    return [st.st_size, st.st_mtime_ns, st.st_ino]


class HashCache:
    """SHA-256 of data files by ``(path, size, mtime_ns, inode)``, stored in ``<cache>/data-hashes.json``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[str, list[Any]] = {}
        self.hashed = 0
        """Files hashed (not taken from the cache) since this object was made: tests and reports."""
        self._dirty = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == HASH_CACHE_VERSION:
                files = data.get("files")
                if isinstance(files, dict):
                    self.entries = {
                        k: v for k, v in files.items()
                        if isinstance(k, str) and isinstance(v, list) and len(v) == 4
                    }  # fmt: skip
        except (OSError, ValueError):
            pass

    def known(self, rel: str, st: os.stat_result) -> str | None:
        """The cached SHA-256 when the file did not change (same size, mtime and inode), else ``None``."""
        entry = self.entries.get(rel)
        if entry is not None and entry[:3] == _stat_key(st) and isinstance(entry[3], str):
            return entry[3]
        return None

    def sha256(self, rel: str, path: Path, st: os.stat_result) -> str:
        cached = self.known(rel, st)
        if cached is not None:
            return cached
        sha = _sha256_nofollow(path)
        self.hashed += 1
        # keyed by the stat seen *before* hashing: a file that changed meanwhile no longer matches it
        self.entries[rel] = [*_stat_key(st), sha]
        self._dirty = True
        return sha

    def remember(self, rel: str, path: Path, sha: str) -> None:
        """Record a hash computed elsewhere (while copying)."""
        try:
            st = path.lstat()
        except OSError:
            return
        self.entries[rel] = [*_stat_key(st), sha]
        self._dirty = True

    def prune(self, keep: set[str]) -> None:
        stale = [k for k in self.entries if k not in keep]
        for k in stale:
            del self.entries[k]
        self._dirty = self._dirty or bool(stale)

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".data-hashes.", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": HASH_CACHE_VERSION, "files": self.entries}, fh, separators=(",", ":"))
            os.replace(tmp, self.path)
            self._dirty = False
        except OSError as exc:  # a cache: never fatal
            log.warning("data: cannot write the hash cache %s: %s", self.path, exc)
