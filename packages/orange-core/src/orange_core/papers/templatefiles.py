"""The files of an official template as its publisher offers it: a zip, a folder, or what a browser sent
(``docs/dev/WRITING.md`` §5a). Untrusted data: nothing is unpacked here, no link is followed, and a name is only ever
used to find a file again.

A zip with a member that could land outside its folder (``..``, an absolute name, a drive, a backslash), that is
there twice or encrypted is refused as a whole, and so is one with too many or too large members. Hidden files and
those of the Mac's archiver are passed over. What no LaTeX build of Orange can use (fonts, ``.eps``, ``.dtx``,
scripts, documents, links) is never read: :attr:`Source.unused` names it.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath

from orange_core.archive import MAX_COMPRESSION_RATIO, name_fault
from orange_core.papers.errors import TemplateFileType, TemplateTooLarge, TemplateUnsafe
from orange_core.papers.files import read_bytes
from orange_core.papers.sanitize import MAX_SOURCE_BYTES

__all__ = [
    "MAX_MEMBERS",
    "MAX_UPLOAD_BYTES",
    "MAX_ZIP_BYTES",
    "PICTURES",
    "STYLES",
    "Source",
    "file_kind",
    "for_upload",
    "mentioned",
    "read_files",
    "read_path",
    "read_zip",
    "too_big",
]

#: Files of a class, a package or a reference style.
STYLES = (".cls", ".sty", ".bst", ".clo", ".cfg", ".def", ".fd", ".ldf", ".bbx", ".cbx", ".lbx")
PICTURES = (".pdf", ".png", ".jpg", ".jpeg")
MAX_MEMBERS = 2000
MAX_TOTAL_BYTES = 200 * 1024**2
MAX_ZIP_BYTES = 50 * 1024**2
#: Over HTTP (a request holds 16 MiB, and base64 adds a third).
MAX_UPLOAD_BYTES = 10 * 1024**2
MAX_PICTURE_BYTES = 10 * 1024**2
#: All TeX and style files together: Orange reads each of them, a few seconds for a MB of the worst kind.
MAX_TEXT_BYTES = 20 * 1024**2
_RATIO_MIN_BYTES = 1024**2

_UNUSED = {
    ".eps": "eps", ".ps": "eps", ".dtx": "installer", ".ins": "installer", ".ttf": "font", ".otf": "font", ".ttc": "font",
    ".pfb": "font", ".pfm": "font", ".afm": "font", ".tfm": "font", ".vf": "font", ".map": "font", ".enc": "font",
}  # fmt: skip
_KINDS = {
    ".docx": "word", ".dotx": "word", ".doc": "word_old", ".dot": "word_old", ".caj": "caj", ".rar": "archive", ".7z": "archive",
    ".tar": "archive", ".gz": "archive", ".tgz": "archive", ".bz2": "archive", ".xz": "archive",
}  # fmt: skip
_PASSED_OVER = frozenset({"__MACOSX", "Thumbs.db", "desktop.ini"})


@dataclass
class Source:
    """``files``: those a template may need, by path, each read when it is asked for; ``unused``: the others, and
    why (``link``, ``eps``, ``font``, ``installer``, ``too_large``, ``other``)."""

    name: str
    sha256: str | None = None
    """Of the zip."""
    files: dict[str, Callable[[], bytes]] = field(default_factory=dict)
    unused: dict[str, str] = field(default_factory=dict)
    text_bytes: int = 0

    def read(self, path: str) -> bytes:
        data = self.files[path]()
        self.files[path] = lambda: data
        return data

    def add(self, path: str, size: int, read: Callable[[], bytes] | None) -> None:
        """``read`` ``None``: the client named the file and did not send it (too large, or of no use)."""
        suffix = PurePosixPath(path).suffix.lower()
        text = suffix == ".tex" or suffix in STYLES
        if not text and suffix not in PICTURES:
            self.unused[path] = _UNUSED.get(suffix, "other")
        elif text and size > MAX_SOURCE_BYTES:
            raise TemplateTooLarge(
                f"{path} is larger than 2 MiB", details={"kind": "file", "file": path, "limit": MAX_SOURCE_BYTES // 1024**2}
            )
        elif read is None or size > MAX_PICTURE_BYTES:
            self.unused[path] = "too_large"
        else:
            self.files[path] = read
            self.text_bytes += size if text else 0
            if self.text_bytes > MAX_TEXT_BYTES:
                raise too_big(MAX_TEXT_BYTES, "text")


def file_kind(name: str) -> str:
    """What a file is that is not a template (``details.kind`` of :class:`TemplateFileType`)."""
    return _KINDS.get(Path(name).suffix.lower(), "other")


def _no_template(name: str, kind: str) -> TemplateFileType:
    return TemplateFileType(f"{name}: not a zip or folder with a LaTeX template ({kind})", details={"file": name, "kind": kind})


def _unsafe(member: str, reason: str) -> TemplateUnsafe:
    return TemplateUnsafe(f"the archive member {member!r} is not allowed ({reason})", details={"member": member, "reason": reason})


def _too_many() -> TemplateTooLarge:
    return TemplateTooLarge(f"more than {MAX_MEMBERS} files", details={"kind": "members", "limit": MAX_MEMBERS, "file": ""})


def too_big(limit: int, kind: str = "size") -> TemplateTooLarge:
    return TemplateTooLarge(
        f"larger than {limit // 1024**2} MB", details={"kind": kind, "limit": limit // 1024**2, "file": ""}
    )


def _hidden(path: str) -> bool:
    return any(part.startswith(".") or part in _PASSED_OVER for part in path.split("/"))


class _Names:
    """Refuses a name that is not safe, or that is there already (two that differ only in case are one file on a Mac)."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}

    def check(self, name: str) -> str:
        if (fault := name_fault(name)) is not None:
            raise _unsafe(name, fault)
        path = name.rstrip("/")
        key = unicodedata.normalize("NFC", path).casefold()
        if key in self.seen:
            raise _unsafe(name, "duplicate" if self.seen[key] == path else "case_conflict")
        self.seen[key] = path
        return path


def _member_name(info: zipfile.ZipInfo) -> str:
    """The name as it was meant: older archivers write GB 18030 without saying so."""
    name = info.orig_filename
    if not info.flag_bits & 0x800:
        raw = name.encode("cp437", "replace")
        for encoding in ("utf-8", "gb18030"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
    return name


def read_zip(data: bytes | Path, name: str) -> Source:
    """The files of a zip (its bytes, or where it is)."""
    size = data.stat().st_size if isinstance(data, Path) else len(data)
    if size > MAX_ZIP_BYTES:
        raise too_big(MAX_ZIP_BYTES)
    data = data.read_bytes() if isinstance(data, Path) else data
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError) as exc:
        raise _no_template(name, "damaged" if file_kind(name) == "other" else file_kind(name)) from exc
    if len(infos) > MAX_MEMBERS:
        raise _too_many()
    source = Source(name=name, sha256=hashlib.sha256(data).hexdigest())
    names, total = _Names(), 0
    for info in infos:
        path = names.check(_member_name(info))
        if info.flag_bits & 0x1:
            raise _unsafe(path, "encrypted")
        kind = stat.S_IFMT((info.external_attr >> 16) & 0xFFFF)
        if _hidden(path) or info.is_dir():
            continue
        total += info.file_size
        if total > MAX_TOTAL_BYTES or info.file_size > max(_RATIO_MIN_BYTES, MAX_COMPRESSION_RATIO * info.compress_size):
            raise too_big(MAX_TOTAL_BYTES)
        if kind not in (0, stat.S_IFREG):
            source.unused[path] = "link"
        else:
            source.add(path, info.file_size, partial(_member, zf, info, path, name))
    return source


def _member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, path: str, archive: str) -> bytes:
    try:
        with zf.open(info) as file:
            data = file.read(info.file_size + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, ValueError, OSError) as exc:
        raise _no_template(archive, "damaged") from exc
    if len(data) != info.file_size:  # more than it declared
        raise _unsafe(path, "size")
    return data


def read_folder(folder: Path) -> Source:
    """The files of an unpacked template. A large folder given by mistake is refused by the number of its files,
    before any of them is opened."""
    source, count = Source(name=folder.name), 0
    for root, dirs, files in os.walk(folder):
        here = Path(root)
        links = [d for d in dirs if (here / d).is_symlink()]
        dirs[:] = sorted(d for d in dirs if not _hidden(d) and d not in links)
        for file in sorted([*files, *links]):
            path = (here / file).relative_to(folder).as_posix()
            if _hidden(file):
                continue
            count += 1
            if count > MAX_MEMBERS:
                raise _too_many()
            info = (here / file).lstat()
            if stat.S_ISREG(info.st_mode):
                source.add(path, info.st_size, partial(read_bytes, folder, here / file))
            else:
                source.unused[path] = "link"
    return source


def read_path(path: Path) -> Source:
    """A zip or a folder on this computer."""
    if path.is_dir():
        return read_folder(path)
    if not path.is_file():
        raise _no_template(path.name, "missing")
    return read_zip(path, path.name)


def read_files(files: Sequence[tuple[str, bytes | None]], name: str) -> Source:
    """What a browser read from a folder: path and content (``None``: a file that it only names)."""
    if len(files) > MAX_MEMBERS:
        raise _too_many()
    source, names = Source(name=name), _Names()
    for raw, data in files:
        path = names.check(raw)
        if not _hidden(path):
            source.add(path, len(data or b""), None if data is None else partial(bytes, data))
    return source


def mentioned(file: str, text: str) -> bool:
    """Whether a TeX file with this ``text`` names the file (``logo`` for ``img/logo.pdf``)."""
    stem = PurePosixPath(file).stem
    return stem in text and re.search(rf"(?<![\w-]){re.escape(stem)}(?![\w-])", text) is not None


def for_upload(source: Source) -> list[tuple[str, bytes | None]]:
    """What a client on this computer sends for a source that is too large to send whole: the TeX files, the pictures
    that one of them names, and the names of the files that no build can use."""
    texts = {path: source.read(path) for path in source.files if not path.lower().endswith(PICTURES)}
    text = "\n".join(data.decode("utf-8", "replace") for data in texts.values())
    out: list[tuple[str, bytes | None]] = [*texts.items()]
    out += [(path, source.read(path)) for path in source.files if path not in texts and mentioned(path, text)]
    if sum(len(data or b"") for _, data in out) > MAX_UPLOAD_BYTES:
        raise too_big(MAX_UPLOAD_BYTES)
    return out + [(path, None) for path in source.unused]
