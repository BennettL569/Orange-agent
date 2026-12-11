"""The session knowledge layer (L4, plan §5.8, D1′ "mount knowledge per session"): files attached to one
chat conversation, searchable by that conversation's agent only and dropped when the session ends.

Layout (workspace cache, never committed, never in ``kb.lock.json``, no ``kb.*`` events)::

    <workspace>/.orange-cache/sessions/kb/<session id>/
        files/      the attached files (Markdown, text, PDF)
        index/      their LanceDB index
        .last_used  touched on every use; :func:`sweep_sessions` drops idle sessions

A session's attachments are removed when the conversation is deleted (the client drops them) or after
:data:`SESSION_IDLE_SECONDS` without use. Starting a new conversation keeps them — the old conversation
can be reopened — except for a draft that never got a message, whose attachments the client drops.
Attached PDFs go through the same visible-text extraction as every other PDF
(:func:`orange_core.kb.ingest.read_pdf`).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from orange_core.errors import NotFoundError, ValidationFailed
from orange_core.kb.ingest import media_type_for
from orange_core.kb.model import MediaType

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_SESSION_BYTES",
    "MAX_SESSION_FILES",
    "MAX_SESSION_FILE_BYTES",
    "SESSION_IDLE_SECONDS",
    "SESSION_ID_PATTERN",
    "AttachmentInfo",
    "SessionAttachmentRejected",
    "add_attachment",
    "drop_session",
    "list_attachments",
    "remove_attachment",
    "session_files_dir",
    "session_index_dir",
    "session_root",
    "sweep_sessions",
    "touch_session",
    "validate_session_id",
]

log = logging.getLogger(__name__)

#: At most this many files per session.
MAX_SESSION_FILES = 20
#: Largest attachment.
MAX_SESSION_FILE_BYTES = 10 * 1024 * 1024
#: All attachments of one session together.
MAX_SESSION_BYTES = 50 * 1024 * 1024
#: A session unused for this long is dropped by :func:`sweep_sessions`.
SESSION_IDLE_SECONDS = 24 * 3600

#: A usable session id (the chat ``threadId``): a safe folder name.
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_SESSION_ID = SESSION_ID_PATTERN
_LAST_USED = ".last_used"


class SessionAttachmentRejected(ValidationFailed):
    """An attachment was refused (``details.reason``: ``unsupported``, ``too_large``, ``too_many``,
    ``session_full``, ``bad_name``, ``exists`` — another file of that name is attached)."""

    code = "kb.session_attachment_rejected"


class AttachmentInfo(BaseModel):
    """One file attached to a session."""

    name: str
    size: int
    media_type: MediaType


def validate_session_id(session_id: str) -> str:
    """``session_id`` if it is a safe folder name (letters, digits, ``-``, ``_``; ≤ 128), else
    :class:`~orange_core.errors.ValidationFailed`."""
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise ValidationFailed("invalid session id", details={"field": "session", "session": str(session_id)[:64]})
    return session_id


def session_root(workspace: Workspace, session_id: str) -> Path:
    return workspace.paths.sessions / "kb" / validate_session_id(session_id)


def session_files_dir(workspace: Workspace, session_id: str) -> Path:
    return session_root(workspace, session_id) / "files"


def session_index_dir(workspace: Workspace, session_id: str) -> Path:
    return session_root(workspace, session_id) / "index"


def touch_session(workspace: Workspace, session_id: str) -> None:
    """Mark the session as used now (best effort; only sessions with files are tracked)."""
    root = session_root(workspace, session_id)
    if not root.is_dir():
        return
    try:
        (root / _LAST_USED).touch()
    except OSError as exc:  # pragma: no cover - a read-only cache only loses the idle sweep
        log.debug("cannot touch %s: %s", root, exc)


def _clean_name(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(
        ch
        for ch in unicodedata.normalize("NFC", base)
        if unicodedata.category(ch)[0] not in ("C", "Z") or ch == " "
    ).strip()
    if not base or base.startswith(".") or base in (".", ".."):
        raise SessionAttachmentRejected("the file name is not usable", details={"reason": "bad_name"})
    if len(base) > 120:
        stem, dot, suffix = base.rpartition(".")
        base = (stem[: 120 - len(suffix) - 1] + dot + suffix) if dot else base[:120]
    return base


def list_attachments(workspace: Workspace, session_id: str) -> list[AttachmentInfo]:
    """The files attached to a session (by name)."""
    folder = session_files_dir(workspace, session_id)
    if not folder.is_dir():
        return []
    out: list[AttachmentInfo] = []
    for path in sorted(folder.iterdir()):
        media = media_type_for(path)
        if media is None or not path.is_file() or path.name.startswith("."):
            continue
        out.append(AttachmentInfo(name=path.name, size=path.stat().st_size, media_type=media))
    return out


def add_attachment(
    workspace: Workspace, session_id: str, name: str, data: bytes, *, overwrite: bool = False
) -> AttachmentInfo:
    """Attach ``data`` as ``name`` to the session. The same file again is a no-op; a different file of
    the same name replaces it only with ``overwrite``. Raises :class:`SessionAttachmentRejected` for
    unsupported types, name clashes and over the limits."""
    clean = _clean_name(name)
    media = media_type_for(Path(clean))
    if media is None:
        raise SessionAttachmentRejected(
            f"{clean}: only .md, .markdown, .txt and .pdf files can be attached",
            details={"reason": "unsupported", "name": clean},
        )
    if len(data) > MAX_SESSION_FILE_BYTES:
        raise SessionAttachmentRejected(
            f"{clean} is larger than {MAX_SESSION_FILE_BYTES} bytes",
            details={"reason": "too_large", "name": clean, "max": MAX_SESSION_FILE_BYTES},
        )
    existing = {a.name: a for a in list_attachments(workspace, session_id)}
    if clean in existing and not overwrite:
        current = session_files_dir(workspace, session_id) / clean
        try:
            same = current.read_bytes() == data
        except OSError:
            same = False
        if not same:
            raise SessionAttachmentRejected(
                f"another file named {clean} is already attached",
                details={"reason": "exists", "name": clean},
            )
    others = [a for n, a in existing.items() if n != clean]
    if len(others) >= MAX_SESSION_FILES:
        raise SessionAttachmentRejected(
            f"a conversation can have at most {MAX_SESSION_FILES} attached files",
            details={"reason": "too_many", "max": MAX_SESSION_FILES},
        )
    if sum(a.size for a in others) + len(data) > MAX_SESSION_BYTES:
        raise SessionAttachmentRejected(
            f"the attached files of a conversation may total at most {MAX_SESSION_BYTES} bytes",
            details={"reason": "session_full", "max": MAX_SESSION_BYTES},
        )
    folder = session_files_dir(workspace, session_id)
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".upload.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, folder / clean)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    touch_session(workspace, session_id)
    return AttachmentInfo(name=clean, size=len(data), media_type=media)


def remove_attachment(workspace: Workspace, session_id: str, name: str) -> None:
    """Detach one file (:class:`NotFoundError` if it is not attached)."""
    folder = session_files_dir(workspace, session_id)
    target = folder / _clean_name(name)
    if target.parent != folder or not target.is_file():
        raise NotFoundError("no such attachment", details={"name": name})
    target.unlink()
    touch_session(workspace, session_id)


def drop_session(workspace: Workspace, session_id: str) -> bool:
    """Delete a session's files and index; ``True`` if there was anything.

    Refuses (logs a warning, deletes nothing, returns ``False``) when the session root or its
    ``sessions/kb`` parent is a symbolic link, or the root resolves outside the workspace's sessions
    folder: a link planted in the cache must not make a delete escape the workspace.
    """
    root = session_root(workspace, session_id)
    if root.is_symlink() or root.parent.is_symlink():
        log.warning("refusing to drop session %s: a symbolic link is in its path", session_id)
        return False
    if not root.resolve().is_relative_to(workspace.paths.sessions.resolve()):
        log.warning("refusing to drop session %s: it resolves outside the sessions folder", session_id)
        return False
    if not root.exists():
        return False
    shutil.rmtree(root, ignore_errors=True)
    return True


def sweep_sessions(workspace: Workspace, *, max_idle_s: float = SESSION_IDLE_SECONDS) -> list[str]:
    """Drop every session unused for ``max_idle_s`` seconds; returns their ids."""
    base = workspace.paths.sessions / "kb"
    if not base.is_dir():
        return []
    now = time.time()
    dropped: list[str] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or not _SESSION_ID.fullmatch(child.name):
            continue
        marker = child / _LAST_USED
        try:
            last = marker.stat().st_mtime if marker.exists() else child.stat().st_mtime
        except OSError:
            continue
        if now - last > max_idle_s:
            shutil.rmtree(child, ignore_errors=True)
            dropped.append(child.name)
    return dropped
