"""Starting, controlling and reconciling durable jobs (plan §5.5 run mode, D5; ARCHITECTURE.md §6).

Lifecycle (:func:`jobs_lifespan`, entered by ``create_app``'s lifespan when jobs are enabled):

1. install the :class:`~orange_server.jobs.host.JobHost` (workflows reach the server state through
   it), set ``app_state.on_answer`` and launch DBOS **from the serving event loop**; DBOS then
   recovers the ``PENDING`` workflows of this executor and version on that loop by itself;
2. reconcile in the background: job states for workflows that ended (or can never resume, e.g. an
   older workflow version) while the server was down, and orphan decisions;
3. every time a workspace is opened (by a route or by a recovered workflow): answers already given
   to questions of its waiting jobs are delivered again (an answer committed just before a crash may
   never have been sent; delivery is idempotent per workflow), and orphaned jobs of the workspace
   are told to look at their folder again;
4. hourly inbox reminders (:mod:`.reminders`) and a desktop notification when a question is created
   (:mod:`.question_notify`, both gated by the ``reminders`` flag and ``[notifications] os``);
5. on exit: cancel the live executions (they stay ``PENDING`` and are recovered next time), stop
   keep-awake helpers, ``DBOS.destroy()``.

Jobs and workflow runs: a job (``J0003``, ``JobService``) has one or more DBOS workflow runs with ids
``<workspace_id>:<job_id>:<n>``. A pause during execution is cooperative (``ctx.checkpoint()`` raises
``JobPaused``); a pause/cancel while the job waits for a slot, an answer or, orphaned, for the user's
decision - stops the run at once. ``resume`` starts run ``n+1``, which continues from the persisted
workspace state (the pipelines are written to pick up where the event log says they are); resuming
an orphaned job whose execution still waits for the decision lets that execution continue instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dbos import DBOS, SetWorkflowID
from orange_core.clock import format_ts, utcnow
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.explore.jobs import InvalidJobTransition, JobNotFound, JobView
from orange_core.jobs import Control, JobInfo, JobKind, JobState
from orange_core.secrets import redact
from starlette.concurrency import run_in_threadpool

from orange_server.jobs import dbos_setup
from orange_server.jobs.dbos_setup import ORANGE_WF_VERSION
from orange_server.jobs.errors import (
    BudgetStillExhausted,
    JobsUnavailable,
    OrphanNotFound,
    WorkspaceUnreachable,
)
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
from orange_server.jobs.receipts import record_receipt
from orange_server.jobs.workflows import (
    WORKFLOW_NAMES,
    WORKFLOWS,
    job_kind_enum,
    mark_running,
    normalize_params,
    restore_from_orphan,
    set_state_if_changed,
    settle_orphan,
    try_open_workspace,
)

__all__ = [
    "REASON_LOST",
    "REASON_START_FAILED",
    "REASON_SUPERSEDED",
    "REASON_UPGRADED",
    "abandon_workspace_jobs",
    "check_job_models",
    "control_job",
    "decide_orphan",
    "deliver_answer",
    "jobs_lifespan",
    "list_orphans",
    "reconcile_jobs",
    "reconcile_workspace",
    "redeliver_answers",
    "start_job",
]

log = logging.getLogger(__name__)

_LIVE = ["PENDING", "ENQUEUED"]

# Job ``reason`` values written here: stable error codes (``errors.<code>`` messages).
REASON_LOST = "jobs.lost"
REASON_START_FAILED = "jobs.start_failed"
REASON_UPGRADED = "jobs.upgraded"
REASON_SUPERSEDED = "jobs.analysis_superseded"
_REASON_WORKFLOW = {
    "ERROR": "jobs.workflow_error",
    "MAX_RECOVERY_ATTEMPTS_EXCEEDED": "jobs.workflow_max_recovery_attempts_exceeded",
}
#: States whose jobs may have a workflow blocked on an answer (answers are re-delivered to them).
_WAITING_STATES = frozenset({JobState.WAITING_INPUT, JobState.ORPHANED})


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

    from orange_server.jobs.question_notify import QuestionNotifier

    notifier = QuestionNotifier(app_state) if reminders else None

    def on_open(ows: Any) -> None:
        host.watch_workspace(ows.workspace)
        if notifier is not None:
            notifier.watch(ows)
        _workspace_opened(host, ows)

    manager = app_state.workspaces
    if hasattr(manager, "host_active_jobs"):
        manager.host_active_jobs = host.maintenance_jobs  # maintenance waits for jobs being started
    if hasattr(manager, "host_live_jobs"):
        manager.host_live_jobs = lambda ws_id: _live_jobs_sync(host, ws_id)
    if hasattr(manager, "host_abandon_jobs"):
        manager.host_abandon_jobs = lambda ws_id, cancel_jobs=False: _abandon_jobs_sync(
            host, ws_id, cancel_jobs=cancel_jobs
        )
    close_hooks = getattr(manager, "on_close", None)

    def on_close(ows: Any) -> None:
        host.reconciled.discard(ows.id)
        host.unwatch_workspace(ows.workspace)
        if notifier is not None:
            notifier.unwatch(ows)

    if isinstance(hooks, list):
        hooks.append(on_open)
    if isinstance(close_hooks, list):
        close_hooks.append(on_close)
    for ows in _opened(app_state):
        host.watch_workspace(ows.workspace)
    extras = getattr(app_state, "extras", None) or {}
    polling = float(extras.get("dbos_polling_interval_s") or dbos_setup.DEFAULT_POLLING_INTERVAL_S)
    try:
        dbos_setup.launch(home=Path(settings.home), polling_interval_s=polling)
    except BaseException:
        _unhook(hooks, on_open)
        _unhook(close_hooks, on_close)
        _no_host_jobs(manager)
        if notifier is not None:
            notifier.stop()
        uninstall_host(host)
        app_state.on_answer = _noop_answer
        raise
    for ows in _opened(app_state):
        _workspace_opened(host, ows)
        if notifier is not None:
            notifier.watch(ows)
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
        _unhook(close_hooks, on_close)
        _no_host_jobs(manager)
        host.unwatch_all()
        if notifier is not None:
            notifier.stop()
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


def _no_host_jobs(manager: Any) -> None:
    if hasattr(manager, "host_active_jobs"):
        manager.host_active_jobs = lambda _ws: []
    if hasattr(manager, "host_live_jobs"):
        manager.host_live_jobs = lambda _ws: []
    if hasattr(manager, "host_abandon_jobs"):
        manager.host_abandon_jobs = lambda _ws, _cancel=False: []


def _live_jobs_sync(host: JobHost, ws_id: str) -> list[str]:
    """Sync bridge called from :meth:`WorkspaceManager.unregister` on a worker thread."""
    if host.shutting_down or not dbos_setup.is_launched():
        raise JobsUnavailable("durable jobs are not running in this server")
    return asyncio.run_coroutine_threadsafe(_live_workspace_jobs(host, ws_id), host.loop).result(
        timeout=30.0
    )


async def _live_workspace_jobs(host: JobHost, ws_id: str) -> list[str]:
    """Job ids of live DBOS runs of ``ws_id`` matching :data:`ORANGE_WF_VERSION`."""
    live = await DBOS.list_workflows_async(
        workflow_id_prefix=f"{ws_id}:", status=_LIVE, load_input=False, load_output=False
    )
    jobs: set[str] = set()
    for wf in live:
        if wf.app_version != ORANGE_WF_VERSION:
            continue
        if parsed := parse_workflow_id(wf.workflow_id):
            jobs.add(parsed[1])
    return sorted(jobs)


def _abandon_jobs_sync(host: JobHost, ws_id: str, *, cancel_jobs: bool = False) -> list[str]:
    """Sync bridge called from :meth:`WorkspaceManager.unregister` on a worker thread."""
    if host.shutting_down or not dbos_setup.is_launched():
        raise JobsUnavailable("durable jobs are not running in this server")
    return asyncio.run_coroutine_threadsafe(
        abandon_workspace_jobs(host, ws_id, cancel_jobs=cancel_jobs), host.loop
    ).result(timeout=30.0)


async def abandon_workspace_jobs(host: JobHost, ws_id: str, *, cancel_jobs: bool = False) -> list[str]:
    """End the jobs of a workspace whose folder is missing, as "abandon" does for an orphaned job, and
    return their ids. Nothing is read or written in the folder: the decision is recorded in the orphan
    registry, the live runs are stopped, and opening the folder again settles the jobs (cancelled, open
    questions released). If there are unfinished jobs and ``cancel_jobs`` is false, raises
    ``workspace.remove_would_cancel_jobs`` before recording or stopping anything."""
    from orange_core.workspace import list_registered_workspaces

    from orange_server.workspaces import WorkspaceRemoveJobsActive, WorkspaceRemoveWouldCancelJobs

    registry = OrphanRegistry(host.home)
    kinds = {name: kind for kind, name in WORKFLOW_NAMES.items()}
    async with host.start_lock(ws_id):
        live = await DBOS.list_workflows_async(
            workflow_id_prefix=f"{ws_id}:", status=_LIVE, load_input=False, load_output=False
        )
        runs: dict[str, list[Any]] = {}
        for wf in live:
            if parsed := parse_workflow_id(wf.workflow_id):
                runs.setdefault(parsed[1], []).append(wf)
        known = {e.job_id: e for e in registry.for_workspace(ws_id)}
        ended = sorted(set(runs) | {job_id for job_id, e in known.items() if e.decision is None})
        if ended and not cancel_jobs:
            ids = ", ".join(ended)
            raise WorkspaceRemoveWouldCancelJobs(
                f"the folder cannot be reached now, so removing would cancel unfinished jobs ({ids}); nothing was removed",
                details={"jobs": ended, "ids": ids},
            )
        path = next((w.path for w in list_registered_workspaces() if w.id == ws_id), "")
        for job_id in ended:
            if job_id not in known:
                wf = max(runs[job_id], key=lambda w: parse_workflow_id(w.workflow_id)[2])  # type: ignore[index]
                registry.mark(
                    workspace_id=ws_id,
                    job_id=job_id,
                    workspace_path=path,
                    workflow_id=wf.workflow_id,
                    kind=kinds[wf.name],
                )
            registry.decide(ws_id, job_id, "abandon")
            for wf in runs.get(job_id, []):
                await host.stop_workflow(wf.workflow_id)
            host.signal_orphan(ws_id, job_id)
            if await _live_runs(ws_id, job_id):
                raise WorkspaceRemoveJobsActive(
                    f"could not stop the running jobs ({job_id})",
                    details={"jobs": [job_id], "ids": job_id},
                )
        host.reconciled.discard(ws_id)
    return ended


def _spawn(host: JobHost, coro: Any, name: str) -> None:
    task = asyncio.get_running_loop().create_task(coro, name=f"orange-jobs-{name}")
    host.background.add(task)
    task.add_done_callback(host.background.discard)


def _workspace_opened(host: JobHost, ows: Any) -> None:
    """A workspace was opened (any thread, possibly inside a workflow's gate): wake its orphaned
    jobs (their folder is reachable now), settle abandoned ones and re-deliver answers to its
    waiting jobs (in the background)."""
    if host.shutting_down:
        return
    try:
        for entry in OrphanRegistry(host.home).for_workspace(ows.id):
            host.signal_orphan(ows.id, entry.job_id)
    except Exception as exc:
        log.warning("cannot read the orphaned jobs of %s: %s", ows.id, redact(str(exc))[:200])
    host.submit(_after_open(host, ows))


async def _after_open(host: JobHost, ows: Any) -> None:
    try:
        await _settle_abandoned(host, ows)
    except Exception as exc:
        log.warning("cannot settle the abandoned jobs of %s: %s", ows.id, redact(str(exc))[:200])
    await redeliver_answers(host, ows)


def deliver_answer(workspace: Any, question: Any) -> None:
    """Module-level form of ``AppState.on_answer`` (no-op when jobs are not running)."""
    host = get_host()
    if host is not None:
        host.deliver_answer(workspace, question)


async def redeliver_answers(host: JobHost, ows: Any, job_ids: list[str] | None = None) -> int:
    """Send the answers of answered questions again to the waiting jobs of ``ows`` (all jobs in
    ``waiting_input`` / ``orphaned``, or ``job_ids``); returns the number of messages sent.

    The answer route commits first and sends the DBOS message afterwards; a crash (or shutdown) in
    between leaves a recovered workflow waiting for a message that never comes. Re-sending is safe:
    the idempotency key ``answer:<qid>`` is scoped per destination workflow."""
    if host.shutting_down or not dbos_setup.is_launched():
        return 0

    def collect() -> list[tuple[Any, list[str]]]:
        from orange_core.questions import QuestionStatus

        wanted = job_ids
        if wanted is None:
            wanted = [j.id for j in ows.jobs.list() if j.state in _WAITING_STATES]
        out: list[tuple[Any, list[str]]] = []
        for job_id in wanted:
            for q in ows.questions.list(QuestionStatus.ANSWERED, job_id=job_id):
                answer = q.to_job_answer()
                if answer is not None:
                    out.append((answer, [job_id]))
        return out

    try:
        pending = await run_in_threadpool(collect)
    except Exception as exc:
        log.warning("cannot collect the answers of %s: %s", ows.id, redact(str(exc))[:200])
        return 0
    sent = 0
    for answer, targets in pending:
        sent += await host.deliver_answer_async(ows.id, answer, targets)
    return sent


# --- start ----------------------------------------------------------------------------------------


async def _live_runs(workspace_id: str, job_id: str) -> list[Any]:
    return await DBOS.list_workflows_async(
        workflow_id_prefix=workflow_prefix(workspace_id, job_id),
        status=_LIVE,
        load_input=False,
        load_output=False,
    )


async def _next_run(workspace_id: str, job_id: str) -> int:
    """Run numbers belong to the Orange home. A restored folder can reuse a job number."""
    runs = await DBOS.list_workflows_async(
        workflow_id_prefix=workflow_prefix(workspace_id, job_id), load_input=False, load_output=False
    )
    numbers = [parsed[2] for wf in runs if (parsed := parse_workflow_id(wf.workflow_id))]
    return max(numbers, default=0) + 1


async def _launch_run(host: JobHost, ows: Any, job: JobInfo, run: int) -> str:
    wf_id = workflow_id_for(ows.id, job.id, run)
    params_json = json.dumps(job.params or {}, sort_keys=True)
    # The workflow checks the orphan registry before it runs. A decision left under this
    # job number belongs to an earlier run, never to the one we are about to launch.
    await run_in_threadpool(OrphanRegistry(host.home).remove, ows.id, job.id)
    with SetWorkflowID(wf_id):
        await DBOS.start_workflow_async(
            WORKFLOWS[job.kind.value], ows.id, str(ows.workspace.root), job.id, params_json
        )
    await run_in_threadpool(ows.jobs.attach_workflow, job.id, wf_id)
    return wf_id


async def start_job(
    state: Any,
    ows: Any,
    kind: str,
    params: dict[str, Any] | None = None,
    *,
    actor: Actor | None = None,
    delegation: Mapping[str, Any] | None = None,
) -> JobInfo:
    """Create job ``kind`` in ``ows`` and start its durable workflow.

    An exploration analyses the direction itself (its direction gate), so starting one stops the
    background ``analyze`` jobs that are still active (``cancelled``, reason ``jobs.analysis_superseded``):
    two concurrent analyses of one text would ask the user the same clarification questions twice.

    Raises ``jobs.invalid_kind`` / ``jobs.invalid_params`` (422), ``job.already_running`` (409, from
    ``JobService.create``: a second exploration while one is active - orphaned ones included, they
    continue when resumed), ``jobs.unavailable`` (503) when DBOS is not running. Task-level models
    (``params.models``) that the routing refuses - a remote model in a local-only project, a judge
    panel that is too small or single-family, a reviewer of the writer's family - are refused with
    that routing error (422) before a job exists.

    ``delegation`` is the delegation-ledger entry recorded with the job (``{via: user|chat|
    auto_verify|auto_assess|answer|api, conversation_id?, question_id?, parent_job_id?}``; default ``via`` from
    the actor, :func:`orange_core.explore.jobs.delegation_entry`)."""
    host = require_host()
    job_kind = job_kind_enum(kind)
    clean = normalize_params(kind, params)
    if clean.get("models"):
        await run_in_threadpool(check_job_models, state, ows, clean["models"])
    if job_kind in (JobKind.EXPLORE, JobKind.SCAN):
        await run_in_threadpool(_require_direction, ows)
    if job_kind is JobKind.VERIFY and clean.get("revise"):
        await run_in_threadpool(_check_revisable, ows, clean["point_ids"])
    if job_kind is JobKind.WRITE:
        # an unknown, cancelled or archived paper, a venue that prohibits AI-generated text or an
        # unknown section is refused before a job exists (404 / 409 / 422)
        await run_in_threadpool(lambda: ows.papers.check_writable(clean["paper_id"], clean.get("sections")))
    if job_kind is JobKind.REVIEW:
        # an unknown paper, or one that cannot be reviewed now (no sections yet, submittable, cancelled,
        # archived), is refused before a job exists (404 / 409)
        await run_in_threadpool(lambda: ows.papers.check_reviewable(clean["paper_id"]))
        # an incomplete review panel (no panel, one family, no area chair, a writer's family, no price)
        # is refused before a job exists (422)
        await run_in_threadpool(_check_review_panel, state, ows, clean)
    if job_kind is JobKind.CITE_SUPPORT:
        # an unknown, cancelled or archived paper, or a linked cite-support/ folder, is refused before
        # a job exists (404 / 409 / 422)
        await run_in_threadpool(lambda: ows.papers.check_cite_support(clean["paper_id"]))
        await run_in_threadpool(_check_cite_support_models, state, ows, clean)
    if job_kind is JobKind.ASSESS and (delegation or {}).get("via") != "auto_assess":
        # an automatic assessment has nobody to answer: its job is created and shows why it failed
        await run_in_threadpool(_check_assess_models, state, ows, clean)
    actor = actor or Actor.user("api")
    host.watch_workspace(ows.workspace)
    async with host.start_lock(ows.id):
        job = await run_in_threadpool(
            lambda: ows.jobs.create(job_kind, clean, actor=actor, delegation=delegation)
        )
        key = (ows.id, job.id)
        host.set_starting(key, True)
        try:
            if job_kind is JobKind.EXPLORE:
                await _supersede_analyses(host, ows)
            run = await _next_run(ows.id, job.id)
            await _launch_run(host, ows, job, run)
        except Exception as exc:
            log.exception("cannot start the workflow of job %s", job.id)
            await run_in_threadpool(
                set_state_if_changed,
                host,
                ows,
                job.id,
                JobState.FAILED,
                reason=REASON_START_FAILED,
                error=_short(exc),
            )
            await run_in_threadpool(record_receipt, host, ows, job.id)
            raise
        finally:
            host.set_starting(key, False)
    return await run_in_threadpool(ows.jobs.get, job.id)


def check_job_models(state: Any, ows: Any, models: dict[str, Any]) -> None:
    """Route the task-level ``models`` of a job against the app / project configuration (raises the
    routing errors, 422; see :func:`orange_core.models.routing.check_task_models`)."""
    from orange_core.models.routing import check_task_models

    check_task_models(models, app=state.app_config, project=ows.workspace.config)


def _check_review_panel(state: Any, ows: Any, params: Mapping[str, Any]) -> None:
    """:func:`orange_core.papers.reviewing.check_review_panel` with the services the job will run with,
    built only when the panel is on."""
    on = params.get("panel")
    if on is None:
        on = ows.papers.read_toml(params["paper_id"], sync=False).review.panel
    if not on:
        return
    from orange_core.papers.reviewing import check_review_panel

    from orange_server.jobs.runtime_select import job_services

    services = job_services(state, ows).for_task(params.get("models"))
    check_review_panel(services, params["paper_id"], True)


def _check_cite_support_models(state: Any, ows: Any, params: Mapping[str, Any]) -> None:
    """Refuse a cite-support job whose planned calls cannot route (e.g. ``local_models_only``)
    before a job exists; a run that needs no model call (everything cached) still runs."""
    from orange_core.papers import cite_support as cs
    from orange_core.papers.errors import PaperSourceUnreadable

    from orange_server.jobs.runtime_select import job_services

    services = job_services(state, ows).for_task(params.get("models"))
    prompt_ref = services.prompts.get(cs.PROMPT_ID).ref
    try:
        plan = cs.plan_support(
            ows.papers,
            params["paper_id"],
            prompt_ref,
            refresh=bool(params.get("refresh")),
            vector_search=cs.can_search_by_vector(services.kb),
        )
    except PaperSourceUnreadable:
        return
    if int(plan.estimate.get("calls") or 0) > 0:
        services.require_priced_role("citation_reviewer")


def _check_assess_models(state: Any, ows: Any, params: Mapping[str, Any]) -> None:
    """Refuse an assess job whose ``venue_assessor`` role cannot route (e.g. ``local_models_only``)
    before a job exists."""
    from orange_server.jobs.runtime_select import job_services

    services = job_services(state, ows).for_task(params.get("models"))
    services.require_priced_role("venue_assessor")


def _check_revisable(ows: Any, point_ids: Sequence[str]) -> None:
    """Validate every point of a ``verify`` job with ``revise=True`` before any job exists."""
    for pid in dict.fromkeys(point_ids):
        ows.points.check_revisable(pid, allow_queued=True)


def _require_direction(ows: Any) -> None:
    """An exploration or a domain scan without a direction text would only fail at once: refuse it
    (422 ``direction.empty``) instead of creating a failed job."""
    from orange_core.explore.direction import DirectionEmpty

    direction = getattr(ows, "direction", None)
    if direction is None:
        return
    if not (direction.read_text() or "").strip():
        raise DirectionEmpty("there is no research direction yet", details={"field": "direction"})


async def _supersede_analyses(host: JobHost, ows: Any) -> list[str]:
    """Stop the active ``analyze`` jobs of ``ows`` (an exploration starts and analyses the direction
    itself). An analysis already recorded stays; its clarification questions stay open (they belong
    to the direction, and the exploration waits for their answers). Returns the stopped job ids."""
    active = await run_in_threadpool(lambda: ows.jobs.running(JobKind.ANALYZE))
    stopped: list[str] = []
    for job in active:
        await _stop_live_runs(host, ows, job.id)

        def finish(job_id: str = job.id) -> bool:
            with host.job_lock(ows.id, job_id):
                if ows.jobs.get(job_id).state in TERMINAL_STATES:
                    return False  # it finished meanwhile
                return set_state_if_changed(host, ows, job_id, JobState.CANCELLED, reason=REASON_SUPERSEDED)

        if await run_in_threadpool(finish):
            await run_in_threadpool(record_receipt, host, ows, job.id)
            stopped.append(job.id)
    return stopped


def _short(exc: BaseException) -> str:
    if isinstance(exc, OrangeError):
        return f"{exc.code}: {redact(exc.message)[:200]}"
    return f"internal: {type(exc).__name__}"


# --- control --------------------------------------------------------------------------------------


async def control_job(
    state: Any, ows: Any, job_id: str, action: str, *, actor: Actor | None = None
) -> JobInfo:
    """``pause`` | ``resume`` | ``cancel`` a job (see the module docstring); returns the job.

    Orphaned jobs (an entry in ``jobs_orphaned.json``; the route resolved the workspace, so its
    folder is reachable again): ``cancel`` stops the waiting execution and cancels the job;
    ``pause`` stops it and pauses the job (refused once the job shows ``orphaned``: resume or cancel
    it); ``resume`` lets the waiting execution continue the recorded run, or starts a new run when
    nothing waits any more.

    Refusals raise ``job.invalid_transition`` (409); an unknown job ``job.not_found`` (404)."""
    host = require_host()
    actor = actor or Actor.user("api")
    job = await run_in_threadpool(ows.jobs.get, job_id)
    orphan = await run_in_threadpool(OrphanRegistry(host.home).get, ows.id, job_id)
    if orphan is not None and not await _orphan_matches(job, orphan):
        orphan = None
    if action == "pause":
        await _pause(host, ows, job, actor, orphan)
    elif action == "cancel":
        await _cancel(host, ows, job, actor, orphan)
    elif action == "resume":
        await _resume(host, ows, job, actor, orphan)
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


def _report_stopped(ows: Any, job_id: str, state: JobState, reason: str) -> None:
    """What the pipeline's own handler would write before its state change, for a run the server
    stopped: the report and the final ``job.progress`` (cancel), the ``paused`` progress (pause).
    Called before the job's state is written (ARCHITECTURE.md §6); never raises."""
    outcome = "cancelled" if state == JobState.CANCELLED else "paused"
    try:
        from orange_core.explore.pipelines import report_stopped_job

        report_stopped_job(ows.services, job_id, outcome=outcome, reason=reason)
    except Exception as exc:
        log.warning("cannot write the report of %s job %s: %s", outcome, job_id, redact(str(exc))[:200])


def _finish_stopped(host: JobHost, ows: Any, job_id: str, state: JobState, reason: str) -> None:
    """After the runs were stopped: drop a stale orphan entry, write the report and the final
    progress of the stop, then the job's state — in this order, under the job lock, so a client that
    sees the new state also sees its progress and report (ARCHITECTURE.md §6)."""
    with host.job_lock(ows.id, job_id):
        OrphanRegistry(host.home).remove(ows.id, job_id)
        if ows.jobs.get(job_id).state != state:  # a paused job cancelled at once was reported already
            _report_stopped(ows, job_id, state, reason)
        set_state_if_changed(host, ows, job_id, state, reason=reason)
    if state == JobState.CANCELLED:
        try:
            ows.questions.cancel_open("job cancelled", SYSTEM_ACTOR, job_id=job_id)
        except Exception as exc:
            log.warning("cannot release the questions of job %s: %s", job_id, redact(str(exc))[:200])
    record_receipt(host, ows, job_id)  # a cancelled job's verification receipt (no-op unless terminal)


_PAUSABLE = frozenset({JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT})
#: States a cancel request ends at once (``JobService.request_control``).
_CANCELLED_AT_ONCE = frozenset({JobState.PENDING, JobState.PAUSED, JobState.ORPHANED})


async def _pause(host: JobHost, ows: Any, job: JobInfo, actor: Actor, orphan: OrphanEntry | None) -> None:
    if job.state not in _PAUSABLE:
        raise _refuse("only a running job can be paused", job, "pause")

    def request() -> JobState:
        # under the job lock: an orphaned job's execution either shows it as orphaned first (then
        # the pause is refused: resume or cancel it) or sees this request and leaves the state alone
        with host.job_lock(ows.id, job.id):
            current = ows.jobs.get(job.id)
            if current.state not in _PAUSABLE:
                raise _refuse("only a running job can be paused", current, "pause")
            ows.jobs.request_control(job.id, Control.PAUSE, actor=actor)
            return ows.jobs.get(job.id).state

    queued = host.capacity.is_queued(ows.id, job.id)
    current = await run_in_threadpool(request)
    queued = queued or host.capacity.is_queued(ows.id, job.id)
    host.capacity.wake()
    live = host.live_workflow_ids_for(ows.id, job.id)
    if (
        queued
        or orphan is not None
        or current == JobState.WAITING_INPUT
        or (current == JobState.RUNNING and not live)
    ):
        # Waiting for a [jobs] max_running slot (whatever its state shows: a resumed job, or one
        # continuing after an answer, is already running), blocked on an answer or on the orphan
        # decision, or nothing executes it: stop the run now; resume starts a new one.
        await _stop_live_runs(host, ows, job.id)
        await run_in_threadpool(_finish_stopped, host, ows, job.id, JobState.PAUSED, "user")
    # An executing pipeline observes the request at its next durable checkpoint.


async def _cancel(host: JobHost, ows: Any, job: JobInfo, actor: Actor, orphan: OrphanEntry | None) -> None:
    if job.state in TERMINAL_STATES:
        raise _refuse("the job has already ended", job, "cancel")

    def request() -> JobState:
        with host.job_lock(ows.id, job.id):
            if ows.jobs.get(job.id).state in _CANCELLED_AT_ONCE:
                # the request cancels it right away (nothing runs to honour it): report first
                _report_stopped(ows, job.id, JobState.CANCELLED, "user")
            ows.jobs.request_control(job.id, Control.CANCEL, actor=actor)
            return ows.jobs.get(job.id).state

    queued = host.capacity.is_queued(ows.id, job.id)
    current = await run_in_threadpool(request)
    queued = queued or host.capacity.is_queued(ows.id, job.id)
    host.capacity.wake()
    cooperative = current in (JobState.RUNNING, JobState.PENDING) and host.live_workflow_ids_for(
        ows.id, job.id
    )
    if cooperative and orphan is None and not queued:
        return  # the next ctx.checkpoint() raises JobCancelled
    # queued for a slot, waiting for an answer / for the orphan decision, paused, or nothing executes
    # it: stop now
    await _stop_live_runs(host, ows, job.id)
    await run_in_threadpool(_finish_stopped, host, ows, job.id, JobState.CANCELLED, "user")


async def _resume(host: JobHost, ows: Any, job: JobInfo, actor: Actor, orphan: OrphanEntry | None) -> None:
    if orphan is not None:
        if await _live_runs(ows.id, job.id):
            # its execution waits for the decision: continue the recorded run (nothing runs twice)
            await _resume_orphan_waiter(host, ows, job.id)
            return
        # nothing waits for the decision any more: a new run continues from the persisted state
        await run_in_threadpool(OrphanRegistry(host.home).remove, ows.id, job.id)
        job = await run_in_threadpool(ows.jobs.get, job.id)
    control = await run_in_threadpool(ows.jobs.control_of, job.id)
    if job.state in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
        if control == Control.PAUSE:  # withdraw a pause that was not honoured yet
            await run_in_threadpool(lambda: ows.jobs.request_control(job.id, Control.RUN, actor=actor))
            return
        raise _refuse("the job is already running", job, "run")
    resumable = frozenset({JobState.PAUSED, JobState.ORPHANED})
    if job.state not in resumable:
        raise _refuse("only a paused job can be resumed", job, "run")
    if job.state is JobState.PAUSED:
        await run_in_threadpool(_check_budget_for_resume, ows, job)
    key = (ows.id, job.id)
    async with host.start_lock(ows.id):
        host.set_starting(key, True)  # the reconciliation leaves the job alone meanwhile
        try:
            job = await run_in_threadpool(ows.jobs.get, job.id)
            if job.state not in resumable:
                raise _refuse("only a paused job can be resumed", job, "run")
            if await _live_runs(ows.id, job.id) or host.live_workflow_ids_for(ows.id, job.id):
                raise _refuse("the job is still stopping; try again in a moment", job, "run")
            # ``run`` bumps the job's ``resumes`` counter: the new run's idempotency keys differ from
            # the previous attempt's, while its pipeline continues from the persisted state.
            await run_in_threadpool(lambda: ows.jobs.request_control(job.id, Control.RUN, actor=actor))
            # running right away (clients see the resume take effect); the new run continues from here
            await run_in_threadpool(mark_running, host, ows, job.id, only_from=resumable)
            run = await _next_run(ows.id, job.id)
            try:
                await _launch_run(host, ows, job, run)
            except Exception:
                log.exception("cannot start run %d of job %s", run, job.id)
                await run_in_threadpool(
                    set_state_if_changed, host, ows, job.id, JobState.PAUSED, reason=REASON_START_FAILED
                )
                raise
        finally:
            host.set_starting(key, False)


def _check_budget_for_resume(ows: Any, job: JobInfo) -> None:
    """A job paused because its budget ran out would pause again at once while that budget is still
    used up: refuse with ``jobs.budget_exhausted`` (``details.scope``: ``job`` | ``project``)."""
    view = ows.jobs.get(job.id)
    if getattr(view, "reason", None) != "budget":
        return
    budget = ows.budget
    for scope, scope_id in (("job", job.id), ("project", None)):
        status = budget.status(scope, scope_id)
        if status.exhausted:
            raise BudgetStillExhausted(
                f"the {scope} budget is still used up: raise it before resuming",
                details={
                    "job_id": job.id,
                    "scope": scope,
                    "currency": status.currency,
                    "spent": round(status.spent, 2),
                    "limit": round(status.limit, 2) if status.limit is not None else None,
                },
            )


async def _resume_orphan_waiter(host: JobHost, ows: Any, job_id: str) -> OrphanEntry | None:
    """Resume an orphaned job whose execution waits in the gate (its folder is reachable): restore
    the state it had before and drop the entry (clients see the resume at once), then wake the
    execution - finding no entry and a reachable folder, it continues the recorded run."""
    registry = OrphanRegistry(host.home)

    def apply() -> OrphanEntry | None:
        with host.job_lock(ows.id, job_id):
            entry = registry.get(ows.id, job_id)
            if entry is None:
                return None
            restore_from_orphan(host, ows, job_id, entry)
            registry.remove(ows.id, job_id)
            return entry.model_copy(update={"decision": "resume", "decided_at": format_ts(utcnow())})

    entry = await run_in_threadpool(apply)
    host.signal_orphan(ows.id, job_id)
    await redeliver_answers(host, ows, [job_id])
    return entry


# --- orphans --------------------------------------------------------------------------------------


def list_orphans(state: Any) -> list[OrphanEntry]:
    return OrphanRegistry(Path(state.settings.home)).list()


async def decide_orphan(state: Any, workspace_id: str, job_id: str, decision: str) -> OrphanEntry:
    """Record the user's decision for an orphaned job and wake its waiting execution.

    ``resume`` requires the workspace to be reachable again (``jobs.workspace_unreachable`` 409); it
    continues the waiting execution, or starts a new run when nothing waits any more. ``abandon``
    ends the waiting execution; the job is cancelled now if the workspace is reachable, else as soon
    as it is."""
    host = require_host()
    registry = OrphanRegistry(host.home)
    entry = registry.get(workspace_id, job_id)
    if decision not in ("resume", "abandon"):
        raise InvalidJobTransition("decision must be resume or abandon", details={"decision": decision})
    ows = (
        await run_in_threadpool(try_open_workspace, host, workspace_id, entry.workspace_path)
        if entry is not None
        else None
    )
    if entry is None or (ows is not None and not await _workspace_has_orphan(ows, entry)):
        raise OrphanNotFound(
            "no orphaned job with this id", details={"workspace_id": workspace_id, "job_id": job_id}
        )
    if decision == "resume":
        if ows is None:
            raise WorkspaceUnreachable(
                "the workspace folder is still not reachable",
                details={"workspace_id": workspace_id, "path": entry.workspace_path},
            )
        if await _live_runs(workspace_id, job_id):
            updated = await _resume_orphan_waiter(host, ows, job_id)
            return updated or entry.model_copy(update={"decision": "resume"})
        job = await run_in_threadpool(ows.jobs.get, job_id)
        await _resume(host, ows, job, Actor.user("api"), entry)
        return entry.model_copy(update={"decision": "resume"})
    updated = registry.decide(workspace_id, job_id, "abandon")
    if ows is not None:
        # reachable: stop the waiting execution and settle now
        await _stop_live_runs(host, ows, job_id)
        await run_in_threadpool(settle_orphan, host, ows, job_id, "abandon")
    else:
        host.signal_orphan(workspace_id, job_id)  # the execution ends; settled once reachable
    assert updated is not None
    return updated


def _matches_job(job: JobView, wf: Any) -> bool:
    """Use the attachment in this folder's log. A crash can also leave a run started but not yet attached. Such a
    run is not older than what started it: job.created, or the resume that no run was attached for since. (DBOS
    records milliseconds.)"""
    if job.workflow_id == wf.workflow_id:
        return True
    started = job.resumed_at if job.workflow_id else job.created_at
    return (
        started is not None
        and wf.created_at is not None
        and wf.created_at >= int(started.timestamp() * 1000)
    )


async def _orphan_matches(job: JobView, entry: OrphanEntry) -> bool:
    if job.workflow_id == entry.workflow_id:
        return True
    wf = await DBOS.get_workflow_status_async(entry.workflow_id)
    return wf is not None and _matches_job(job, wf)


async def _workspace_has_orphan(ows: Any, entry: OrphanEntry) -> bool:
    try:
        job = await run_in_threadpool(ows.jobs.get, entry.job_id)
    except JobNotFound:
        return False
    return await _orphan_matches(job, entry)


async def _settle_abandoned(host: JobHost, ows: Any) -> None:
    """An abandon decision follows a moved folder, but only for the run it named."""
    registry = OrphanRegistry(host.home)
    entries = await run_in_threadpool(registry.for_workspace, ows.id)
    for entry in entries:
        if entry.decision != "abandon":
            continue
        async with host.start_lock(ows.id):
            if await run_in_threadpool(registry.get, ows.id, entry.job_id) != entry:
                continue  # another open hook or a new run already handled this entry
            if await _workspace_has_orphan(ows, entry) and not await _live_runs(ows.id, entry.job_id):
                await run_in_threadpool(settle_orphan, host, ows, entry.job_id, "abandon")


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
            name=list(WORKFLOW_NAMES.values()), load_input=False, load_output=False
        )
    except Exception as exc:
        log.warning("job reconciliation skipped: %s", redact(str(exc))[:200])
        return
    latest: dict[tuple[str, str], Any] = {}
    for wf in workflows:
        parsed = parse_workflow_id(wf.workflow_id)
        if parsed is None:
            continue
        ws_id, job_id, run = parsed
        key = (ws_id, job_id)
        prev = latest.get(key)
        if prev is None or parse_workflow_id(prev.workflow_id)[2] < run:  # type: ignore[index]
            latest[key] = wf
    # A run that returned (SUCCESS) wrote its final job state before returning, and live runs of this
    # version are being recovered by DBOS: only workspaces with other runs (or orphans) need a look.
    # The snapshot only selects workspaces; each job is reconciled against fresh data.
    attention = {
        ws_id
        for (ws_id, _), wf in latest.items()
        if str(wf.status) != "SUCCESS"
        and not (str(wf.status) in _LIVE and wf.app_version == ORANGE_WF_VERSION)
    }
    attention.update(entry.workspace_id for entry in OrphanRegistry(host.home).list())
    from orange_core.workspace import list_registered_workspaces

    # A recorded path can point back to a removed original when the listed copy is offline.
    for workspace in await run_in_threadpool(list_registered_workspaces):
        if host.shutting_down:
            return
        ws_id = workspace.id
        if ws_id not in attention:
            continue
        try:
            ows = await run_in_threadpool(try_open_workspace, host, ws_id, workspace.path)
            if ows is not None:
                await reconcile_workspace(host, ows)
        except Exception as exc:
            log.warning("job reconciliation of %s failed: %s", ws_id, redact(str(exc))[:200])


async def reconcile_workspace(host: JobHost, ows: Any, runs: dict[str, Any] | None = None) -> None:
    """Fix job states against DBOS once per open workspace.

    Use the run attached in this folder, or the latest run since job creation if none was attached.

    * latest run ``ERROR`` / ``MAX_RECOVERY_ATTEMPTS_EXCEEDED`` -> failed;
    * latest run ``CANCELLED`` -> paused if a pause was requested, else cancelled;
    * latest run ``SUCCESS`` -> the state the run reported;
    * latest run ``PENDING`` but from another workflow version (never recovered) -> the run is
      cancelled and the job paused (reason ``jobs.upgraded``; resume starts a new run);
    * no matching run for an active job -> failed (reason ``jobs.lost``);
    * orphan entries of this workspace whose decision is ``abandon`` -> cancelled.

    Each job is handled under the workspace's start lock (serialised with starts and resumes) with a
    fresh job state and run list; jobs being started or with a live execution are left alone, and
    the state is only written if it did not change meanwhile. ``runs`` is ignored (kept for callers).
    """
    if ows.id in host.reconciled:
        return
    host.reconciled.add(ows.id)
    await _settle_abandoned(host, ows)
    jobs = await run_in_threadpool(ows.jobs.list)
    for listed in jobs:
        if listed.state in TERMINAL_STATES:
            continue
        async with host.start_lock(ows.id):
            if (ows.id, listed.id) in host.starting or host.live_workflow_ids_for(ows.id, listed.id):
                continue
            job = await run_in_threadpool(ows.jobs.get, listed.id)
            if job.state in TERMINAL_STATES:
                continue
            found = await DBOS.list_workflows_async(
                workflow_id_prefix=workflow_prefix(ows.id, job.id), load_input=False, load_output=True
            )
            found = [w for w in found if parse_workflow_id(w.workflow_id)]
            wf = max(found, key=lambda w: parse_workflow_id(w.workflow_id)[2], default=None)  # type: ignore[index]
            if wf is not None and job.workflow_id not in (None, wf.workflow_id) and str(wf.status) in _LIVE:
                continue  # a newer run that Orange was stopped before attaching: it goes on
            found = [w for w in found if _matches_job(job, w)]
            wf = max(found, key=lambda w: parse_workflow_id(w.workflow_id)[2], default=None)  # type: ignore[index]
            await _reconcile_job(host, ows, job, wf)


def _apply_if_unchanged(
    host: JobHost,
    ows: Any,
    job: JobInfo,
    target: JobState,
    *,
    reason: str | None = None,
    error: str | None = None,
) -> bool:
    """Write ``target`` only if the job is still in the state the reconciliation decided on and no
    execution of it is live (serialised with the workflows' own bookkeeping)."""
    with host.job_lock(ows.id, job.id):
        try:
            current = ows.jobs.get(job.id)
        except Exception:
            return False
        if current.state != job.state or current.workflow_id != job.workflow_id:
            return False
        if host.live_workflow_ids_for(ows.id, job.id):
            return False
        if target == JobState.CANCELLED and current.state != JobState.CANCELLED and current.kind is JobKind.VERIFY:
            _report_stopped(ows, job.id, JobState.CANCELLED, reason or "user")
        changed = set_state_if_changed(host, ows, job.id, target, reason=reason, error=error)
    if changed and target in TERMINAL_STATES:
        record_receipt(host, ows, job.id)
    return changed


async def _reconcile_job(host: JobHost, ows: Any, job: JobInfo, wf: Any) -> None:
    if wf is None:
        if job.state in (JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT):
            await run_in_threadpool(
                lambda: _apply_if_unchanged(
                    host,
                    ows,
                    job,
                    JobState.FAILED,
                    reason=REASON_LOST,
                    error="no background run exists for this job (it was interrupted before it started)",
                )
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
                lambda: set_state_if_changed(host, ows, job.id, JobState.PAUSED, reason=REASON_UPGRADED)
            )
        return
    if job.state == JobState.PAUSED:
        return
    if status in _REASON_WORKFLOW:
        await run_in_threadpool(
            lambda: _apply_if_unchanged(
                host,
                ows,
                job,
                JobState.FAILED,
                reason=_REASON_WORKFLOW[status],
                error=f"the background run ended with status {status}",
            )
        )
    elif status == "CANCELLED":
        control = await run_in_threadpool(ows.jobs.control_of, job.id)
        target = JobState.PAUSED if control == Control.PAUSE else JobState.CANCELLED
        await run_in_threadpool(lambda: _apply_if_unchanged(host, ows, job, target, reason="user"))
    elif status == "SUCCESS":
        output = wf.output if isinstance(wf.output, dict) else {}
        try:
            target = JobState(output.get("state") or JobState.COMPLETED.value)
        except ValueError:
            target = JobState.COMPLETED
        await run_in_threadpool(
            lambda: _apply_if_unchanged(host, ows, job, target, reason=output.get("reason"))
        )
