"""``[points] verify_mode = "auto"``: a point the user adds is verified without a second command.

:meth:`PointService.add_user_point` queues such a point (transition reason ``verify_mode_auto``). The
job host watches every open workspace (:meth:`JobHost.watch_workspace`); for those events it waits
:data:`AUTO_VERIFY_DEBOUNCE_S` (points added together - an import, a chat that adds several - share
one job), then starts **one** ``verify`` job (actor ``system:auto_verify``) for the points that still
wait: queued, no open blocking question, not paused, and not already taken by a live job. While an
exploration is active it verifies queued points itself, so nothing is started.

:func:`points_needing_verification` is shared with the inbox (an answered blocking question starts a
verification the same way).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterable
from typing import Any

from orange_core.events import Actor, Event
from orange_core.secrets import redact

__all__ = [
    "ACTIVE_JOB_STATES",
    "AUTO_VERIFY_DEBOUNCE_S",
    "AUTO_VERIFY_REASON",
    "AutoVerifier",
    "auto_queued_points",
    "points_needing_verification",
    "set_debounce",
]

log = logging.getLogger(__name__)

#: A job in one of these states still verifies its points (paused / orphaned ones once resumed).
ACTIVE_JOB_STATES = frozenset({"pending", "running", "waiting_input", "paused", "orphaned"})
#: Transition reason of a point queued by ``verify_mode = "auto"``.
AUTO_VERIFY_REASON = "verify_mode_auto"
#: Seconds to wait for more points before the job starts.
AUTO_VERIFY_DEBOUNCE_S = 1.0
_debounce_s = AUTO_VERIFY_DEBOUNCE_S


def set_debounce(seconds: float | None) -> None:
    """Tests: change the debounce (``None``: the default)."""
    global _debounce_s
    _debounce_s = AUTO_VERIFY_DEBOUNCE_S if seconds is None else max(0.0, float(seconds))


def debounce_s() -> float:
    return _debounce_s


def auto_queued_points(events: Iterable[Event]) -> list[str]:
    """Ids of the points ``events`` queued because of ``verify_mode = "auto"``."""
    out: list[str] = []
    for event in events:
        if event.type != "point.transitioned" or not event.subject:
            continue
        data = event.data or {}
        if data.get("to") == "queued" and data.get("reason") == AUTO_VERIFY_REASON and event.subject not in out:
            out.append(event.subject)
    return out


def points_needing_verification(ow: Any, pids: Iterable[str]) -> list[str]:
    """Those of ``pids`` that wait for a verification nobody will run: queued, no blocking question,
    not paused, not among the points of a live verify job, and no exploration active (it verifies
    queued points itself). Empty when the workspace has no job tracking."""
    from orange_core.points import PointStatus

    jobs = getattr(ow, "jobs", None)
    if jobs is None:
        return []
    waiting: list[str] = []
    for pid in dict.fromkeys(pids):
        if not pid or not ow.points.exists(pid):
            continue
        point = ow.points.get(pid)
        if point.status is not PointStatus.QUEUED or point.flags.needs_input or point.flags.paused:
            continue
        waiting.append(pid)
    if not waiting:
        return []
    taken: set[str] = set()
    for job in jobs.list():
        state = getattr(job.state, "value", job.state)
        kind = getattr(job.kind, "value", job.kind)
        if state not in ACTIVE_JOB_STATES:
            continue
        if kind == "explore":
            return []
        if kind == "verify":
            taken.update((job.params or {}).get("point_ids", []))
    return [pid for pid in waiting if pid not in taken]


class AutoVerifier:
    """Per-host batching of auto-queued points (one pending batch per workspace)."""

    def __init__(self, host: Any) -> None:
        self.host = host
        self._pending: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def on_events(self, ws_id: str, events: Iterable[Event]) -> None:
        """Workspace subscriber (any thread)."""
        pids = auto_queued_points(events)
        if not pids or self.host.shutting_down:
            return
        with self._lock:
            batch = self._pending.get(ws_id)
            if batch is not None:  # a batch is already waiting: join it
                batch.extend(p for p in pids if p not in batch)
                return
            self._pending[ws_id] = list(pids)
        try:
            self.host.submit(self._start_later(ws_id))
        except Exception as exc:  # loop closing
            with self._lock:
                self._pending.pop(ws_id, None)
            log.warning("cannot schedule the automatic verification: %s", exc)

    async def _start_later(self, ws_id: str) -> None:
        delay = debounce_s()
        if delay > 0:
            await asyncio.sleep(delay)
        with self._lock:
            pids = self._pending.pop(ws_id, [])
        if not pids or self.host.shutting_down:
            return
        from fastapi.concurrency import run_in_threadpool

        from orange_server.jobs.runner import start_job

        try:
            ows = await run_in_threadpool(self.host.state.workspaces.get, ws_id)
            todo = await run_in_threadpool(points_needing_verification, ows, pids)
            if todo:
                await start_job(
                    self.host.state,
                    ows,
                    "verify",
                    {"point_ids": todo},
                    actor=Actor.system("auto_verify"),
                    delegation={"via": "auto_verify"},
                )
        except Exception as exc:  # the points stay queued: "orange point verify" still works
            log.warning("cannot start the automatic verification of %s: %s", ", ".join(pids), redact(str(exc))[:200])
