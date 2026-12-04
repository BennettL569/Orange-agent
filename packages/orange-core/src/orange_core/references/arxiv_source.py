"""Safe unpacking of an arXiv e-print (the LaTeX source of a paper; plan D8: "arXiv 论文优先直接拿 LaTeX
源码"; ``docs/dev/REFERENCES.md`` §4.3).

``https://arxiv.org/e-print/<id>`` answers with a gzipped tar of the source, a gzipped single ``.tex``
file, or — for PDF-only submissions — a PDF. The archive comes from a third party, so it is unpacked as
untrusted data:

* decompression goes through a counting reader with a hard cap (:data:`MAX_UNPACKED_BYTES`: archive
  bombs stop there);
* the tar is read as a stream (never ``extractall``/``extract``) with at most :data:`MAX_MEMBERS`
  members; only regular files are kept — no links, devices or directories from the archive;
* member names must be relative, without ``..``, backslashes or NUL; at most :data:`MAX_MEMBER_BYTES`
  each; only TeX sources are kept (:data:`SOURCE_SUFFIXES`: no images, no PDFs, no scripts);
* files are written by Orange itself into a fresh folder, never over an existing file.
"""

from __future__ import annotations

import gzip
import io
import os
import tarfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from orange_core.references.errors import FulltextTooLarge, FulltextUnreadable

__all__ = [
    "MAX_MEMBERS",
    "MAX_MEMBER_BYTES",
    "MAX_UNPACKED_BYTES",
    "SOURCE_SUFFIXES",
    "Eprint",
    "safe_member_name",
    "unpack_eprint",
]

MAX_MEMBERS = 2000
MAX_MEMBER_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
SOURCE_SUFFIXES = frozenset({".tex", ".ltx", ".bbl", ".bib", ".sty", ".cls", ".bst"})
_CHUNK = 64 * 1024


@dataclass
class Eprint:
    """What an e-print turned out to be: ``tar`` / ``tex`` (sources written to the folder), ``pdf`` (the
    e-print is a PDF, possibly gzipped: :attr:`pdf`) or ``unknown``."""

    kind: str
    files: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    pdf: Path | None = None
    """``kind == "pdf"``: the PDF file (the archive itself, or its decompressed copy in ``dest``)."""


class _Capped(io.RawIOBase):
    """Read-through wrapper that fails once more than ``limit`` bytes were read."""

    def __init__(self, inner: BinaryIO, limit: int, *, owned: tuple[BinaryIO, ...] = ()) -> None:
        self._inner = inner
        self._limit = limit
        self._owned = owned
        self.count = 0

    def readable(self) -> bool:
        return True

    def close(self) -> None:
        if not self.closed:
            for stream in (self._inner, *self._owned):
                stream.close()
        super().close()

    def readinto(self, buffer: bytearray | memoryview) -> int:  # type: ignore[override]
        data = self._inner.read(len(buffer))
        n = len(data)
        self.count += n
        if self.count > self._limit:
            raise FulltextTooLarge(
                f"the e-print unpacks to more than {self._limit} bytes",
                details={"limit": self._limit, "reason": "unpacked"},
            )
        buffer[:n] = data
        return n


def _is_tar(head: bytes) -> bool:
    return len(head) >= 262 and head[257:262] == b"ustar"


def _is_pdf(head: bytes) -> bool:
    return head.lstrip()[:5] == b"%PDF-"


def safe_member_name(name: str) -> str | None:
    """The normalized relative POSIX path of an archive member, ``None`` if it must not be written."""
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return None
    parts = [p for p in PurePosixPath(name).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or parts[0].endswith(":"):
        return None
    return "/".join(parts)


def _skip(result: Eprint, reason: str) -> None:
    result.skipped[reason] = result.skipped.get(reason, 0) + 1


def _write_new(dest: Path, rel: str, source: BinaryIO, size_limit: int) -> bool:
    """Write ``rel`` below ``dest`` from ``source``; ``False`` (nothing written) when the name is taken or
    a parent is not a folder Orange created."""
    target = dest.joinpath(*rel.split("/"))
    parent = target.parent
    cur = dest
    for part in parent.relative_to(dest).parts:
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            return False
        cur.mkdir(exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o644)
    except FileExistsError:
        return False
    written = 0
    with os.fdopen(fd, "wb") as fh:
        while True:
            chunk = source.read(_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > size_limit:  # the header lied about the size
                fh.close()
                target.unlink(missing_ok=True)
                return False
            fh.write(chunk)
    return True


def unpack_eprint(archive: Path, dest: Path) -> Eprint:
    """Unpack the e-print ``archive`` into the (new, empty) folder ``dest``. Raises
    :class:`FulltextTooLarge` (archive bomb) or :class:`FulltextUnreadable` (corrupt archive)."""
    dest.mkdir(parents=True, exist_ok=True)
    with open(archive, "rb") as fh:
        magic = fh.read(2)
    compressed = magic == b"\x1f\x8b"
    try:
        with _open(archive, compressed) as stream:
            head = stream.read(512)
        if _is_pdf(head):
            if not compressed:
                return Eprint(kind="pdf", pdf=archive)
            with _open(archive, compressed) as stream:  # capped like any other content
                target = dest / "eprint.pdf"
                with open(target, "wb") as out:
                    while chunk := stream.read(_CHUNK):
                        out.write(chunk)
            return Eprint(kind="pdf", pdf=target)
        if _is_tar(head):
            return _unpack_tar(archive, compressed, dest)
        return _unpack_single(archive, compressed, dest, head)
    except (OSError, EOFError, tarfile.TarError, zlib.error) as exc:
        raise FulltextUnreadable(
            f"the e-print could not be unpacked: {type(exc).__name__}",
            details={"reason": "archive", "error": type(exc).__name__},
        ) from exc


def _open(archive: Path, compressed: bool) -> io.BufferedReader:
    """The (decompressed) content of ``archive``, capped at :data:`MAX_UNPACKED_BYTES`; closing it closes
    the file."""
    raw: BinaryIO = open(archive, "rb")  # closed by the returned reader
    if not compressed:
        return io.BufferedReader(_Capped(raw, MAX_UNPACKED_BYTES), buffer_size=_CHUNK)
    inner: BinaryIO = gzip.GzipFile(fileobj=raw, mode="rb")  # type: ignore[assignment]
    return io.BufferedReader(_Capped(inner, MAX_UNPACKED_BYTES, owned=(raw,)), buffer_size=_CHUNK)


def _unpack_single(archive: Path, compressed: bool, dest: Path, head: bytes) -> Eprint:
    """A gzipped (or plain) single file: the main ``.tex`` if it looks like TeX."""
    if b"\\" not in head:
        return Eprint(kind="unknown")
    result = Eprint(kind="tex")
    stream = _open(archive, compressed)
    try:
        if _write_new(dest, "main.tex", stream, MAX_MEMBER_BYTES):
            result.files.append("main.tex")
        else:
            _skip(result, "too_large")
    finally:
        stream.close()
    if not result.files:
        return Eprint(kind="unknown", skipped=result.skipped)
    return result


def _unpack_tar(archive: Path, compressed: bool, dest: Path) -> Eprint:
    result = Eprint(kind="tar")
    stream = _open(archive, compressed)
    try:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for count, member in enumerate(tar, start=1):
                if count > MAX_MEMBERS:
                    _skip(result, "too_many")
                    break
                if not member.isreg():
                    _skip(result, "not_regular")
                    continue
                rel = safe_member_name(member.name)
                if rel is None:
                    _skip(result, "unsafe_name")
                    continue
                if PurePosixPath(rel).suffix.lower() not in SOURCE_SUFFIXES:
                    _skip(result, "not_source")
                    continue
                if member.size > MAX_MEMBER_BYTES:
                    _skip(result, "too_large")
                    continue
                data = tar.extractfile(member)
                if data is None:
                    _skip(result, "not_regular")
                    continue
                if _write_new(dest, rel, data, MAX_MEMBER_BYTES):
                    result.files.append(rel)
                else:
                    _skip(result, "duplicate")
    finally:
        stream.close()
    return result
