"""Files of a paper folder, read and written without following links (``docs/dev/WRITING.md`` part 1 §2).

A paper folder can come from someone else — a cloned or shared repository (git keeps symbolic links), a
co-author's commit — so a file in it may be a link: ``outline.md`` → ``~/.ssh/id_ed25519``,
``sections/introduction.tex`` → ``~/.orange/server.json``. Read through, such a link would hand any file
the user can read to a model (the outliner, the section writer, the reviser, the compile fixer) or to a
client; written through, it would overwrite a file outside the workspace. So every read of a paper file
whose text goes to a model or a client, and every write Orange makes in a paper folder, goes through
this module:

* :func:`read_bytes` / :func:`read_text` refuse a file that is a link — even one to another file of the
  paper — or whose real path lies outside the paper folder (a linked parent folder):
  :class:`~orange_core.papers.errors.PaperFileLink` (``papers.file_link``, ``details.reason = link``).
  The last path component is opened with ``O_NOFOLLOW`` (a link planted between the check and the open
  is refused too) and ``O_NONBLOCK`` (a FIFO never blocks the read), and only a regular file is read.
  A missing file raises :class:`FileNotFoundError`, an undecodable one :class:`UnicodeDecodeError`, as
  :meth:`pathlib.Path.read_text` does; :func:`read_text` reads with universal newlines like it, so a
  SHA-256 of its text is the one the callers always computed.
* :func:`write_text` writes only when the content changes, through a temporary file created with
  ``O_CREAT | O_EXCL`` under a random name in the target folder (:func:`tempfile.mkstemp`: a planted
  ``.<name>.tmp`` link is never followed) that is moved into place with :func:`os.replace`. A target
  that is a link, or a target folder whose real path lies outside the paper folder, is refused before
  anything is written or any folder created.
* :func:`check_file` is the check alone (for a refusal before a job exists, or before a file is used).
"""

from __future__ import annotations

import errno
import io
import os
import stat
import tempfile
from pathlib import Path

from orange_core.papers.errors import PaperFileLink

__all__ = ["check_file", "read_bytes", "read_text", "remove_file", "write_text"]

_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
)


def _inside(path: Path, folder: Path) -> bool:
    """Real-path containment (links and ``..`` resolved; a missing tail is resolved as far as it exists)."""
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except (OSError, RuntimeError):  # a link loop
        return False


def _rel(folder: Path, path: Path) -> str:
    try:
        return path.relative_to(folder).as_posix()
    except ValueError:
        return path.name


def _refuse(folder: Path, path: Path, paper: str | None) -> PaperFileLink:
    rel = _rel(folder, path)
    details: dict[str, str] = {"file": rel, "reason": "link"}
    if paper:
        details["paper"] = paper
    return PaperFileLink(
        f"{rel} is a link or lies outside the paper folder; Orange does not follow links in a paper folder",
        details=details,
    )


def check_file(folder: Path, path: Path, *, paper: str | None = None) -> None:
    """Raise :class:`~orange_core.papers.errors.PaperFileLink` when ``path`` is a link, or when its real
    path (or, for a missing file, its folder's) lies outside ``folder``. A missing file is no refusal."""
    if path.is_symlink() or not _inside(path.parent, folder) or (path.exists() and not _inside(path, folder)):
        raise _refuse(folder, path, paper)


def _read_nofollow(path: Path) -> bytes:
    """The bytes of the regular file ``path``; its last component is never followed (``ELOOP``)."""
    fd = os.open(path, _READ_FLAGS)
    with os.fdopen(fd, "rb") as fh:
        mode = os.fstat(fh.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise IsADirectoryError(errno.EISDIR, "not a regular file", str(path))
        return fh.read()


def read_bytes(folder: Path, path: Path, *, paper: str | None = None) -> bytes:
    """The bytes of the paper file ``path`` (see the module docstring)."""
    check_file(folder, path, paper=paper)
    try:
        return _read_nofollow(path)
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # a link planted after the check
            raise _refuse(folder, path, paper) from exc
        raise


def read_text(folder: Path, path: Path, *, paper: str | None = None) -> str:
    """The UTF-8 text of the paper file ``path``, universal newlines (as :meth:`Path.read_text`)."""
    data = read_bytes(folder, path, paper=paper)
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()


def write_text(folder: Path, path: Path, text: str, *, paper: str | None = None) -> bool:
    """Write ``text`` (UTF-8) to the paper file ``path`` when it changes; returns whether it was written
    (see the module docstring)."""
    data = text.encode("utf-8")
    check_file(folder, path, paper=paper)
    try:
        if _read_nofollow(path) == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    check_file(folder, path, paper=paper)  # the folders just created are the paper's
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)  # a link at ``path`` (planted meanwhile) is replaced, never followed
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def remove_file(folder: Path, path: Path) -> bool:
    """Remove the paper file ``path`` when it is a regular file inside ``folder`` (a link is removed
    itself, never what it points to; nothing is removed in a folder outside ``folder``)."""
    if not _inside(path.parent, folder):
        return False
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
        return True
    return False
