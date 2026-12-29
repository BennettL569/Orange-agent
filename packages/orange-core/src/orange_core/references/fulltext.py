"""Where fetched full texts live and how they are written (``docs/dev/REFERENCES.md`` §4.5).

* ``references/pdf/<stem>.pdf`` — the open-access PDF as downloaded;
* ``references/parsed/<stem>.md`` — the text agents read (YAML front matter, then Markdown): converted
  from the arXiv LaTeX source or the PDF's visible text; indexed by the knowledge base's ``references``
  layer;
* ``references/parsed/<stem>.source/`` — the TeX files of an arXiv e-print (nothing else is kept).

Both folders are git-ignored and never exported or packed: the texts are third-party works kept on this
computer only. The parsed text of a work found retracted later is marked (:func:`mark_retracted`), so
every passage the knowledge base gives from it says so. ``<stem>`` is the citekey made safe for file names (:func:`file_stem`). Files are written
atomically and never through a symbolic link (:class:`~orange_core.references.errors.FulltextFileLink`);
the folders themselves may be links (a user may keep ``references/pdf`` on another disk).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

from orange_core.references.errors import FulltextFileLink

__all__ = [
    "ORIGINS",
    "ORIGIN_ARXIV_PDF",
    "ORIGIN_ARXIV_SOURCE",
    "ORIGIN_OA_PDF",
    "PARSED_NOTE",
    "RETRACTED_PREFIX",
    "atomic_write_bytes",
    "atomic_write_text",
    "file_stem",
    "mark_retracted",
    "parsed_body",
    "parsed_document",
    "remove_path",
]

ORIGIN_ARXIV_SOURCE = "arxiv_source"
ORIGIN_ARXIV_PDF = "arxiv_pdf"
ORIGIN_OA_PDF = "oa_pdf"
ORIGINS = (ORIGIN_ARXIV_SOURCE, ORIGIN_ARXIV_PDF, ORIGIN_OA_PDF)

PARSED_NOTE = (
    "Third-party text fetched by Orange for reading on this computer only; "
    "never committed to git, exported or packed."
)
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_HASH_TAIL = re.compile(r"-[0-9a-f]{6}(?:[0-9a-f]{6})?$")
MAX_STEM = 120


def file_stem(citekey: str) -> str:
    """``citekey`` as a file name stem of at most :data:`MAX_STEM` characters: ``[A-Za-z0-9_.-]`` only,
    no leading dot. A citekey that is such a name already is its own stem. Otherwise a hash of the whole
    citekey ends the stem: ``-`` and 6 hex digits after the cleaned name, or 12 after its first 107
    characters when it is too long. A citekey that itself ends like such a hash gets one too, so two
    citekeys never share a stem."""
    safe = _UNSAFE.sub("_", citekey).lstrip(".") or "ref"
    if safe == citekey and len(safe) <= MAX_STEM and not _HASH_TAIL.search(safe):
        return safe
    digest = hashlib.sha1(citekey.encode("utf-8")).hexdigest()
    if len(safe) <= MAX_STEM - 7:
        return f"{safe}-{digest[:6]}"
    return f"{safe[: MAX_STEM - 13]}-{digest[:12]}"


def _refuse_link(path: Path) -> None:
    if path.is_symlink():
        raise FulltextFileLink(
            f"{path.name} is a symbolic link; Orange does not write through links",
            details={"file": path.name},
        )


def atomic_write_bytes(path: Path, data: bytes) -> None:
    _refuse_link(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def move_into_place(source: Path, target: Path) -> None:
    """Move the file ``source`` (Orange's own temporary file) to ``target`` (replaced, never through a
    link)."""
    _refuse_link(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)
    except OSError:  # another file system (the cache may live elsewhere)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        shutil.copyfile(source, tmp)
        os.replace(tmp, target)
        source.unlink(missing_ok=True)


def remove_path(path: Path) -> None:
    """Delete a file, a link (not its target) or a folder Orange wrote (links inside are unlinked, never
    followed)."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def parsed_document(meta: dict[str, Any], markdown: str) -> str:
    """The ``.md`` file: YAML front matter (``meta`` plus :data:`PARSED_NOTE`), then ``markdown``."""
    header = {k: v for k, v in {**meta, "note": PARSED_NOTE}.items() if v is not None}
    front = yaml.safe_dump(header, allow_unicode=True, sort_keys=False, width=1000).strip()
    return f"---\n{front}\n---\n\n{markdown.strip()}\n"


RETRACTED_PREFIX = "RETRACTED: "
"""Put before the title and the first heading of a retracted work's parsed text (a fixed English data
marker of the file, like :data:`PARSED_NOTE`; not a UI string)."""
_FRONT_RE = re.compile(r"\A---\n(?P<meta>.*?)\n---\n", re.DOTALL)
_NOTICE_START = "> RETRACTED: this work has been retracted"
_RETRACTION_KEYS = ("retracted", "retraction_notice", "retraction_checked_at")


def parsed_body(text: str) -> str:
    """``text`` of a parsed reference file without its leading YAML front matter."""
    normalized = text.replace("\r\n", "\n")
    m = _FRONT_RE.match(normalized)
    if m is None:
        return normalized
    try:
        loaded = yaml.safe_load(m.group("meta"))
    except yaml.YAMLError:
        return normalized
    if not isinstance(loaded, dict):
        return normalized
    return normalized[m.end() :].lstrip("\n")


def _notice_line(checked_at: str, notice: str | None) -> str:
    where = f"Orange retraction check of {checked_at[:10]}" + (f"; notice {notice}" if notice else "")
    return f"{_NOTICE_START} ({where}). Do not rely on its claims or cite it."


def mark_retracted(path: Path, retracted: bool, *, notice: str | None = None, checked_at: str = "") -> bool:
    """Mark Orange's parsed text of a work as retracted (``retracted=True``) or remove exactly these
    marks again (``False``). Marked: the front matter has ``retracted: true`` (with
    ``retraction_notice`` when the notice's DOI is known, and ``retraction_checked_at``), its ``title``
    and the first ``#`` heading of the text start with :data:`RETRACTED_PREFIX`, and a ``> RETRACTED: …``
    line follows that heading. Idempotent; the file is rewritten atomically, never through a link
    (:class:`~orange_core.references.errors.FulltextFileLink`). Returns whether the file changed;
    ``FileNotFoundError`` when there is none."""
    _refuse_link(path)
    text = path.read_text(encoding="utf-8")
    m = _FRONT_RE.match(text)
    loaded = yaml.safe_load(m.group("meta")) if m is not None else None
    meta: dict[str, Any] = dict(loaded) if isinstance(loaded, dict) else {}
    body = text[m.end() :] if m is not None and meta else text
    marked = meta.get("retracted") is True
    lines = body.split("\n")
    heading = next((i for i, ln in enumerate(lines) if ln.startswith("# ")), None)
    # the notice line Orange wrote after the heading (at the top without one; blank lines between)
    notice_at: int | None = None
    k = heading + 1 if heading is not None else 0
    while k < len(lines) and not lines[k].strip():
        k += 1
    if k < len(lines) and lines[k].startswith(_NOTICE_START):
        notice_at = k
    if retracted:
        if not marked:
            title = meta.get("title")
            if isinstance(title, str):
                meta["title"] = RETRACTED_PREFIX + title
            if heading is not None:
                lines[heading] = "# " + RETRACTED_PREFIX + lines[heading][2:]
        for key in _RETRACTION_KEYS:
            meta.pop(key, None)
        meta.update(
            retracted=True, retraction_notice=notice or None, retraction_checked_at=checked_at or None
        )
        line = _notice_line(checked_at, notice)
        if notice_at is not None:
            lines[notice_at] = line
        elif heading is not None:
            lines[heading + 1 : heading + 1] = ["", line]
        else:
            lines[k:k] = [line, ""]
    else:
        if not marked:
            return False
        for key in _RETRACTION_KEYS:
            meta.pop(key, None)
        title = meta.get("title")
        if isinstance(title, str) and title.startswith(RETRACTED_PREFIX):
            meta["title"] = title[len(RETRACTED_PREFIX) :]
        if notice_at is not None:  # with the blank line Orange put before it (after it at the top)
            start, stop = notice_at, notice_at + 1
            if heading is not None and start - 1 > heading and not lines[start - 1].strip():
                start -= 1
            elif heading is None and stop < len(lines) and not lines[stop].strip():
                stop += 1
            del lines[start:stop]
        if heading is not None and lines[heading].startswith("# " + RETRACTED_PREFIX):
            lines[heading] = "# " + lines[heading][2 + len(RETRACTED_PREFIX) :]
    header = {k: v for k, v in meta.items() if v is not None}
    front = yaml.safe_dump(header, allow_unicode=True, sort_keys=False, width=1000).strip()
    new = (f"---\n{front}\n---\n" if header else "") + "\n".join(lines)
    if new == text:
        return False
    atomic_write_text(path, new)
    return True
