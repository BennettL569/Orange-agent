"""Which research points the web interface has shown together with Orange's score or conclusion.

The blind rating asks whether the user has already seen Orange's view of a research point; this record lets the web
page tick that in advance. A browser cannot keep it: what it stores belongs to one port, and the server takes a new
one at every start.

One file per project in the Orange home (``HomePaths.scores_seen``), not in the project: what was on somebody's screen
is neither part of its history nor of an export. ``since`` is when this computer first opened the project with a
version that keeps the record. About a research point from before then, nobody knows (an upgrade, an imported project),
and :func:`score_seen` says so. The terminal and the chat do not write here.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from orange_core.clock import utcnow
from orange_core.explore.direction import atomic_write_text
from orange_core.paths import ensure_private_dir, home_paths
from orange_core.points.model import ResearchPoint

__all__ = ["ScoreSeen", "mark_scores_seen", "score_seen", "start_record"]

log = logging.getLogger(__name__)

_lock = threading.Lock()
"""Only the server writes, and one server runs per Orange home."""

ScoreSeen = Literal["yes", "no", "unknown"]


class _Record(BaseModel):
    since: datetime
    seen: dict[str, datetime] = Field(default_factory=dict)


def _file(workspace_id: str) -> Path:
    return home_paths().scores_seen / f"{workspace_id}.json"


def _read(workspace_id: str) -> _Record | None:
    try:
        return _Record.model_validate_json(_file(workspace_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        log.warning("the record of shown scores of %s cannot be read: %s", workspace_id, exc)
        return None


def _write(workspace_id: str, record: _Record) -> None:
    """Never raises: without the record the user is asked."""
    path = _file(workspace_id)
    try:
        ensure_private_dir(path.parent)
        atomic_write_text(path, record.model_dump_json(indent=2) + "\n")
    except OSError as exc:
        log.warning("the record of shown scores of %s cannot be written: %s", workspace_id, exc)


def start_record(workspace_id: str) -> None:
    """The project is open: from now on it is known what is shown. An existing record stays as it is."""
    with _lock:
        if _read(workspace_id) is None:
            _write(workspace_id, _Record(since=utcnow()))


def mark_scores_seen(workspace_id: str, pids: Iterable[str]) -> None:
    """These research points are on the screen with Orange's view; the first time counts."""
    with _lock:
        now = utcnow()
        record = _read(workspace_id) or _Record(since=now)
        new = [pid for pid in pids if pid not in record.seen]
        if new:
            record.seen.update(dict.fromkeys(new, now))
            _write(workspace_id, record)


def score_seen(workspace_id: str, point: ResearchPoint) -> tuple[ScoreSeen, datetime | None]:
    """Whether the web interface has shown ``point`` with Orange's view, and when first."""
    record = _read(workspace_id)
    if record is not None and point.id in record.seen:
        return "yes", record.seen[point.id]
    if record is None or point.created_at is None or point.created_at < record.since:
        return "unknown", None
    return "no", None
