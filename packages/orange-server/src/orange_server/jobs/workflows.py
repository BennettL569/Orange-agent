"""DBOS workflows of the background jobs: explore / verify / scan / analyze (plan D5, §5.5).

Every workflow has the same picklable arguments ``(ws_id, ws_path, job_id, params_json)`` and runs
:func:`run_job`, which

1. **finds the workspace** (registry path first, then ``ws_path``). If it is unreachable the job is
   *orphaned*: recorded in ``~/.orange/jobs_orphaned.json`` and the execution waits for the user's
   decision (``resume`` once the folder is back, or ``abandon``). This gate runs **before any DBOS
   operation and is not a step**, so the recorded step sequence is identical whether or not an
   execution had to wait (a DBOS ``recv`` here would shift every later step id and make the replay
   fail with ``DBOSUnexpectedStepError``);
2. builds the services (real runtime, or the offline demo runtime when ``ORANGE_RUNTIME=demo``);
3. runs the matching ``orange_core.explore.pipelines`` function with a
   :class:`~orange_server.jobs.context.DbosJobContext` - the pipeline's ``ctx.step`` calls are the
   only durable steps of the workflow;
4. maps the outcome to the job state (``JobService.set_state``): ``done`` -> completed,
   ``JobPaused`` -> paused (reason ``user``), ``BudgetExceeded`` -> paused (reason ``budget``),
   ``JobCancelled`` -> cancelled (open questions of the job are released), other errors -> failed.

Job-state bookkeeping (running / waiting_input / final state) is written **outside** the step
sequence, "only if different" and under the host's per-job lock, so a recovery re-execution simply
re-asserts the right state without affecting determinism.

Workflow names (``orange.job.<kind>``) and :data:`~orange_server.jobs.dbos_setup.ORANGE_WF_VERSION`
are persisted compatibility data: renaming a workflow orphans its in-flight runs.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from dbos import DBOS
from dbos import error as dbos_error
from orange_core.errors import BudgetExceeded, OrangeError
from orange_core.jobs import Control, JobCancelled, JobKind, JobPaused, JobState
from orange_core.secrets import redact
from pydantic import BaseModel, ValidationError

from orange_server.jobs.context import AnswerStatus, DbosJobContext
from orange_server.jobs.errors import InvalidJobKind, InvalidJobParams
from orange_server.jobs.host import SYSTEM_ACTOR, TERMINAL_STATES, JobHost, get_host
from orange_server.jobs.orphans import OrphanRegistry
from orange_server.jobs.runtime_select import job_services

__all__ = [
    "JOB_KINDS",
    "ORPHAN_RECHECK_S",
    "PIPELINES",
    "WORKFLOWS",
    "WORKFLOW_NAMES",
    "analyze_workflow",
    "clear_pipeline_overrides",
    "explore_workflow",
    "mark_running",
    "normalize_params",
    "params_model",
    "run_job",
    "scan_workflow",
    "set_pipeline_override",
    "set_state_if_changed",
    "try_open_workspace",
    "verify_workflow",
]

log = logging.getLogger(__name__)

#: kind -> (pipeline function name in orange_core.explore.pipelines, params model name in .contracts)
PIPELINES: dict[str, tuple[str, str]] = {
    "explore": ("explore_pipeline", "ExploreParams"),
    "verify": ("verify_pipeline", "VerifyParams"),
    "scan": ("scan_pipeline", "ScanParams"),
    "analyze": ("analyze_direction_pipeline", "AnalyzeParams"),
}
JOB_KINDS: tuple[str, ...] = tuple(PIPELINES)
WORKFLOW_NAMES: dict[str, str] = {kind: f"orange.job.{kind}" for kind in JOB_KINDS}

#: While orphaned with a ``resume`` decision, how often the workspace is probed again.
ORPHAN_RECHECK_S = 30.0
MAX_EXPLORE_ROUNDS = 50

Pipeline = Callable[[Any, Any, Any], Awaitable[Any]]
_overrides: dict[str, Pipeline] = {}


def set_pipeline_override(kind: str, pipeline: Pipeline | None) -> None:
    """Tests: run ``pipeline(ctx, services, params)`` instead of the explore engine's pipeline."""
    if pipeline is None:
        _overrides.pop(kind, None)
    else:
        _overrides[kind] = pipeline


def clear_pipeline_overrides() -> None:
    _overrides.clear()


def _pipeline(kind: str) -> Pipeline:
    if kind in _overrides:
        return _overrides[kind]
    module = importlib.import_module("orange_core.explore.pipelines")
    return getattr(module, PIPELINES[kind][0])


def params_model(kind: str) -> type[BaseModel]:
    if kind not in PIPELINES:
        raise InvalidJobKind(f"unknown job kind {kind!r}", details={"kind": kind, "kinds": list(JOB_KINDS)})
    from orange_core.explore import contracts

    return getattr(contracts, PIPELINES[kind][1])


def job_kind_enum(kind: str) -> JobKind:
    """The ``JobKind`` for ``kind`` (``analyze`` only if the core enum has it)."""
    try:
        return JobKind(kind)
    except ValueError as exc:
        raise InvalidJobKind(
            f"job kind {kind!r} cannot be started",
            details={"kind": kind, "kinds": [k.value for k in JobKind]},
        ) from exc


def normalize_params(kind: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Validate request ``params`` for ``kind``; returns the JSON-safe params stored on the job.

    Web aliases: verify ``ids`` -> ``point_ids``. Explore: ``max_rounds`` 1..50, ``hours`` > 0,
    ``budget`` / ``gpu_hours`` >= 0."""
    model = params_model(kind)
    raw = dict(params or {})
    if kind == "verify" and "ids" in raw and "point_ids" not in raw:
        raw["point_ids"] = raw.pop("ids")
    raw.pop("job_id", None)
    unknown = sorted(set(raw) - set(model.model_fields))
    if unknown:
        raise InvalidJobParams("unknown job parameters", details={"kind": kind, "unknown": unknown})
    try:
        parsed = model.model_validate({"job_id": "J0000", **raw})
    except ValidationError as exc:
        errors = [
            {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"]}
            for e in exc.errors(include_url=False)
        ]
        raise InvalidJobParams("invalid job parameters", details={"kind": kind, "errors": errors}) from exc
    problems: list[dict[str, str]] = []
    if kind == "explore":
        rounds = getattr(parsed, "max_rounds", None)
        if rounds is not None and not 1 <= rounds <= MAX_EXPLORE_ROUNDS:
            problems.append({"loc": "max_rounds", "msg": f"must be between 1 and {MAX_EXPLORE_ROUNDS}"})
        hours = getattr(parsed, "hours", None)
        if hours is not None and hours <= 0:
            problems.append({"loc": "hours", "msg": "must be positive"})
        for name in ("budget", "gpu_hours"):
            value = getattr(parsed, name, None)
            if value is not None and value < 0:
                problems.append({"loc": name, "msg": "must not be negative"})
    if kind == "verify" and not getattr(parsed, "point_ids", None):
        problems.append({"loc": "point_ids", "msg": "at least one point is required"})
    if problems:
        raise InvalidJobParams("invalid job parameters", details={"kind": kind, "errors": problems})
    return parsed.model_dump(mode="json", exclude={"job_id"}, exclude_none=True)


# --- the workflows ----------------------------------------------------------------------------------


@DBOS.workflow(name=WORKFLOW_NAMES["explore"])
async def explore_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("explore", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["verify"])
async def verify_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("verify", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["scan"])
async def scan_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("scan", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["analyze"])
async def analyze_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("analyze", ws_id, ws_path, job_id, params_json)


WORKFLOWS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "explore": explore_workflow,
    "verify": verify_workflow,
    "scan": scan_workflow,
    "analyze": analyze_workflow,
}


# --- job-state bookkeeping (outside the step sequence) -----------------------------------------------


def set_state_if_changed(
    host: JobHost,
    ows: Any,
    job_id: str,
    state: JobState,
    *,
    reason: str | None = None,
    error: str | None = None,
    only_from: frozenset[JobState] | None = None,
) -> bool:
    """Write ``job.state_changed`` unless the job already is in ``state`` (or, with ``only_from``,
    is not in one of those states). Serialised with control requests; never raises."""
    with host.job_lock(ows.id, job_id):
        try:
            current = ows.jobs.get(job_id).state
            if current == state:
                return False
            if only_from is not None and current not in only_from:
                return False
            ows.jobs.set_state(job_id, state, reason=reason, error=error, actor=SYSTEM_ACTOR)
            return True
        except Exception as exc:
            log.warning("job %s: cannot set state %s: %s", job_id, state, redact(str(exc))[:300])
            return False


def mark_running(host: JobHost, ows: Any, job_id: str, *, only_from: frozenset[JobState]) -> bool:
    """Move the job to ``running`` (from one of ``only_from``) keeping a pending pause / cancel
    request: the job slice resets ``control`` to ``run`` when a job becomes running, so the request
    is re-issued and the next ``ctx.checkpoint()`` still honours it."""
    with host.job_lock(ows.id, job_id):
        try:
            view = ows.jobs.get(job_id)
        except Exception as exc:
            log.warning("job %s: cannot read its state: %s", job_id, redact(str(exc))[:200])
            return False
        if view.state not in only_from:
            return False
        control = getattr(view, "control", Control.RUN)
        changed = set_state_if_changed(host, ows, job_id, JobState.RUNNING)
        if changed and control in (Control.PAUSE, Control.CANCEL):
            try:
                ows.jobs.request_control(job_id, control, actor=SYSTEM_ACTOR)
            except Exception as exc:
                log.warning("job %s: cannot keep the %s request: %s", job_id, control, redact(str(exc))[:200])
        return changed


def _answer_status(ows: Any, question_id: str) -> AnswerStatus:
    from orange_core.questions import QuestionStatus

    try:
        q = ows.questions.get(question_id)
    except OrangeError:
        return {"status": "missing"}
    if q.status == QuestionStatus.ANSWERED:
        answer = q.to_job_answer()
        return (
            {"status": "answered", "answer": answer.model_dump(mode="json")} if answer else {"status": "open"}
        )
    if q.status == QuestionStatus.CANCELLED:
        return {"status": "cancelled"}
    return {"status": "open"}


def _make_context(host: JobHost, ows: Any, job_id: str) -> DbosJobContext:
    def read_control() -> Control:
        return ows.jobs.control_of(job_id)

    def before_wait(question_id: str, n: int) -> None:
        # Control and state change under the job lock: a pause / cancel request either sees
        # waiting_input (and stops the workflow itself) or is seen here.
        with host.job_lock(ows.id, job_id):
            control = ows.jobs.control_of(job_id)
            if control == Control.PAUSE:
                raise JobPaused("job paused", details={"job_id": job_id})
            if control == Control.CANCEL:
                raise JobCancelled("job cancelled", details={"job_id": job_id})
            set_state_if_changed(host, ows, job_id, JobState.WAITING_INPUT, reason=f"question:{question_id}")

    def after_wait(question_id: str, n: int) -> None:
        mark_running(host, ows, job_id, only_from=frozenset({JobState.WAITING_INPUT}))

    return DbosJobContext(
        job_id,
        ows.id,
        read_control=read_control,
        read_answer=lambda qid: _answer_status(ows, qid),
        on_waiting=before_wait,
        on_resumed=after_wait,
    )


# --- workspace gate ---------------------------------------------------------------------------------


def try_open_workspace(host: JobHost, ws_id: str, ws_path: str) -> Any | None:
    """The ``OpenWorkspace`` for ``ws_id`` or ``None`` if its folder is unreachable (or now holds
    another workspace). The registry path wins over the recorded one (moved project folders)."""
    from orange_core.workspace import list_registered_workspaces

    candidates: list[str] = []
    try:
        for reg in list_registered_workspaces():
            if reg.id == ws_id:
                candidates.append(str(reg.path))
    except Exception as exc:  # unreadable registry: fall back to the recorded path
        log.debug("cannot read the workspace registry: %s", exc)
    if ws_path not in candidates:
        candidates.append(ws_path)
    manager = host.state.workspaces
    for path in candidates:
        try:
            if not (Path(path) / "orange.toml").is_file():
                continue
            ows = manager.open_or_init(Path(path), init=False)
        except (OrangeError, OSError) as exc:
            log.info("workspace %s not usable at %s: %s", ws_id, path, redact(str(exc))[:200])
            continue
        if ows.id == ws_id:
            return ows
    return None


async def _acquire_workspace(
    host: JobHost, kind: str, ws_id: str, ws_path: str, job_id: str, wf_id: str
) -> Any | None:
    """Gate of :func:`run_job`: the open workspace, or ``None`` when the user abandoned the job."""
    registry = OrphanRegistry(host.home)
    while True:
        # cleared before the registry is read, so a decision recorded meanwhile is never missed
        event = host.orphan_event(ws_id, job_id)
        event.clear()
        ows = await asyncio.to_thread(try_open_workspace, host, ws_id, ws_path)
        entry = await asyncio.to_thread(registry.get, ws_id, job_id)
        if ows is not None:
            if entry is not None:
                await asyncio.to_thread(_settle_orphan, host, ows, job_id, entry.decision)
                if entry.decision == "abandon":
                    return None
            return ows
        if entry is None:
            entry = await asyncio.to_thread(
                registry.mark,
                workspace_id=ws_id,
                job_id=job_id,
                workspace_path=ws_path,
                workflow_id=wf_id,
                kind=kind,
            )
            log.warning("job %s of workspace %s is orphaned: workspace unreachable", job_id, ws_id)
        if entry.decision == "abandon":
            return None
        timeout = ORPHAN_RECHECK_S if entry.decision == "resume" else None
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except TimeoutError:
            pass


def _settle_orphan(host: JobHost, ows: Any, job_id: str, decision: str | None) -> None:
    """The workspace is reachable again: write what happened while it was not, drop the entry."""
    set_state_if_changed(host, ows, job_id, JobState.ORPHANED, reason="workspace_unreachable")
    if decision == "abandon":
        set_state_if_changed(host, ows, job_id, JobState.CANCELLED, reason="orphan_abandoned")
        _release_questions(ows, job_id)
    OrphanRegistry(host.home).remove(ows.id, job_id)


def _release_questions(ows: Any, job_id: str) -> None:
    try:
        ows.questions.cancel_open("job cancelled", SYSTEM_ACTOR, job_id=job_id)
    except Exception as exc:
        log.warning("cannot release the questions of job %s: %s", job_id, redact(str(exc))[:200])


# --- the job body -----------------------------------------------------------------------------------


def _public_error(exc: BaseException) -> str:
    if isinstance(exc, OrangeError):
        return f"{exc.code}: {redact(exc.message)[:300]}"
    return f"internal: {type(exc).__name__}"


_OUTCOME_STATES: dict[str, JobState] = {
    "done": JobState.COMPLETED,
    "completed": JobState.COMPLETED,
    "paused": JobState.PAUSED,
    "cancelled": JobState.CANCELLED,
    "failed": JobState.FAILED,
}


def _final_state(kind: str, result: Any) -> tuple[JobState, str | None, str | None]:
    outcome = str(getattr(result, "outcome", "done") or "done")
    reason = getattr(result, "reason", None)
    if outcome == "blocked":
        # The run ended without the answer it needs (e.g. its question was withdrawn). No workflow
        # waits any more, so an exploration becomes *paused* (resumable once the user has acted)
        # instead of staying waiting_input; scan / analyze have done their part.
        return (
            (JobState.PAUSED, reason or "blocked", None)
            if kind == "explore"
            else (JobState.COMPLETED, reason, None)
        )
    state = _OUTCOME_STATES.get(outcome, JobState.COMPLETED)
    error = reason if state == JobState.FAILED else None
    return state, reason, error


def _dump_result(result: Any) -> dict[str, Any] | None:
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    if isinstance(result, dict):
        return json.loads(json.dumps(result, default=str))
    return None


def _host_or_fail() -> JobHost:
    host = get_host()
    if host is None:
        raise dbos_error.DBOSException("orange job host is not installed (the server is not running jobs)")
    return host


async def run_job(kind: str, ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    """Body shared by the job workflows (see the module docstring)."""
    host = _host_or_fail()
    wf_id = DBOS.workflow_id or f"{ws_id}:{job_id}:0"
    task = asyncio.current_task()
    host.register_task(wf_id, task)
    keep_awake = False
    try:
        ows = await _acquire_workspace(host, kind, ws_id, ws_path, job_id, wf_id)
        if ows is None:
            return {"outcome": "abandoned", "state": JobState.CANCELLED.value, "reason": "orphan_abandoned"}
        host.watch_workspace(ows.workspace)
        current = await asyncio.to_thread(lambda: ows.jobs.get(job_id).state)
        if current in TERMINAL_STATES:
            # A previous execution finished the job but crashed before DBOS recorded the result.
            return {"outcome": "noop", "state": JobState(current).value, "reason": "already_final"}
        await asyncio.to_thread(
            mark_running,
            host,
            ows,
            job_id,
            only_from=frozenset({JobState.PENDING, JobState.ORPHANED, JobState.PAUSED}),
        )
        result: Any = None
        reason: str | None = None
        error: str | None = None
        try:
            params = params_model(kind).model_validate({**json.loads(params_json or "{}"), "job_id": job_id})
            if getattr(params, "prevent_sleep", False):
                keep_awake = await asyncio.to_thread(host.keep_awake.start, wf_id)
            services = await asyncio.to_thread(job_services, host.state, ows)
            pipeline = _pipeline(kind)
            result = await pipeline(_make_context(host, ows, job_id), services, params)
        except JobPaused:
            state, reason = JobState.PAUSED, "user"
        except JobCancelled:
            state, reason = JobState.CANCELLED, "user"
        except BudgetExceeded:
            state, reason = JobState.PAUSED, "budget"
        except (dbos_error.DBOSUnexpectedStepError, dbos_error.DBOSStepNondeterminismError) as exc:
            if host.shutting_down:
                raise
            # The pipeline asked for other steps than the recorded ones (code changed without a
            # version bump): the run cannot continue; a new run starts from the persisted state.
            log.error("job %s (%s): non-deterministic replay: %s", job_id, kind, exc)
            state, reason, error = JobState.FAILED, "nondeterministic", "jobs.nondeterministic"
        except Exception as exc:
            if host.shutting_down or isinstance(exc, dbos_error.DBOSException):
                raise  # shutdown / DBOS internals: leave the workflow to DBOS (recovered later)
            log.exception("job %s (%s) failed", job_id, kind)
            state, reason, error = JobState.FAILED, "error", _public_error(exc)
        else:
            state, reason, error = _final_state(kind, result)

        def finish() -> JobState:
            # The exploration engine records most outcomes itself; a terminal state it wrote wins.
            with host.job_lock(ows.id, job_id):
                try:
                    current = ows.jobs.get(job_id).state
                except Exception:
                    current = None
                final = current if current in TERMINAL_STATES else state
                if final != current:
                    set_state_if_changed(host, ows, job_id, state, reason=reason, error=error)
            if final == JobState.CANCELLED:
                _release_questions(ows, job_id)
            return final

        final = await asyncio.to_thread(finish)
        return {
            "outcome": getattr(result, "outcome", None) or state.value,
            "state": final.value,
            "reason": reason,
            "result": _dump_result(result),
        }
    finally:
        if keep_awake:
            try:
                await asyncio.shield(asyncio.to_thread(host.keep_awake.stop, wf_id))
            except (RuntimeError, asyncio.CancelledError):  # executor gone / cancelled while stopping
                host.keep_awake.stop(wf_id)
        host.unregister_task(wf_id, task)
