"""Process-wide host of the durable jobs: the bridge between DBOS workflows and the server state.

Workflow functions are module-level (DBOS registers them by name and recovers them at launch), so
they reach the server's :class:`~orange_server.state.AppState` through the single :class:`JobHost`
installed by :func:`orange_server.jobs.runner.jobs_lifespan` *before* ``DBOS.launch()``.

The host keeps only in-process, non-durable things:

* the serving event loop (all workflows run on it, see :mod:`.dbos_setup`);
* the asyncio task of every live workflow execution (to stop a blocked workflow on pause/cancel and
  to cancel executions on shutdown, which leaves them ``PENDING`` for recovery);
* per-job locks serialising job-state bookkeeping between workflows and control requests;
* answer delivery (``DBOS.send`` to every waiting workflow) and the workspace event subscriptions
  that trigger it for ``question.answered`` events;
* keep-awake helpers and orphan-decision signals;
* the machine-wide capacity controller (``[jobs] max_running``, :mod:`.capacity`).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dbos import DBOS
from orange_core.events import Actor
from orange_core.explore.jobs import ACTIVE_STATES as _CORE_ACTIVE_STATES
from orange_core.explore.jobs import TERMINAL_STATES as _CORE_TERMINAL_STATES
from orange_core.jobs import Answer
from orange_core.secrets import redact

from orange_server.jobs.capacity import CapacityController
from orange_server.jobs.context import answer_message, answer_topic
from orange_server.jobs.errors import JobsUnavailable
from orange_server.jobs.keep_awake import KeepAwake

if TYPE_CHECKING:
    from orange_core.events import Event

__all__ = [
    "ACTIVE_STATES",
    "SYSTEM_ACTOR",
    "TERMINAL_STATES",
    "JobHost",
    "get_host",
    "install_host",
    "parse_workflow_id",
    "require_host",
    "uninstall_host",
    "workflow_id_for",
    "workflow_prefix",
]

log = logging.getLogger(__name__)

SYSTEM_ACTOR = Actor.system("jobs")
#: Completed / failed / cancelled (``orange_core.explore.jobs.TERMINAL_STATES``); ``orphaned`` is not
#: terminal: such a job is resumed or cancelled.
TERMINAL_STATES = _CORE_TERMINAL_STATES
#: Jobs that are not finished, orphaned ones included (``orange_core.explore.jobs.ACTIVE_STATES``).
ACTIVE_STATES = _CORE_ACTIVE_STATES


def workflow_prefix(workspace_id: str, job_id: str) -> str:
    return f"{workspace_id}:{job_id}:"


def workflow_id_for(workspace_id: str, job_id: str, run: int) -> str:
    """DBOS workflow id of run ``run`` (1-based) of a job: ``<ws_id>:<job_id>:<run>``."""
    return f"{workflow_prefix(workspace_id, job_id)}{run}"


def parse_workflow_id(workflow_id: str) -> tuple[str, str, int] | None:
    """``(workspace_id, job_id, run)`` or ``None`` for ids not made by :func:`workflow_id_for`."""
    ws_id, sep, rest = workflow_id.rpartition(":")
    if not sep:
        return None
    ws, sep2, job = ws_id.rpartition(":")
    if not sep2 or not ws or not job:
        return None
    try:
        return ws, job, int(rest)
    except ValueError:
        return None


class JobHost:
    """See the module docstring. One instance per server process (``install_host``)."""

    def __init__(self, state: Any, loop: asyncio.AbstractEventLoop) -> None:
        self.state = state
        self.loop = loop
        self.shutting_down = False
        self.keep_awake = KeepAwake()
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._tasks_lock = threading.Lock()
        self._job_locks: dict[tuple[str, str], threading.RLock] = {}
        self._job_locks_guard = threading.Lock()
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._watched: dict[int, tuple[Any, Callable[[], None]]] = {}
        self._watch_lock = threading.Lock()
        self._orphan_events: dict[tuple[str, str], asyncio.Event] = {}
        self.starting: set[tuple[str, str]] = set()
        self.reconciled: set[str] = set()
        self.background: set[asyncio.Task[Any]] = set()
        self.capacity = CapacityController(lambda: self.state.app_config.jobs.max_running)
        from orange_server.jobs.auto_assess import AutoAssessor
        from orange_server.jobs.auto_verify import AutoVerifier

        self.auto_verifier = AutoVerifier(self)
        self.auto_assessor = AutoAssessor(self)

    # --- settings -------------------------------------------------------------------------------
    @property
    def settings(self) -> Any:
        return self.state.settings

    @property
    def home(self) -> Path:
        return Path(self.state.settings.home)

    @property
    def demo(self) -> bool:
        return getattr(self.state.settings, "runtime_mode", "real") == "demo"

    # --- workflow tasks ---------------------------------------------------------------------------
    def register_task(self, workflow_id: str, task: asyncio.Task[Any] | None) -> None:
        if task is None:
            return
        with self._tasks_lock:
            self._tasks[workflow_id] = task

    def unregister_task(self, workflow_id: str, task: asyncio.Task[Any] | None) -> None:
        with self._tasks_lock:
            if self._tasks.get(workflow_id) is task:
                self._tasks.pop(workflow_id, None)

    def live_workflow_ids(self) -> list[str]:
        with self._tasks_lock:
            return [wid for wid, t in self._tasks.items() if not t.done()]

    def set_starting(self, key: tuple[str, str], starting: bool) -> None:
        """Mark ``(workspace_id, job_id)`` as being started / resumed (or no longer)."""
        with self._tasks_lock:
            if starting:
                self.starting.add(key)
            else:
                self.starting.discard(key)

    def maintenance_jobs(self, workspace_id: str) -> list[str]:
        """Jobs of the workspace this host is starting or running right now (their ledger state may not
        say so yet); maintenance of the workspace (rollback, cache move) is refused while there are any."""
        with self._tasks_lock:
            jobs = {job for ws, job in self.starting if ws == workspace_id}
            for wid, task in self._tasks.items():
                parsed = parse_workflow_id(wid)
                if parsed and parsed[0] == workspace_id and not task.done():
                    jobs.add(parsed[1])
            return sorted(jobs)

    def live_workflow_ids_for(self, workspace_id: str, job_id: str) -> list[str]:
        prefix = workflow_prefix(workspace_id, job_id)
        return [wid for wid in self.live_workflow_ids() if wid.startswith(prefix)]

    def cancel_task(self, workflow_id: str) -> bool:
        """Cancel the asyncio task of a live execution (thread-safe). The DBOS status is untouched
        (``PENDING`` unless the caller cancelled the workflow in DBOS first)."""
        with self._tasks_lock:
            task = self._tasks.get(workflow_id)
        if task is None or task.done():
            return False
        task.get_loop().call_soon_threadsafe(task.cancel)
        return True

    async def stop_workflow(self, workflow_id: str, *, wait_s: float = 5.0) -> None:
        """Cancel a workflow in DBOS (terminal ``CANCELLED``) and stop its live execution now.

        DBOS cancellation alone only takes effect at the next step boundary (a ``recv`` keeps
        waiting until its timeout), hence the task cancellation. Waits (up to ``wait_s``) until the
        execution has ended, so that callers can write the job's state after it."""
        try:
            await DBOS.cancel_workflow_async(workflow_id)
        except Exception as exc:
            log.warning("cannot cancel workflow %s: %s", workflow_id, redact(str(exc))[:200])
        with self._tasks_lock:
            task = self._tasks.get(workflow_id)
        if not self.cancel_task(workflow_id) or task is None:
            return
        try:
            same_loop = task.get_loop() is asyncio.get_running_loop()
        except RuntimeError:
            same_loop = False
        if same_loop and wait_s > 0:
            with contextlib.suppress(Exception):
                await asyncio.wait({task}, timeout=wait_s)

    async def cancel_all_tasks(self, timeout_s: float = 5.0) -> None:
        """Shutdown: cancel every live execution; DBOS keeps them ``PENDING`` and recovers them."""
        with self._tasks_lock:
            tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.get_loop().call_soon_threadsafe(task.cancel)
        current = [t for t in tasks if t.get_loop() is asyncio.get_running_loop()]
        if current:
            with contextlib.suppress(Exception):
                await asyncio.wait(current, timeout=timeout_s)

    # --- locks ---------------------------------------------------------------------------------
    def job_lock(self, workspace_id: str, job_id: str) -> threading.RLock:
        """Serialises job-state bookkeeping (workflow) and control requests (routes) of one job."""
        key = (workspace_id, job_id)
        with self._job_locks_guard:
            lock = self._job_locks.get(key)
            if lock is None:
                lock = self._job_locks[key] = threading.RLock()
            return lock

    def start_lock(self, workspace_id: str) -> asyncio.Lock:
        """Serialises job starts in a workspace (the one-exploration rule is check-then-create)."""
        lock = self._start_locks.get(workspace_id)
        if lock is None:
            lock = self._start_locks[workspace_id] = asyncio.Lock()
        return lock

    # --- orphan decisions ----------------------------------------------------------------------
    def orphan_event(self, workspace_id: str, job_id: str) -> asyncio.Event:
        key = (workspace_id, job_id)
        event = self._orphan_events.get(key)
        if event is None:
            event = self._orphan_events[key] = asyncio.Event()
        return event

    def signal_orphan(self, workspace_id: str, job_id: str) -> None:
        event = self._orphan_events.get((workspace_id, job_id))
        if event is not None:
            self.loop.call_soon_threadsafe(event.set)

    # --- answer delivery -------------------------------------------------------------------------
    async def deliver_answer_async(self, workspace_id: str, answer: Answer, job_ids: Iterable[str]) -> int:
        """Send ``answer`` to every live (``PENDING``) workflow of ``job_ids``; returns the count.

        Idempotent: the DBOS idempotency key ``answer:<qid>`` is per destination workflow."""
        if self.shutting_down:
            return 0
        sent = 0
        for job_id in dict.fromkeys(j for j in job_ids if j):
            try:
                workflows = await DBOS.list_workflows_async(
                    workflow_id_prefix=workflow_prefix(workspace_id, job_id),
                    status=["PENDING", "ENQUEUED"],
                    load_input=False,
                    load_output=False,
                )
            except Exception as exc:
                log.warning("cannot list workflows of %s: %s", job_id, redact(str(exc))[:200])
                continue
            for wf in workflows:
                try:
                    await DBOS.send_async(
                        wf.workflow_id,
                        answer_message(answer),
                        topic=answer_topic(answer.question_id),
                        idempotency_key=f"answer:{answer.question_id}",
                    )
                    sent += 1
                except Exception as exc:
                    log.warning(
                        "cannot deliver answer %s to %s: %s",
                        answer.question_id,
                        wf.workflow_id,
                        redact(str(exc))[:200],
                    )
        return sent

    def submit(self, coro: Any, *, wait_s: float | None = None) -> Any:
        """Run ``coro`` as a task on the serving loop, from any thread, in a **fresh context** (so a
        call made from inside a workflow step - e.g. a subscriber fired by a commit in a step - is not
        mistaken by DBOS for workflow code). From the loop thread it is fire-and-forget; from another
        thread it waits up to ``wait_s`` seconds for the result (``None``: no wait)."""
        result: Future[Any] = Future()

        def start() -> None:
            try:
                task = self.loop.create_task(coro, context=contextvars.Context())
            except BaseException as exc:  # loop closing
                coro.close()
                result.set_exception(exc)
                return
            self.background.add(task)

            def done(t: asyncio.Task[Any]) -> None:
                self.background.discard(t)
                if t.cancelled():
                    result.cancel()
                elif t.exception() is not None:
                    result.set_exception(t.exception())  # type: ignore[arg-type]
                else:
                    result.set_result(t.result())

            task.add_done_callback(done)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            start()
            return None
        if self.loop.is_closed():
            coro.close()
            return None
        self.loop.call_soon_threadsafe(start, context=contextvars.Context())
        if wait_s is None:
            return None
        try:
            return result.result(timeout=wait_s)
        except Exception as exc:
            log.warning("background job call failed: %s", redact(str(exc))[:200])
            return None

    def deliver_answer(self, workspace: Any, question: Any) -> None:
        """``AppState.on_answer`` hook: called (from any thread) after a question was answered.

        ``workspace``: the workspace id or an object with ``.id``; ``question``: an answered
        :class:`~orange_core.questions.Question` (or its dict). Unanswered / job-less questions are
        ignored."""
        ws_id = workspace if isinstance(workspace, str) else getattr(workspace, "id", None)
        answer, job_ids = _answer_and_jobs(question)
        if not ws_id or answer is None or not job_ids:
            return
        self.submit(self.deliver_answer_async(ws_id, answer, job_ids), wait_s=10.0)

    # --- workspace subscriptions ----------------------------------------------------------------
    def watch_workspace(self, workspace: Any) -> None:
        """Deliver answers for every ``question.answered`` event of ``workspace`` (any writer:
        REST route, chat tool, CLI through the server), start the verification of points queued by
        ``[points] verify_mode = "auto"`` (:mod:`orange_server.jobs.auto_verify`) and the fine assessment
        of selected points (:mod:`orange_server.jobs.auto_assess`). Safe to call repeatedly."""
        key = id(workspace)
        with self._watch_lock:
            if key in self._watched:
                return
            ws_id = workspace.id

            def on_events(events: list[Event]) -> None:
                try:
                    self.auto_verifier.on_events(ws_id, events)
                except Exception:  # never break the commit that notified us
                    log.exception("automatic verification of %s failed", ws_id)
                try:
                    self.auto_assessor.on_events(ws_id, events)
                except Exception:  # never break the commit that notified us
                    log.exception("fine assessment of %s failed", ws_id)
                for event in events:
                    if event.type != "question.answered" or not event.subject:
                        continue
                    data = event.data or {}
                    job_ids = [*(data.get("job_ids") or []), data.get("job_id")]
                    job_ids = [j for j in job_ids if j]
                    if not job_ids:
                        continue
                    answer = Answer(
                        question_id=event.subject,
                        answer=str(data.get("answer") or ""),
                        option_index=data.get("option_index"),
                        answered_by=str(data.get("answered_by") or "user"),
                    )
                    self.submit(self.deliver_answer_async(ws_id, answer, job_ids))

            unsubscribe = workspace.subscribe(on_events)
            self._watched[key] = (workspace, unsubscribe)

    def unwatch_workspace(self, workspace: Any) -> None:
        """Stop delivering answers for ``workspace`` (it was closed for maintenance)."""
        with self._watch_lock:
            item = self._watched.pop(id(workspace), None)
        if item is not None:
            with contextlib.suppress(Exception):
                item[1]()

    def unwatch_all(self) -> None:
        with self._watch_lock:
            items = list(self._watched.values())
            self._watched.clear()
        for _, unsubscribe in items:
            with contextlib.suppress(Exception):
                unsubscribe()


def _answer_and_jobs(question: Any) -> tuple[Answer | None, list[str]]:
    if question is None:
        return None, []
    if isinstance(question, Answer):
        return question, []
    data = question if isinstance(question, dict) else question.model_dump(mode="json")
    if data.get("status", "answered") != "answered" or data.get("answer") is None:
        return None, []
    answer = Answer(
        question_id=str(data.get("id") or data.get("question_id")),
        answer=str(data["answer"]),
        option_index=data.get("option_index"),
        answered_by=str(data.get("answered_by") or "user"),
    )
    job_ids = [*(data.get("job_ids") or []), data.get("job_id")]
    return answer, [j for j in job_ids if j]


_host: JobHost | None = None


def install_host(host: JobHost) -> None:
    global _host
    _host = host


def uninstall_host(host: JobHost | None = None) -> None:
    global _host
    if host is None or _host is host:
        _host = None


def get_host() -> JobHost | None:
    return _host


def require_host() -> JobHost:
    if _host is None or _host.shutting_down:
        raise JobsUnavailable("durable jobs are not running in this server")
    return _host
