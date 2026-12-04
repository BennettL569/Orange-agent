"""Reading and writing the files of ``results/figures/`` and ``results/tables/`` without following links.

The folders are the workspace's (their real path must stay inside it). A file name is a single plain name
(``[A-Za-z0-9._-]``, not hidden). Reads open the last component with ``O_NOFOLLOW | O_NONBLOCK`` and accept
regular files only (bounded size); writes go through a temporary file created with ``O_EXCL`` in the
same folder and :func:`os.replace`, and a target that is a link is refused before anything is written.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.errors import PermissionDenied
from orange_core.results.errors import ResultsInvalid

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "FILE_NAME_RE",
    "check_name",
    "read_json",
    "read_regular",
    "results_folder",
    "sha256_bytes",
    "write_bytes",
]

FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
)
MAX_JSON_BYTES = 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_name(name: str, *, field: str = "name", extensions: tuple[str, ...] | None = None) -> str:
    """A single plain file name (no folder, not hidden, no ``..``); with ``extensions`` one of them."""
    if not isinstance(name, str) or not FILE_NAME_RE.match(name) or ".." in name:
        raise ResultsInvalid("not a plain file name", details={"field": field, "reason": "pattern"})
    if extensions is not None and not name.lower().endswith(extensions):
        raise ResultsInvalid(
            "unsupported file type",
            details={"field": field, "reason": "extension", "allowed": ", ".join(extensions)},
        )
    return name


def results_folder(ws: Workspace, rel: str, *, create: bool = False) -> Path:
    """``results/figures`` or ``results/tables`` (real path inside the workspace, else ``permission_denied``)."""
    folder = ws.paths.resolve_inside(rel)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
        folder = ws.paths.resolve_inside(rel)
    return folder


def read_regular(path: Path, *, max_bytes: int, field: str = "name") -> bytes:
    """The bytes of a regular file, never through a link (``ResultsInvalid`` ``link`` / ``not_a_file`` /
    ``too_large``; :class:`FileNotFoundError` when it does not exist)."""
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ResultsInvalid("the file is a link", details={"field": field, "reason": "link"}) from exc
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            raise FileNotFoundError(errno.ENOENT, "no such file", str(path)) from exc
        raise
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ResultsInvalid("not a regular file", details={"field": field, "reason": "not_a_file"})
        if st.st_size > max_bytes:
            raise ResultsInvalid("the file is too large", details={"field": field, "reason": "too_large"})
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ResultsInvalid("the file is too large", details={"field": field, "reason": "too_large"})
    return data


def read_json(path: Path) -> dict[str, Any] | None:
    """A JSON object file (``None`` when missing, a link, too large or not an object)."""
    try:
        data = json.loads(read_regular(path, max_bytes=MAX_JSON_BYTES).decode("utf-8"))
    except (OSError, ValueError, ResultsInvalid):
        return None
    return data if isinstance(data, dict) else None


def write_bytes(folder: Path, path: Path, data: bytes) -> None:
    """Write ``data`` atomically to ``path`` in ``folder`` (never through a link)."""
    if path.parent != folder:
        raise PermissionDenied("the file is not in its folder", details={"path": path.name})
    if path.is_symlink():
        raise ResultsInvalid("the file is a link", details={"field": "name", "reason": "link"})
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=folder)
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
