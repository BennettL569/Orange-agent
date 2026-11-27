"""File helpers shared by the knowledge base and the skills loader: content hashing, safe tree walks
and atomic directory installs. Pure standard library; no I/O outside the paths given."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

__all__ = [
    "IGNORED_NAMES",
    "atomic_write_text",
    "install_tree",
    "is_ignored",
    "iter_tree",
    "sha256_bytes",
    "sha256_file",
    "tree_hash",
]

#: Never copied, hashed or indexed.
IGNORED_NAMES = frozenset(
    {"__pycache__", ".git", ".hg", ".svn", ".DS_Store", "Thumbs.db", ".ipynb_checkpoints"}
)

_CHUNK = 1 << 20


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file's bytes (streamed)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def is_ignored(name: str) -> bool:
    """Hidden entries (``.name``), VCS folders, caches and compiled Python files are ignored."""
    return name in IGNORED_NAMES or name.startswith(".") or name.endswith((".pyc", ".pyo"))


def iter_tree(
    root: Path, *, ignore: Callable[[str], bool] = is_ignored, follow_symlinks: bool = False
) -> Iterator[tuple[str, Path]]:
    """Yield ``(posix relpath, path)`` for every regular file below ``root``, deterministically (a
    directory's files sorted by name, then its subdirectories in name order).

    Ignored names are pruned (files and directories). Symbolic links are skipped unless
    ``follow_symlinks`` — a link could point anywhere on the machine.
    """
    if not root.is_dir():
        return
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name, reverse=True)
        except OSError:
            continue
        subdirs: list[tuple[Path, str]] = []
        files: list[tuple[str, Path]] = []
        for entry in entries:
            if ignore(entry.name):
                continue
            if entry.is_symlink() and not follow_symlinks:
                continue
            rel = f"{prefix}{entry.name}"
            if entry.is_dir(follow_symlinks=follow_symlinks):
                subdirs.append((Path(entry.path), rel + "/"))
            elif entry.is_file(follow_symlinks=follow_symlinks):
                files.append((rel, Path(entry.path)))
        yield from sorted(files)
        stack.extend(subdirs)  # reverse-sorted, so popped in sorted order


def tree_hash(
    root: Path,
    *,
    exclude: frozenset[str] = frozenset(),
    ignore: Callable[[str], bool] = is_ignored,
    file_hash: Callable[[Path], str] = sha256_file,
) -> str:
    """Deterministic hash of a directory: SHA-256 over ``relpath NUL sha256(file) LF`` lines (sorted).

    ``exclude`` lists relpaths (posix) left out, e.g. a sidecar file. File modes and timestamps do
    not matter; an empty directory hashes like an empty tree. ``file_hash`` may be a caching
    replacement for :func:`sha256_file`.
    """
    lines = []
    for rel, path in iter_tree(root, ignore=ignore):
        if rel in exclude:
            continue
        lines.append(f"{rel}\0{file_hash(path)}\n")
    return hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` (UTF-8) via a temporary file + ``os.replace`` so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def install_tree(
    files: list[tuple[str, Path]],
    dest: Path,
    *,
    replace: bool,
    extra: dict[str, str] | None = None,
    staging_parent: Path | None = None,
) -> None:
    """Copy ``files`` (``(relpath, source)``) into a fresh directory ``dest``.

    The tree is assembled in a temporary sibling directory and moved into place, so a failed copy
    never leaves a half-installed directory. With ``replace`` an existing ``dest`` is swapped out
    (and removed); otherwise the caller must have checked that ``dest`` does not exist. ``extra`` maps
    relpaths to text written into the new tree (e.g. a sidecar file). ``staging_parent`` (default
    ``dest.parent``; must be on the same filesystem) is where the temporary directory is created —
    skills stage outside their library so a half-copied skill is never discovered.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    parent = staging_parent or dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.install-", dir=parent))
    try:
        for rel, src in files:
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        for rel, text in (extra or {}).items():
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        old: Path | None = None
        if dest.exists():
            if not replace:
                raise FileExistsError(str(dest))
            old = parent / f".{dest.name}.old-{os.getpid()}"
            if old.exists():
                shutil.rmtree(old)
            os.replace(dest, old)
        try:
            os.replace(staging, dest)
        except BaseException:
            if old is not None:
                os.replace(old, dest)  # put the previous version back
            raise
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
