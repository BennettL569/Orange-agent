"""Home-level registry of orphaned jobs: ``~/.orange/jobs_orphaned.json`` (plan D5 constraint 1).

A job is *orphaned* when its workflow is (re)executed - normally by DBOS recovery after a restart -
while its workspace folder is unreachable (external drive not mounted, network share gone). Its
state cannot be written into the workspace's event log then, so it is recorded here and the
workflow waits for the user's decision:

* ``resume`` - accepted only once the workspace is reachable again; the workflow continues where
  it stopped (the recorded steps replay, nothing runs twice);
* ``abandon`` - the workflow ends; the job is marked ``cancelled`` (reason
  ``jobs.orphan_abandoned``) in the workspace as soon as it is reachable again.

The normal job routes decide too, once the workspace is reachable (``resume`` / ``cancel``; see
:func:`orange_server.jobs.runner.control_job`). When the folder is back before a decision, the job
is shown as ``orphaned`` in the workspace; ``prior_state`` / ``prior_reason`` keep the state it
replaced so that a resume restores it (e.g. ``waiting_input``).

Only the server process writes this file (one server per Orange home), so a process-local lock and
an atomic replace are enough. Entries are keyed ``<workspace_id>:<job_id>``.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from orange_core.clock import format_ts, utcnow
from pydantic import BaseModel, Field

__all__ = [
    "ORPHANS_FILE",
    "OrphanEntry",
    "OrphanRegistry",
]

log = logging.getLogger(__name__)

ORPHANS_FILE = "jobs_orphaned.json"

Decision = Literal["resume", "abandon"]


class OrphanEntry(BaseModel):
    workspace_id: str
    job_id: str
    workspace_path: str
    workflow_id: str
    kind: str
    since: str = Field(default_factory=lambda: format_ts(utcnow()))
    decision: Decision | None = None
    decided_at: str | None = None
    episodes: int = 1
    prior_state: str | None = None
    prior_reason: str | None = None

    @property
    def key(self) -> str:
        return f"{self.workspace_id}:{self.job_id}"


class OrphanRegistry:
    """Read/modify ``jobs_orphaned.json`` under ``home``."""

    _lock = threading.RLock()

    def __init__(self, home: Path) -> None:
        self.path = Path(home) / ORPHANS_FILE

    # --- file I/O -------------------------------------------------------------------------------
    def _read(self) -> dict[str, OrphanEntry]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable %s: %s", self.path, exc)
            return {}
        out: dict[str, OrphanEntry] = {}
        for key, value in (raw.get("jobs") or {}).items():
            try:
                out[key] = OrphanEntry.model_validate(value)
            except ValueError:
                log.warning("ignoring malformed orphan entry %s", key)
        return out

    def _write(self, entries: dict[str, OrphanEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not entries:
            self.path.unlink(missing_ok=True)
            return
        data: dict[str, Any] = {
            "version": 1,
            "jobs": {k: e.model_dump(mode="json") for k, e in entries.items()},
        }
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # --- API -------------------------------------------------------------------------------------
    def list(self) -> list[OrphanEntry]:
        with self._lock:
            return sorted(self._read().values(), key=lambda e: (e.since, e.key))

    def get(self, workspace_id: str, job_id: str) -> OrphanEntry | None:
        with self._lock:
            return self._read().get(f"{workspace_id}:{job_id}")

    def mark(
        self, *, workspace_id: str, job_id: str, workspace_path: str, workflow_id: str, kind: str
    ) -> OrphanEntry:
        """Record (or refresh) an orphaned job; an existing decision is kept."""
        with self._lock:
            entries = self._read()
            key = f"{workspace_id}:{job_id}"
            entry = entries.get(key)
            if entry is None:
                entry = OrphanEntry(
                    workspace_id=workspace_id,
                    job_id=job_id,
                    workspace_path=workspace_path,
                    workflow_id=workflow_id,
                    kind=kind,
                )
            elif entry.workflow_id != workflow_id:
                entry = entry.model_copy(update={"workflow_id": workflow_id, "episodes": entry.episodes + 1})
            else:
                return entry
            entries[key] = entry
            self._write(entries)
            return entry

    def decide(self, workspace_id: str, job_id: str, decision: Decision | None) -> OrphanEntry | None:
        with self._lock:
            entries = self._read()
            entry = entries.get(f"{workspace_id}:{job_id}")
            if entry is None:
                return None
            entry = entry.model_copy(
                update={"decision": decision, "decided_at": format_ts(utcnow()) if decision else None}
            )
            entries[entry.key] = entry
            self._write(entries)
            return entry

    def remember_prior(
        self, workspace_id: str, job_id: str, state: str, reason: str | None
    ) -> OrphanEntry | None:
        """Record the job state that ``orphaned`` replaced in the workspace."""
        with self._lock:
            entries = self._read()
            entry = entries.get(f"{workspace_id}:{job_id}")
            if entry is None:
                return None
            entry = entry.model_copy(update={"prior_state": state, "prior_reason": reason})
            entries[entry.key] = entry
            self._write(entries)
            return entry

    def remove(self, workspace_id: str, job_id: str) -> OrphanEntry | None:
        with self._lock:
            entries = self._read()
            entry = entries.pop(f"{workspace_id}:{job_id}", None)
            if entry is not None:
                self._write(entries)
            return entry

    def for_workspace(self, workspace_id: str) -> list[OrphanEntry]:
        return [e for e in self.list() if e.workspace_id == workspace_id]
