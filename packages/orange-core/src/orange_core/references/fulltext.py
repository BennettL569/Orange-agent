"""Where fetched full texts live and how they are written (``docs/dev/REFERENCES.md`` §4.5).

* ``references/pdf/<stem>.pdf`` — the open-access PDF as downloaded;
* ``references/parsed/<stem>.md`` — the text agents read (YAML front matter, then Markdown): converted
  from the arXiv LaTeX source or the PDF's visible text; indexed by the knowledge base's ``references``
  layer;
* ``references/parsed/<stem>.source/`` — the TeX files of an arXiv e-print (nothing else is kept).

Both folders are git-ignored and never exported or packed: the texts are third-party works kept on this
computer only. ``<stem>`` is the citekey made safe for file names (:func:`file_stem`). Files are written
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
    "atomic_write_bytes",
    "atomic_write_text",
    "file_stem",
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


def file_stem(citekey: str) -> str:
    """``citekey`` as a file name stem: ``[A-Za-z0-9_.-]`` only, no leading dot; a short hash of the
    citekey is appended when anything had to change (two citekeys never share a stem)."""
    safe = _UNSAFE.sub("_", citekey).lstrip(".") or "ref"
    if safe != citekey:
        safe = f"{safe}-{hashlib.sha1(citekey.encode('utf-8')).hexdigest()[:6]}"
    return safe[:120]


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
