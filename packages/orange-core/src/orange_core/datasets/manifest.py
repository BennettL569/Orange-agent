"""``data/MANIFEST.sha256``: the integrity record of the workspace's data (plan §5.1, §5.10).

The manifest is in ``sha256sum`` format — one line ``<hex>  <path relative to data/>`` per regular file
below ``data/`` (``raw/``, ``processed/`` and anything else there), sorted by path, LF line endings — so
``cd data && sha256sum -c MANIFEST.sha256`` checks it without Orange. ``MANIFEST.sha256`` and
``DATASHEET.md`` themselves, hidden files and folders (``.DS_Store``, ``.git``, Orange's staging folder)
are left out. Links are never followed: they are listed in the status (the manifest cannot vouch for
what they point to), and so are names a manifest line cannot carry (control characters, backslash).

A run records the SHA-256 of this file as ``provenance.data_manifest_sha256`` (``run.json``,
``docs/dev/COMPUTE.md``); :func:`compare_recorded` says whether a run's recorded hash matches the current
manifest. Hashes come from the :class:`~orange_core.datasets.files.HashCache`, so unchanged files are not
read again. :func:`manifest_status` (what ``GET …/data/manifest`` and ``GET …/datasets`` answer) **reads no
file**: a file whose size, modification time or inode changed since it was hashed is ``changed``, and a file
the cache never saw (the workspace was copied to another computer, the cache was deleted) is ``unchecked``
— hashing it there could mean reading tens of GB inside a read request. :func:`check_files` (``POST
…/data/manifest:check``, ``orange data manifest --check``) hashes every file the cache cannot vouch for,
without rewriting the manifest; :func:`write_manifest` hashes what it needs.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from orange_core.datasets.errors import DataPathInvalid
from orange_core.datasets.files import HashCache, walk_data
from orange_core.paths import WorkspacePaths

__all__ = [
    "DATASHEET_NAME",
    "HASH_CACHE_NAME",
    "MANIFEST_NAME",
    "check_files",
    "compare_recorded",
    "data_root",
    "hash_cache",
    "manifest_sha256",
    "manifest_status",
    "read_manifest",
    "render_manifest",
    "write_atomic",
    "write_manifest",
]

MANIFEST_NAME = "MANIFEST.sha256"
DATASHEET_NAME = "DATASHEET.md"
HASH_CACHE_NAME = "data-hashes.json"
_EXCLUDE_TOP = frozenset({MANIFEST_NAME, DATASHEET_NAME})
_LIST_CAP = 50


def data_root(paths: WorkspacePaths) -> Path:
    """``data/`` (its real path: a ``data`` folder linked to another disk is the user's choice)."""
    try:
        return paths.data.resolve()
    except OSError:
        return paths.data


def hash_cache(paths: WorkspacePaths) -> HashCache:
    return HashCache(paths.cache_dir / HASH_CACHE_NAME)


def write_atomic(path: Path, data: bytes) -> bool:
    """Write ``data`` to ``path`` through a temporary file and :func:`os.replace` when it changes;
    a ``path`` that is a link is refused (never written through)."""
    try:
        if path.is_symlink():
            raise DataPathInvalid(f"{path.name} is a link", details={"path": path.name, "reason": "link"})
        if path.is_file() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def _entries(paths: WorkspacePaths, cache: HashCache) -> tuple[list[tuple[str, str, int]], Any]:
    root = data_root(paths)
    walk = walk_data(root, root, exclude_top=_EXCLUDE_TOP)
    entries = [(rel, cache.sha256(rel, path, st), st.st_size) for rel, path, st in walk.files]
    return entries, walk


def render_manifest(entries: list[tuple[str, str, int]]) -> str:
    """``sha256sum`` lines for ``(rel, sha256, size)`` entries, sorted by path."""
    return "".join(f"{sha}  {rel}\n" for rel, sha, _ in sorted(entries))


def read_manifest(paths: WorkspacePaths) -> tuple[bytes, dict[str, str]] | None:
    """The manifest's bytes and ``{path: sha256}``, or ``None`` when there is none (or it is a link)."""
    path = data_root(paths) / MANIFEST_NAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    out: dict[str, str] = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        sha, sep, rel = line.partition("  ")
        if sep and len(sha) == 64:
            out[rel] = sha.lower()
    return raw, out


def manifest_sha256(paths: WorkspacePaths) -> str | None:
    """SHA-256 of the current ``data/MANIFEST.sha256`` (what runs record), ``None`` without one."""
    current = read_manifest(paths)
    return hashlib.sha256(current[0]).hexdigest() if current is not None else None


def write_manifest(paths: WorkspacePaths, cache: HashCache | None = None) -> dict[str, Any]:
    """Regenerate ``data/MANIFEST.sha256`` (written only when its content changes); returns the status."""
    cache = cache or hash_cache(paths)
    entries, walk = _entries(paths, cache)
    text = render_manifest(entries)
    write_atomic(data_root(paths) / MANIFEST_NAME, text.encode("utf-8"))
    cache.prune({rel for rel, _, _ in entries})
    cache.save()
    return _status(paths, cache, written=True, walk=walk)


def manifest_status(paths: WorkspacePaths, cache: HashCache | None = None) -> dict[str, Any]:
    """How the current files compare with the manifest, without reading any file (see the module
    docstring)."""
    return _status(paths, cache or hash_cache(paths), written=False)


def check_files(paths: WorkspacePaths, cache: HashCache | None = None) -> dict[str, Any]:
    """Hash every file below ``data/`` whose hash the cache cannot vouch for (never hashed on this computer,
    or its size, modification time or inode changed), keep the hashes in the cache, and return the
    manifest status. Writes neither the manifest nor any workspace state; can take long (every such file
    is read)."""
    cache = cache or hash_cache(paths)
    root = data_root(paths)
    walk = walk_data(root, root, exclude_top=_EXCLUDE_TOP)
    for rel, path, st in walk.files:
        if cache.known(rel, st) is None:
            try:
                cache.sha256(rel, path, st)
            except OSError:  # unreadable: stays unchecked / changed in the status
                continue
    cache.save()
    return _status(paths, cache, written=False, walk=walk)


def _cap(items: list[str]) -> list[str]:
    return items[:_LIST_CAP]


def _status(paths: WorkspacePaths, cache: HashCache, *, written: bool, walk: Any = None) -> dict[str, Any]:
    root = data_root(paths)
    if walk is None:
        walk = walk_data(root, root, exclude_top=_EXCLUDE_TOP)
    current = read_manifest(paths)
    listed = current[1] if current is not None else {}
    added: list[str] = []
    changed: list[str] = []
    unchecked: list[str] = []
    on_disk: set[str] = set()
    total = 0
    for rel, _path, st in walk.files:
        on_disk.add(rel)
        total += st.st_size
        if rel not in listed:
            added.append(rel)
            continue
        known = cache.known(rel, st)
        if known is None and cache.entries.get(rel) is None:
            unchecked.append(rel)  # never hashed on this computer: not read here (check_files reads it)
            continue
        if known != listed[rel]:
            changed.append(rel)
    removed = sorted(rel for rel in listed if rel not in on_disk)
    stale = current is None or bool(added or changed or removed)
    return {
        "exists": current is not None,
        "path": f"data/{MANIFEST_NAME}",
        "sha256": hashlib.sha256(current[0]).hexdigest() if current is not None else None,
        "files": len(listed),
        "files_on_disk": len(walk.files),
        "bytes_on_disk": total,
        "stale": stale and (current is not None or bool(walk.files)),
        "added": _cap(added),
        "changed": _cap(changed),
        "removed": _cap(removed),
        "unchecked": _cap(unchecked),
        "counts": {
            "added": len(added),
            "changed": len(changed),
            "removed": len(removed),
            "unchecked": len(unchecked),
        },
        "links": _cap(walk.links),
        "unsafe_names": _cap(walk.unsafe),
        "written": written,
    }


def compare_recorded(paths: WorkspacePaths, recorded: str | None) -> dict[str, Any]:
    """A run's recorded ``data_manifest_sha256`` against the current manifest: ``status`` is ``match``,
    ``differs``, ``not_recorded`` (the run has none) or ``no_manifest`` (the workspace has none)."""
    current = manifest_sha256(paths)
    if not recorded:
        status = "not_recorded"
    elif current is None:
        status = "no_manifest"
    else:
        status = "match" if recorded.lower() == current else "differs"
    return {"recorded": recorded, "current": current, "status": status}
