"""Machine-wide capacity controller of the background jobs (plan §5.5 "机器级资源调度"; DeerFlow 2.x's
capacity controller, a reference rebuild — no code copied).

``[jobs] max_running`` (app config, default 4) is the number of jobs that may *execute* at the same
time on this computer, across all projects. A job that waits for the user's answer, is paused or is
orphaned holds no slot.

* :func:`~orange_server.jobs.workflows.run_job` acquires a slot after the workspace gate and **before**
  the job is marked running, so a queued job stays ``pending`` and nothing is written to the event log
  while it waits (a recovered or resumed run that waits records nothing either). The slot is released
  in the workflow's ``finally``.
* :meth:`~orange_server.jobs.context.DbosJobContext.wait_for_answer` releases the slot once a wait
  really starts and acquires one again after the answer arrived, before the pipeline continues.
* Slot handling is plain asyncio on the host's loop (every workflow runs there): never a DBOS step, so
  the recorded step sequence — and therefore replay — is unchanged.
* The limit is read from the current app config at every check (and waiters re-check it every
  :data:`POLL_S` seconds), so a changed ``max_running`` applies without a restart.
* A queued job is ``pending``: a cancel ends it at once (the control route stops its execution, the
  waiting ``acquire`` is cancelled); a pause is cooperative like for any pending job — it is honoured at
  the job's first checkpoint once it got its slot (``orange_server.jobs.runner``).

Why not DBOS queue concurrency: a queue slot is held for the whole workflow, and an Orange workflow
may wait days or weeks for an answer in the inbox (``DBOS.recv``) — it would block every other job
meanwhile. Waiting for an answer must not count, so the slots are managed here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

__all__ = ["DEFAULT_MAX_RUNNING", "POLL_S", "CapacityController"]

log = logging.getLogger(__name__)

DEFAULT_MAX_RUNNING = 4
#: Seconds between re-checks of a waiting ``acquire`` (picks up a raised limit without a signal).
POLL_S = 2.0


class CapacityController:
    """Slots of executing jobs, keyed by DBOS workflow id (see the module docstring)."""

    def __init__(self, limit: Callable[[], int] | None = None, *, poll_s: float = POLL_S) -> None:
        self._limit = limit
        self._poll_s = poll_s
        self._holders: set[str] = set()
        self._queued: dict[str, tuple[str, str]] = {}
        self._cond: asyncio.Condition | None = None
        self._wakers: set[asyncio.Task[None]] = set()

    # --- state ----------------------------------------------------------------------------------
    def limit(self) -> int:
        """The current ``[jobs] max_running`` (at least 1; the default when it cannot be read)."""
        if self._limit is None:
            return DEFAULT_MAX_RUNNING
        try:
            return max(1, int(self._limit()))
        except Exception:  # a config being rewritten: keep jobs moving with the default
            return DEFAULT_MAX_RUNNING

    @property
    def running(self) -> int:
        """Slots in use."""
        return len(self._holders)

    def holds(self, workflow_id: str) -> bool:
        return workflow_id in self._holders

    def is_queued(self, workspace_id: str, job_id: str) -> bool:
        """True while a run of the job waits for a slot (the API's ``queued`` flag)."""
        return (workspace_id, job_id) in self._queued.values()

    def queued_jobs(self) -> list[tuple[str, str]]:
        return list(self._queued.values())

    def _condition(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    # --- slots ----------------------------------------------------------------------------------
    async def acquire(self, workflow_id: str, workspace_id: str, job_id: str) -> None:
        """Wait for a free slot (no-op when ``workflow_id`` holds one already). Cancellable."""
        if workflow_id in self._holders:
            return
        cond = self._condition()
        async with cond:
            if len(self._holders) >= self.limit():
                log.info("job %s waits for a free slot (%d running)", job_id, len(self._holders))
            self._queued[workflow_id] = (workspace_id, job_id)
            try:
                while len(self._holders) >= self.limit():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(cond.wait(), self._poll_s)
            finally:
                self._queued.pop(workflow_id, None)
            self._holders.add(workflow_id)

    def release(self, workflow_id: str) -> None:
        """Give the slot back (no-op when ``workflow_id`` holds none) and wake the waiters. Synchronous,
        so it also runs in a ``finally`` of a cancelled workflow without awaiting anything."""
        if workflow_id not in self._holders:
            return
        self._holders.discard(workflow_id)
        self.wake()

    def wake(self) -> None:
        """Wake the waiters soon (after a release or a changed ``max_running``); they also re-check
        every :data:`POLL_S` seconds on their own."""
        if self._cond is None or not self._queued:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # not on the loop: the waiters' own re-check picks it up
        task = loop.create_task(self._notify())
        self._wakers.add(task)
        task.add_done_callback(self._wakers.discard)

    async def _notify(self) -> None:
        cond = self._condition()
        async with cond:
            cond.notify_all()
