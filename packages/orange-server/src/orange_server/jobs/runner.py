"""Starting, controlling and reconciling durable jobs (plan §5.5 run mode, D5; ARCHITECTURE.md §6).

Lifecycle (:func:`jobs_lifespan`, entered by ``create_app``'s lifespan when jobs are enabled):

1. install the :class:`~orange_server.jobs.host.JobHost` (workflows reach the server state through
   it), set ``app_state.on_answer`` and launch DBOS **from the serving event loop**; DBOS then
   recovers the ``PENDING`` workflows of this executor and version on that loop by itself;
2. reconcile in the background: job states for workflows that ended (or can never resume, e.g. an
   older workflow version) while the server was down, and orphan decisions;
3. hourly inbox reminders (:mod:`.reminders`);
4. on exit: cancel the live executions (they stay ``PENDING`` and are recovered next time), stop
   keep-awake helpers, ``DBOS.destroy()``.

Jobs and workflow runs: a job (``J0003``, ``JobService``) has one or more DBOS workflow runs with ids
``<workspace_id>:<job_id>:<n>``. A pause while running is cooperative (``ctx.checkpoint()`` raises
``JobPaused``); a pause/cancel while the job waits for an answer stops the run at once. ``resume``
starts run ``n+1``, which continues from the persisted workspace state (the pipelines are written
to pick up where the event log says they are).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dbos import DBOS, SetWorkflowID
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.explore.jobs import InvalidJobTransition
from orange_core.jobs import Control, JobInfo, JobState
from orange_core.secrets import redact
from starlette.concurrency import run_in_threadpool

from orange_server.jobs import dbos_setup
from orange_server.jobs.dbos_setup import ORANGE_WF_VERSION
from orange_server.jobs.errors import OrphanNotFound, WorkspaceUnreachable
from orange_server.jobs.host import (
    SYSTEM_ACTOR,
    TERMINAL_STATES,
    JobHost,
    get_host,
    install_host,
    parse_workflow_id,
    require_host,
    uninstall_host,
    workflow_id_for,
    workflow_prefix,
)
from orange_server.jobs.orphans import OrphanEntry, OrphanRegistry
from orange_server.jobs.workflows import (
    WORKFLOW_NAMES,
    WORKFLOWS,
    job_kind_enum,
    mark_running,
    normalize_params,
    set_state_if_changed,
    try_open_workspace,
)

__all__ = [
    "control_job",
    "decide_orphan",
    "deliver_answer",
    "jobs_lifespan",
    "list_orphans",
    "reconcile_jobs",
    "reconcile_workspace",
    "start_job",
]

log = logging.getLogger(__name__)

_LIVE = ["PENDING", "ENQUEUED"]


# --- lifespan -------------------------------------------------------------------------------------


@asynccontextmanager
async def jobs_lifespan(app_state: Any, *, reminders: bool = True) -> AsyncIterator[JobHost | None]:
    """Run the durable-job engine for the lifetime of the app (see the module docstring).

    ``app_state.extras["dbos_polling_interval_s"]`` overrides the DBOS polling interval (tests)."""
    settings = app_state.settings
    if not getattr(settings, "dbos_enabled", True):
        yield None
        return
    host = JobHost(app_state, asyncio.get_running_loop())
    install_host(host)
    app_state.on_answer = host.deliver_answer
    hooks = getattr(app_state.workspaces, "on_open", None)

    def on_open(ows: Any) -> None:
        host.watch_workspace(ows.workspace)

    if isinstance(hooks, list):
        hooks.append(on_open)
    for ows in _opened(app_state):
        host.watch_workspace(ows.workspace)
    extras = getattr(app_state, "extras", None) or {}
    polling = float(extras.get("dbos_polling_interval_s") or dbos_setup.DEFAULT_POLLING_INTERVAL_S)
    try:
        dbos_setup.launch(home=Path(settings.home), polling_interval_s=polling)
    except BaseException:
        _unhook(hooks, on_open)
        uninstall_host(host)
        app_state.on_answer = _noop_answer
        raise
    _spawn(host, reconcile_jobs(host), "reconcile")
    if reminders:
        from orange_server.jobs.reminders import reminder_loop

        _spawn(host, reminder_loop(app_state), "reminders")
    try:
        yield host
    finally:
        host.shutting_down = True
        for task in list(host.background):
            task.cancel()
        await host.cancel_all_tasks()
        host.keep_awake.stop_all()
        _unhook(hooks, on_open)
        host.unwatch_all()
        app_state.on_answer = _noop_answer
        try:
            dbos_setup.shutdown()
        finally:
            uninstall_host(host)


def _noop_answer(workspace: Any, question: Any) -> None:
    return None


def _opened(app_state: Any) -> list[Any]:
    opened = getattr(app_state.workspaces, "opened", None)
    try:
        return list(opened()) if callable(opened) else []
    except Exception:
        return []


def _unhook(hooks: Any, callback: Any) -> None:
    if isinstance(hooks, list):
        with contextlib.suppress(ValueError):
            hooks.remove(callback)


def _spawn(host: JobHost, coro: Any, name: str) -> None:
    task = asyncio.get_running_loop().create_task(coro, name=f"orange-jobs-{name}")
    host.background.add(task)
    task.add_done_callback(host.background.discard)


def deliver_answer(workspace: Any, question: Any) -> None:
    """Module-level form of ``AppState.on_answer`` (no-op when jobs are not running)."""
    host = get_host()
    if host is not None:
        host.deliver_answer(workspace, question)


# --- start ----------------------------------------------------------------------------------------


async def _live_runs(workspace_id: str, job_id: str) -> list[Any]:
    return await DBOS.list_workflows_async(
        workflow_id_prefix=workflow_prefix(workspace_id, job_id),
        status=_LIVE,
        load_input=False,
        load_output=False,
    )


async def _next_run(workspace_id: str, job_id: str) -> int:
    runs = await DBOS.list_workflows_async(
        workflow_id_prefix=workflow_prefix(workspace_id, job_id), load_input=False, load_output=False
    )
    numbers = [parsed[2] for wf in runs if (parsed := parse_workflow_id(wf.workflow_id))]
    return max(numbers, default=0) + 1


async def _launch_run(host: JobHost, ows: Any, job: JobInfo, run: int) -> str:
    wf_id = workflow_id_for(ows.id, job.id, run)
    params_json = json.dumps(job.params or {}, sort_keys=True)
    with SetWorkflowID(wf_id):
        await DBOS.start_workflow_async(
            WORKFLOWS[job.kind.value], ows.id, str(ows.workspace.root), job.id, params_json
        )
    await run_in_threadpool(ows.jobs.attach_workflow, job.id, wf_id)
    return wf_id


async def start_job(
    state: Any, ows: Any, kind: str, params: dict[str, Any] | None = None, *, actor: Actor | None = None
) -> JobInfo:
    """Create job ``kind`` in ``ows`` and start its durable workflow.

    Raises ``jobs.invalid_kind`` / ``jobs.invalid_params`` (422), ``job.already_running`` (409, from
    ``JobService.create``) for a second active exploration, ``jobs.unavailable`` (503) when DBOS is
    not running."""
    host = require_host()
    job_kind = job_kind_enum(kind)
    clean = normalize_params(kind, params)
    actor = actor or Actor.user("api")
    host.watch_workspace(ows.workspace)
    async with host.start_lock(ows.id):
        job = await run_in_threadpool(lambda: ows.jobs.create(job_kind, clean, actor=actor))
        key = (ows.id, job.id)
        host.starting.add(key)
        try:
            await _launch_run(host, ows, job, 1)
        except Exception as exc:
            log.exception("cannot start the workflow of job %s", job.id)
            await run_in_threadpool(
                set_state_if_changed,
                host,
                ows,
                job.id,
                JobState.FAILED,
                reason="start_failed",
                error=_short(exc),
            )
            raise
        finally:
            host.starting.discard(key)
    return await run_in_threadpool(ows.jobs.get, job.id)


def _short(exc: BaseException) -> str:
    if isinstance(exc, OrangeError):
        return f"{exc.code}: {redact(exc.message)[:200]}"
    return f"internal: {type(exc).__name__}"


# --- control --------------------------------------------------------------------------------------


async def control_job(
    state: Any, ows: Any, job_id: str, action: str, *, actor: Actor | None = None
) -> JobInfo:
    """``pause`` | ``resume`` | ``cancel`` a job (see the module docstring); returns the job.

    Refusals raise ``job.invalid_transition`` (409); an unknown job ``job.not_found`` (404)."""
    host = require_host()
    actor = actor or Actor.user("api")
    job = await run_in_threadpool(ows.jobs.get, job_id)
    if action == "pause":
        await _pause(host, ows, job, actor)
    elif action == "cancel":
        await _cancel(host, ows, job, actor)
    elif action == "resume":
        await _resume(host, ows, job, actor)
    else:
        raise InvalidJobTransition(f"unknown job action {action!r}", details={"action": action})
    return await run_in_threadpool(ows.jobs.get, job_id)


def _refuse(message: str, job: JobInfo, action: str) -> InvalidJobTransition:
    return InvalidJobTransition(
        message, details={"job_id": job.id, "state": job.state.value, "control": action}
    )


async def _stop_live_runs(host: JobHost, ows: Any, job_id: str) -> None:
    for wf in await _live_runs(ows.id, job_id):
        await host.stop_workflow(wf.workflow_id)


async def _pause(host: JobHost, ows: Any, job: JobInfo, actor: Actor) -> None:
    if job.state not in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
        raise _refuse("only a running job can be paused", job, "pause")

    def request() -> JobState:
        with host.job_lock(ows.id, job.id):
            ows.jobs.request_control(job.id, Control.PAUSE, actor=actor)
            return ows.jobs.get(job.id).state

    current = await run_in_threadpool(request)
    live = host.live_workflow_ids_for(ows.id, job.id)
    if current == JobState.WAITING_INPUT or (current == JobState.RUNNING and not live):
        # Blocked on an answer (or nothing executes it): stop the run now; resume starts a new one.
        await _stop_live_runs(host, ows, job.id)
        await run_in_threadpool(set_state_if_changed, host, ows, job.id, JobState.PAUSED, reason="user")
    # running / pending: cooperative, the next ctx.checkpoint() raises JobPaused


async def _cancel(host: JobHost, ows: Any, job: JobInfo, actor: Actor) -> None:
    if job.state in TERMINAL_STATES:
        raise _refuse("the job has already ended", job, "cancel")

    def request() -> JobState:
        with host.job_lock(ows.id, job.id):
            ows.jobs.request_control(job.id, Control.CANCEL, actor=actor)
            return ows.jobs.get(job.id).state

    current = await run_in_threadpool(request)
    if current in (JobState.RUNNING, JobState.PENDING) and host.live_workflow_ids_for(ows.id, job.id):
        return  # cooperative: the next ctx.checkpoint() raises JobCancelled
    await _stop_live_runs(host, ows, job.id)
    OrphanRegistry(host.home).remove(ows.id, job.id)

    def finish() -> None:
        set_state_if_changed(host, ows, job.id, JobState.CANCELLED, reason="user")
        try:
            ows.questions.cancel_open("job cancelled", SYSTEM_ACTOR, job_id=job.id)
        except Exception as exc:
            log.warning("cannot release the questions of job %s: %s", job.id, redact(str(exc))[:200])

    await run_in_threadpool(finish)


async def _resume(host: JobHost, ows: Any, job: JobInfo, actor: Actor) -> None:
    if await run_in_threadpool(OrphanRegistry(host.home).get, ows.id, job.id) is not None:
        await decide_orphan(host.state, ows.id, job.id, "resume")
        return
    control = await run_in_threadpool(ows.jobs.control_of, job.id)
    if job.state in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
        if control == Control.PAUSE:  # withdraw a pause that was not honoured yet
            await run_in_threadpool(lambda: ows.jobs.request_control(job.id, Control.RUN, actor=actor))
            return
        raise _refuse("the job is already running", job, "run")
    if job.state != JobState.PAUSED:
        raise _refuse("only a paused job can be resumed", job, "run")
    if await _live_runs(ows.id, job.id):
        raise _refuse("the job is still stopping; try again in a moment", job, "run")
    async with host.start_lock(ows.id):
        # ``run`` bumps the job's ``resumes`` counter: the new run's idempotency keys differ from the
        # previous attempt's, while its pipeline continues from the persisted state.
        await run_in_threadpool(lambda: ows.jobs.request_control(job.id, Control.RUN, actor=actor))
        # running right away (clients see the resume take effect); the new run continues from here
        await run_in_threadpool(mark_running, host, ows, job.id, only_from=frozenset({JobState.PAUSED}))
        run = await _next_run(ows.id, job.id)
        try:
            await _launch_run(host, ows, job, run)
        except Exception:
            log.exception("cannot start run %d of job %s", run, job.id)
            await run_in_threadpool(
                set_state_if_changed, host, ows, job.id, JobState.PAUSED, reason="start_failed"
            )
            raise


# --- orphans --------------------------------------------------------------------------------------


def list_orphans(state: Any) -> list[OrphanEntry]:
    return OrphanRegistry(Path(state.settings.home)).list()


async def decide_orphan(state: Any, workspace_id: str, job_id: str, decision: str) -> OrphanEntry:
    """Record the user's decision for an orphaned job and wake its waiting execution.

    ``resume`` requires the workspace to be reachable again (``jobs.workspace_unreachable`` 409)."""
    host = require_host()
    registry = OrphanRegistry(host.home)
    entry = registry.get(workspace_id, job_id)
    if entry is None:
        raise OrphanNotFound(
            "no orphaned job with this id", details={"workspace_id": workspace_id, "job_id": job_id}
        )
    if decision not in ("resume", "abandon"):
        raise InvalidJobTransition("decision must be resume or abandon", details={"decision": decision})
    if decision == "resume":
        ows = await run_in_threadpool(try_open_workspace, host, workspace_id, entry.workspace_path)
        if ows is None:
            raise WorkspaceUnreachable(
                "the workspace folder is still not reachable",
                details={"workspace_id": workspace_id, "path": entry.workspace_path},
            )
    updated = registry.decide(workspace_id, job_id, decision)  # type: ignore[arg-type]
    host.signal_orphan(workspace_id, job_id)
    live = await _live_runs(workspace_id, job_id)
    if not live and decision == "abandon":
        # No execution is waiting (e.g. it was cancelled): settle when the workspace is reachable.
        ows = await run_in_threadpool(try_open_workspace, host, workspace_id, entry.workspace_path)
        if ows is not None:
            await run_in_threadpool(_settle_abandoned, host, ows, job_id)
    assert updated is not None
    return updated


def _settle_abandoned(host: JobHost, ows: Any, job_id: str) -> None:
    from orange_server.jobs.workflows import _settle_orphan

    _settle_orphan(host, ows, job_id, "abandon")


# --- reconcile ------------------------------------------------------------------------------------


async def reconcile_jobs(host: JobHost) -> None:
    """Startup reconciliation (background task; failures are logged, never raised).

    Workspaces whose latest job runs ended abnormally (error, cancelled, too many recoveries), are
    pending under another workflow version, or have orphan entries are opened and reconciled with
    :func:`reconcile_workspace`; every other workspace is reconciled lazily on its first job listing.
    """
    await asyncio.sleep(0)  # let the lifespan finish first
    try:
        workflows = await DBOS.list_workflows_async(
            name=list(WORKFLOW_NAMES.values()), load_input=True, load_output=True
        )
    except Exception as exc:
        log.warning("job reconciliation skipped: %s", redact(str(exc))[:200])
        return
    latest: dict[tuple[str, str], Any] = {}
    paths: dict[str, str] = {}
    for wf in workflows:
        parsed = parse_workflow_id(wf.workflow_id)
        if parsed is None:
            continue
        ws_id, job_id, run = parsed
        key = (ws_id, job_id)
        prev = latest.get(key)
        if prev is None or parse_workflow_id(prev.workflow_id)[2] < run:  # type: ignore[index]
            latest[key] = wf
        inputs = getattr(wf, "input", None)
        with contextlib.suppress(Exception):
            paths.setdefault(ws_id, str(inputs["args"][1]))  # type: ignore[index]
    # A run that returned (SUCCESS) wrote its final job state before returning, and live runs of this
    # version are being recovered by DBOS: only workspaces with other runs (or orphans) need a look.
    attention = {
        ws_id
        for (ws_id, _), wf in latest.items()
        if str(wf.status) != "SUCCESS"
        and not (str(wf.status) in _LIVE and wf.app_version == ORANGE_WF_VERSION)
    }
    for entry in OrphanRegistry(host.home).list():
        paths.setdefault(entry.workspace_id, entry.workspace_path)
        attention.add(entry.workspace_id)
    for ws_id, path in paths.items():
        if host.shutting_down:
            return
        if ws_id not in attention:
            continue
        try:
            ows = await run_in_threadpool(try_open_workspace, host, ws_id, path)
            if ows is not None:
                runs = {job: wf for (w, job), wf in latest.items() if w == ws_id}
                await reconcile_workspace(host, ows, runs)
        except Exception as exc:
            log.warning("job reconciliation of %s failed: %s", ws_id, redact(str(exc))[:200])


async def reconcile_workspace(host: JobHost, ows: Any, runs: dict[str, Any] | None = None) -> None:
    """Fix the job states of one workspace against DBOS (once per server start per workspace).

    * latest run ``ERROR`` / ``MAX_RECOVERY_ATTEMPTS_EXCEEDED`` -> failed;
    * latest run ``CANCELLED`` -> paused if a pause was requested, else cancelled;
    * latest run ``SUCCESS`` -> the state the run reported;
    * latest run ``PENDING`` but from another workflow version (never recovered) -> the run is
      cancelled and the job paused (reason ``upgrade``; resume starts a new run);
    * no run at all for an active job -> failed (reason ``lost``);
    * orphan entries of this workspace whose decision is ``abandon`` -> cancelled.
    """
    if ows.id in host.reconciled:
        return
    host.reconciled.add(ows.id)
    registry = OrphanRegistry(host.home)
    for entry in registry.for_workspace(ows.id):
        if entry.decision == "abandon" and not await _live_runs(ows.id, entry.job_id):
            await run_in_threadpool(_settle_abandoned, host, ows, entry.job_id)
    jobs = await run_in_threadpool(ows.jobs.list)
    for job in jobs:
        if job.state in TERMINAL_STATES or (ows.id, job.id) in host.starting:
            continue
        wf = (runs or {}).get(job.id)
        if wf is None:
            found = await DBOS.list_workflows_async(
                workflow_id_prefix=workflow_prefix(ows.id, job.id), load_input=False, load_output=True
            )
            found = [w for w in found if parse_workflow_id(w.workflow_id)]
            wf = max(found, key=lambda w: parse_workflow_id(w.workflow_id)[2], default=None)  # type: ignore[index]
        await _reconcile_job(host, ows, job, wf)


async def _reconcile_job(host: JobHost, ows: Any, job: JobInfo, wf: Any) -> None:
    if wf is None:
        if job.state in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
            await run_in_threadpool(
                set_state_if_changed, host, ows, job.id, JobState.FAILED, reason="lost", error="jobs.lost"
            )
        return
    status = str(wf.status)
    if status in _LIVE:
        if wf.app_version and wf.app_version != ORANGE_WF_VERSION:
            log.warning(
                "job %s: workflow %s is from version %s; pausing it", job.id, wf.workflow_id, wf.app_version
            )
            with contextlib.suppress(Exception):
                await DBOS.cancel_workflow_async(wf.workflow_id)
            await run_in_threadpool(
                set_state_if_changed, host, ows, job.id, JobState.PAUSED, reason="upgrade"
            )
        return
    if job.state == JobState.PAUSED:
        return
    if status in ("ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"):
        await run_in_threadpool(
            set_state_if_changed,
            host,
            ows,
            job.id,
            JobState.FAILED,
            reason="error",
            error=f"jobs.workflow_{status.lower()}",
        )
    elif status == "CANCELLED":
        control = await run_in_threadpool(ows.jobs.control_of, job.id)
        target = JobState.PAUSED if control == Control.PAUSE else JobState.CANCELLED
        await run_in_threadpool(set_state_if_changed, host, ows, job.id, target, reason="user")
    elif status == "SUCCESS":
        output = wf.output if isinstance(wf.output, dict) else {}
        try:
            target = JobState(output.get("state") or JobState.COMPLETED.value)
        except ValueError:
            target = JobState.COMPLETED
        await run_in_threadpool(set_state_if_changed, host, ows, job.id, target, reason=output.get("reason"))
