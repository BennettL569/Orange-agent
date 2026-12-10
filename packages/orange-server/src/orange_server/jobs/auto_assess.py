"""Fine assessment after selection (plan D11a option C, §5.2 "选择时确认主目标").

Selecting a point confirms its primary venue. When ``[venues] assess_on_select`` is on (the default) and that
venue has a profile of its own (``venue/…``, not a tier), the job host starts an ``assess`` job (actor
``system:auto_assess``, params ``{point_ids: [pid], targets: [target], trigger: "selected"}``): the whole judge
panel plus the ``venue_assessor`` models assess the point against the venue's own profile.

The host watches every open workspace (:meth:`JobHost.watch_workspace`), so any writer of the select starts it
(REST route, chat tool, CLI through the server). For a ``point.transitioned`` event with ``to == "selected"`` it
waits :data:`AUTO_ASSESS_DEBOUNCE_S`, re-reads the point and asks
:func:`orange_core.explore.assess_job.fine_assessment_plan` (disabled, no profile, a tier target, a point
the job would skip, a current fine verdict exists, or a live ``assess`` job covers it already → nothing
starts). Errors are logged, never raised.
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
    "AUTO_ASSESS_DEBOUNCE_S",
    "AutoAssessor",
    "fine_assessment_for",
    "selected_points",
    "set_debounce",
]

log = logging.getLogger(__name__)

#: Seconds between the select and the start of the fine assessment.
AUTO_ASSESS_DEBOUNCE_S = 0.5
_debounce_s = AUTO_ASSESS_DEBOUNCE_S


def set_debounce(seconds: float | None) -> None:
    """Tests: change the debounce (``None``: the default)."""
    global _debounce_s
    _debounce_s = AUTO_ASSESS_DEBOUNCE_S if seconds is None else max(0.0, float(seconds))


def debounce_s() -> float:
    return _debounce_s


def selected_points(events: Iterable[Event]) -> list[str]:
    """Ids of the points ``events`` moved to ``selected``."""
    out: list[str] = []
    for event in events:
        if event.type != "point.transitioned" or not event.subject:
            continue
        if (event.data or {}).get("to") == "selected" and event.subject not in out:
            out.append(event.subject)
    return out


def fine_assessment_for(ow: Any, pid: str) -> Any:
    """:class:`~orange_core.explore.assess_job.FineAssessment` of ``pid`` in the open workspace ``ow`` (also
    what the select route answers)."""
    from orange_core.explore.assess_job import FineAssessment, fine_assessment_plan

    if not ow.points.exists(pid):
        return FineAssessment(reason="no_primary_venue")
    point = ow.points.get(pid)
    jobs = getattr(ow, "jobs", None)
    active = jobs.running("assess") if jobs is not None else []
    return fine_assessment_plan(point, ow.workspace.config, ow.venues, active)


class AutoAssessor:
    """Starts the fine assessment of selected points (one job per point)."""

    def __init__(self, host: Any) -> None:
        self.host = host
        self._pending: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def on_events(self, ws_id: str, events: Iterable[Event]) -> None:
        """Workspace subscriber (any thread)."""
        pids = selected_points(events)
        if not pids or self.host.shutting_down:
            return
        for pid in pids:
            key = (ws_id, pid)
            with self._lock:
                if key in self._pending:
                    continue
                self._pending.add(key)
            try:
                self.host.submit(self._start_later(ws_id, pid))
            except Exception as exc:  # loop closing
                with self._lock:
                    self._pending.discard(key)
                log.warning("cannot schedule the fine assessment of %s: %s", pid, exc)

    async def _start_later(self, ws_id: str, pid: str) -> None:
        try:
            delay = debounce_s()
            if delay > 0:
                await asyncio.sleep(delay)
            if self.host.shutting_down:
                return
            from fastapi.concurrency import run_in_threadpool

            from orange_server.jobs.runner import start_job

            ows = await run_in_threadpool(self.host.state.workspaces.get, ws_id)
            plan = await run_in_threadpool(fine_assessment_for, ows, pid)
            if not plan.planned or plan.target is None:
                log.info("no fine assessment of %s: %s", pid, plan.reason)
                return
            await start_job(
                self.host.state,
                ows,
                "assess",
                {"point_ids": [pid], "targets": [plan.target], "trigger": "selected"},
                actor=Actor.system("auto_assess"),
                delegation={"via": "auto_assess"},
            )
        except Exception as exc:  # "orange point assess" still works
            log.warning("cannot start the fine assessment of %s: %s", pid, redact(str(exc))[:200])
        finally:
            with self._lock:
                self._pending.discard((ws_id, pid))
