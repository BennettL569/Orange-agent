"""DBOS workflows of the background jobs: explore / verify / scan / analyze / write / review /
cite_support / rescore / assess (plan D5,
§5.5, §5.11, §5.12; the ``write`` pipeline is ``orange_core.papers.writing.write_pipeline``, the
``review`` pipeline ``orange_core.papers.reviewing.review_pipeline``, the ``cite_support`` pipeline
``orange_core.papers.cite_support_job.cite_support_pipeline``).

Every workflow has the same picklable arguments ``(ws_id, ws_path, job_id, params_json)`` and runs
:func:`run_job`, which

1. **finds the workspace** (registry path first, then ``ws_path``). If it is unreachable the job is
   *orphaned*: recorded in ``~/.orange/jobs_orphaned.json`` and the execution waits for the user's
   decision (``resume`` once the folder is back, or ``abandon``). The folder is probed again every
   :data:`ORPHAN_RECHECK_S` seconds and whenever the server opens the workspace; once it is reachable
   while no decision was made, the job is shown as ``orphaned`` in the workspace (``jobs.orphaned``)
   until the user resumes (the recorded run continues) or cancels it. This gate runs **before any
   DBOS operation and is not a step**, so the recorded step sequence is identical whether or not an
   execution had to wait (a DBOS ``recv`` here would shift every later step id and make the replay
   fail with ``DBOSUnexpectedStepError``);
2. builds the services (real runtime, or the offline demo runtime when ``ORANGE_RUNTIME=demo``);
3. runs the matching ``orange_core.explore.pipelines`` function with a
   :class:`~orange_server.jobs.context.DbosJobContext` - the pipeline's ``ctx.step`` calls are the
   only durable steps of the workflow;
4. maps the outcome to the job state (``JobService.set_state``): ``done`` -> completed,
   ``JobPaused`` -> paused (reason ``user``), ``BudgetExceeded`` -> paused (reason ``budget``),
   ``JobCancelled`` -> cancelled (open questions of the job are released), other errors -> failed
   (``reason`` is always a stable error code: ``errors.<reason>`` is a message key).

Job-state bookkeeping (running / waiting_input / final state) is written **outside** the step
sequence, "only if different" and under the host's per-job lock, so a recovery re-execution simply
re-asserts the right state without affecting determinism.

Workflow names (``orange.job.<kind>``) and :data:`~orange_server.jobs.dbos_setup.ORANGE_WF_VERSION`
are persisted compatibility data: renaming a workflow orphans its in-flight runs. The workflows have
no recovery-attempt limit (``max_recovery_attempts=None``): DBOS counts every dispatch of a recovered
workflow, including each graceful server restart, and a job may wait for an answer for weeks.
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
from orange_core.privacy.crash import record_crash
from orange_core.secrets import redact
from pydantic import BaseModel, ValidationError

from orange_server.jobs.context import AnswerStatus, DbosJobContext
from orange_server.jobs.errors import InvalidJobKind, InvalidJobParams
from orange_server.jobs.host import SYSTEM_ACTOR, TERMINAL_STATES, JobHost, get_host
from orange_server.jobs.orphans import OrphanRegistry
from orange_server.jobs.receipts import record_receipt
from orange_server.jobs.runtime_select import job_services

__all__ = [
    "JOB_KINDS",
    "ORPHAN_RECHECK_S",
    "PIPELINES",
    "REASON_INTERNAL",
    "REASON_NONDETERMINISTIC",
    "REASON_ORPHANED",
    "REASON_ORPHAN_ABANDONED",
    "WORKFLOWS",
    "WORKFLOW_NAMES",
    "analyze_workflow",
    "assess_workflow",
    "cite_support_workflow",
    "clear_pipeline_overrides",
    "draft_workflow",
    "explore_workflow",
    "mark_orphaned",
    "mark_running",
    "normalize_params",
    "params_model",
    "rescore_workflow",
    "restore_from_orphan",
    "review_workflow",
    "run_job",
    "scan_workflow",
    "set_pipeline_override",
    "set_state_if_changed",
    "settle_orphan",
    "try_open_workspace",
    "verify_workflow",
    "write_workflow",
]

log = logging.getLogger(__name__)

#: kind -> (pipeline function name in orange_core.explore.pipelines, params model name in .contracts);
#: kinds whose pipeline lives elsewhere name their modules in :data:`PIPELINE_MODULES`.
PIPELINES: dict[str, tuple[str, str]] = {
    "explore": ("explore_pipeline", "ExploreParams"),
    "verify": ("verify_pipeline", "VerifyParams"),
    "scan": ("scan_pipeline", "ScanParams"),
    "analyze": ("analyze_direction_pipeline", "AnalyzeParams"),
    "write": ("write_pipeline", "WriteParams"),
    "review": ("review_pipeline", "ReviewParams"),
    "cite_support": ("cite_support_pipeline", "CiteSupportParams"),
    "rescore": ("rescore_pipeline", "RescoreParams"),
    "draft": ("draft_pipeline", "DraftParams"),
    "assess": ("assess_pipeline", "AssessParams"),
}
#: kind -> (pipeline module, params module) when not the explore engine's.
PIPELINE_MODULES: dict[str, tuple[str, str]] = {
    "write": ("orange_core.papers.writing", "orange_core.papers.writing_schemas"),
    "review": ("orange_core.papers.reviewing", "orange_core.papers.review_schemas"),
    "cite_support": ("orange_core.papers.cite_support_job", "orange_core.papers.cite_support_schemas"),
    "draft": ("orange_core.explore.drafting", "orange_core.explore.contracts"),
}
_EXPLORE_MODULES = ("orange_core.explore.pipelines", "orange_core.explore.contracts")
JOB_KINDS: tuple[str, ...] = tuple(PIPELINES)
WORKFLOW_NAMES: dict[str, str] = {kind: f"orange.job.{kind}" for kind in JOB_KINDS}

#: While orphaned, how often the workspace folder is probed again (also on every workspace open).
ORPHAN_RECHECK_S = 30.0

# Job ``reason`` values written by server-jobs: stable error codes (``errors.<code>`` messages).
REASON_ORPHANED = "jobs.orphaned"
REASON_ORPHAN_ABANDONED = "jobs.orphan_abandoned"
REASON_NONDETERMINISTIC = "jobs.nondeterministic"
REASON_INTERNAL = "internal"
MAX_EXPLORE_ROUNDS = 50
#: ``assess``: at most this many explicit targets of at most this many characters.
MAX_ASSESS_TARGETS = 20
MAX_TARGET_CHARS = 200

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
    module = importlib.import_module(PIPELINE_MODULES.get(kind, _EXPLORE_MODULES)[0])
    return getattr(module, PIPELINES[kind][0])


def params_model(kind: str) -> type[BaseModel]:
    if kind not in PIPELINES:
        raise InvalidJobKind(f"unknown job kind {kind!r}", details={"kind": kind, "kinds": list(JOB_KINDS)})
    module = importlib.import_module(PIPELINE_MODULES.get(kind, _EXPLORE_MODULES)[1])
    return getattr(module, PIPELINES[kind][1])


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

    Web aliases: verify / rescore / draft / assess ``ids`` -> ``point_ids``. Explore: ``max_rounds`` 1..50,
    ``hours`` > 0, ``budget`` / ``gpu_hours`` >= 0. Assess: at least one point, at most 20 targets."""
    model = params_model(kind)
    raw = dict(params or {})
    if kind in ("verify", "rescore", "draft", "assess") and "ids" in raw and "point_ids" not in raw:
        raw["point_ids"] = raw.pop("ids")
    if kind in ("write", "review", "cite_support") and isinstance(raw.get("paper_id"), str):
        from orange_core.papers import normalize_paper_id

        raw["paper_id"] = normalize_paper_id(raw["paper_id"]) or raw["paper_id"]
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
    if kind in ("verify", "rescore", "assess") and not getattr(parsed, "point_ids", None):
        problems.append({"loc": "point_ids", "msg": "at least one point is required"})
    if kind == "draft" and not getattr(parsed, "point_ids", None) and getattr(parsed, "source", None) is None:
        problems.append({"loc": "point_ids", "msg": "at least one point or an import source is required"})
    if kind in ("rescore", "assess") and (getattr(parsed, "budget", None) or 0) < 0:
        problems.append({"loc": "budget", "msg": "must not be negative"})
    if kind == "assess":
        targets = getattr(parsed, "targets", None) or []
        if len(targets) > MAX_ASSESS_TARGETS:
            problems.append({"loc": "targets", "msg": f"at most {MAX_ASSESS_TARGETS} targets"})
        if any(not t.strip() or len(t) > MAX_TARGET_CHARS for t in targets):
            problems.append({"loc": "targets", "msg": f"each target is 1 to {MAX_TARGET_CHARS} characters"})
    if problems:
        raise InvalidJobParams("invalid job parameters", details={"kind": kind, "errors": problems})
    out = parsed.model_dump(mode="json", exclude={"job_id"}, exclude_none=True)
    if kind == "verify" and not out.get("revise"):
        out.pop("revise", None)
    return out


# --- the workflows ----------------------------------------------------------------------------------


@DBOS.workflow(name=WORKFLOW_NAMES["explore"], max_recovery_attempts=None)
async def explore_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("explore", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["verify"], max_recovery_attempts=None)
async def verify_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("verify", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["scan"], max_recovery_attempts=None)
async def scan_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("scan", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["analyze"], max_recovery_attempts=None)
async def analyze_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("analyze", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["write"], max_recovery_attempts=None)
async def write_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("write", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["review"], max_recovery_attempts=None)
async def review_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("review", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["cite_support"], max_recovery_attempts=None)
async def cite_support_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("cite_support", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["rescore"], max_recovery_attempts=None)
async def rescore_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("rescore", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["draft"], max_recovery_attempts=None)
async def draft_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("draft", ws_id, ws_path, job_id, params_json)


@DBOS.workflow(name=WORKFLOW_NAMES["assess"], max_recovery_attempts=None)
async def assess_workflow(ws_id: str, ws_path: str, job_id: str, params_json: str) -> dict[str, Any]:
    return await run_job("assess", ws_id, ws_path, job_id, params_json)


WORKFLOWS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "explore": explore_workflow,
    "verify": verify_workflow,
    "scan": scan_workflow,
    "analyze": analyze_workflow,
    "write": write_workflow,
    "review": review_workflow,
    "cite_support": cite_support_workflow,
    "rescore": rescore_workflow,
    "draft": draft_workflow,
    "assess": assess_workflow,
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
    """Move the job to ``running`` (only from one of ``only_from``); returns whether it changed.

    A pending pause / cancel request survives: the ``job.state_changed`` reducer never touches the
    job's ``control`` (only ``job.control_requested`` does), so the next ``ctx.checkpoint()`` still
    honours it - nothing has to be re-requested here."""
    return set_state_if_changed(host, ows, job_id, JobState.RUNNING, only_from=only_from)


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


def _make_context(host: JobHost, ows: Any, job_id: str, wf_id: str) -> DbosJobContext:
    def read_control() -> Control:
        return ows.jobs.control_of(job_id)

    def before_wait(question_id: str, n: int) -> str | None:
        # Runs inside the wait's first check step (its result is recorded). Control and state change
        # under the job lock: a pause / cancel request either sees waiting_input (and stops the
        # workflow itself) or is returned here and honoured instead of waiting.
        with host.job_lock(ows.id, job_id):
            control = ows.jobs.control_of(job_id)
            if control in (Control.PAUSE, Control.CANCEL):
                return control.value
            set_state_if_changed(host, ows, job_id, JobState.WAITING_INPUT, reason=f"question:{question_id}")
            return None

    def after_wait(question_id: str, n: int) -> None:
        mark_running(host, ows, job_id, only_from=frozenset({JobState.WAITING_INPUT}))

    return DbosJobContext(
        job_id,
        ows.id,
        read_control=read_control,
        read_answer=lambda qid: _answer_status(ows, qid),
        on_waiting=before_wait,
        on_resumed=after_wait,
        release_slot=lambda: host.capacity.release(wf_id),
        acquire_slot=lambda: host.capacity.acquire(wf_id, ows.id, job_id),
    )


# --- workspace gate ---------------------------------------------------------------------------------


def try_open_workspace(host: JobHost, ws_id: str, ws_path: str) -> Any | None:
    """The ``OpenWorkspace`` for ``ws_id`` or ``None`` if its folder is unreachable (or now holds
    another workspace). The registry path wins over the recorded one (moved project folders)."""
    from orange_core.workspace import folder_holds_workspace, list_registered_workspaces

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
            if not folder_holds_workspace(path, ws_id):
                continue
            ows = manager.open_or_init(Path(path), init=False, for_job=True)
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
            if entry is None:
                return ows
            if entry.decision is None:
                # Reachable again but nobody decided yet: show the job as orphaned (once) and keep
                # waiting. ``False``: the entry changed meanwhile (decided / dropped because the job
                # has ended) - look again at once.
                if not await asyncio.to_thread(mark_orphaned, host, ows, job_id):
                    continue
            else:
                await asyncio.to_thread(settle_orphan, host, ows, job_id, entry.decision)
                return None if entry.decision == "abandon" else ows
        else:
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
        try:
            await asyncio.wait_for(event.wait(), timeout=ORPHAN_RECHECK_S)
        except TimeoutError:
            pass


def mark_orphaned(host: JobHost, ows: Any, job_id: str) -> bool:
    """The workspace of an orphaned job is reachable again and no decision was made: write
    ``job.state_changed -> orphaned`` once (remembering the state it replaces, restored on resume).

    Returns whether the job still waits for a decision; ``False`` when the entry is gone or decided
    meanwhile, or the job has already ended (nothing to decide: the entry is dropped and the replay
    may finish)."""
    registry = OrphanRegistry(host.home)
    with host.job_lock(ows.id, job_id):
        entry = registry.get(ows.id, job_id)
        if entry is None or entry.decision is not None:
            return False
        try:
            view = ows.jobs.get(job_id)
        except Exception as exc:
            log.warning("job %s: cannot read its state: %s", job_id, redact(str(exc))[:200])
            return True
        if view.state in TERMINAL_STATES:
            registry.remove(ows.id, job_id)
            return False
        if view.control in (Control.PAUSE, Control.CANCEL):
            return True  # the user is acting through the job routes, which stop this execution
        if view.state != JobState.ORPHANED:
            prior_state, prior_reason = view.state.value, view.reason
            if set_state_if_changed(host, ows, job_id, JobState.ORPHANED, reason=REASON_ORPHANED):
                registry.remember_prior(ows.id, job_id, prior_state, prior_reason)
        return True


def restore_from_orphan(host: JobHost, ows: Any, job_id: str, entry: Any) -> None:
    """Resume decision: ``orphaned`` -> the state the job had before (``running``, or
    ``waiting_input`` when it was waiting for an answer). Keeps a pending pause / cancel request."""
    with host.job_lock(ows.id, job_id):
        try:
            state = ows.jobs.get(job_id).state
        except Exception as exc:
            log.warning("job %s: cannot read its state: %s", job_id, redact(str(exc))[:200])
            return
        if state != JobState.ORPHANED:
            return
        mark_running(host, ows, job_id, only_from=frozenset({JobState.ORPHANED}))
        prior = getattr(entry, "prior_state", None)
        if prior == JobState.WAITING_INPUT.value:
            set_state_if_changed(
                host,
                ows,
                job_id,
                JobState.WAITING_INPUT,
                reason=getattr(entry, "prior_reason", None),
                only_from=frozenset({JobState.RUNNING}),
            )


def settle_orphan(host: JobHost, ows: Any, job_id: str, decision: str | None) -> None:
    """The workspace is reachable again and a decision exists: apply it and drop the entry.

    ``abandon`` -> cancelled (``jobs.orphan_abandoned``, open questions released); ``resume`` -> the
    pre-orphan state (:func:`restore_from_orphan`)."""
    registry = OrphanRegistry(host.home)
    with host.job_lock(ows.id, job_id):
        entry = registry.get(ows.id, job_id)
        if decision == "abandon":
            try:
                view = ows.jobs.get(job_id)
                needs_release = view.kind is JobKind.VERIFY and view.state != JobState.CANCELLED
            except Exception:
                needs_release = False
            if needs_release:
                _report_cancelled(ows, job_id, REASON_ORPHAN_ABANDONED)
            set_state_if_changed(host, ows, job_id, JobState.CANCELLED, reason=REASON_ORPHAN_ABANDONED)
        elif entry is not None:
            restore_from_orphan(host, ows, job_id, entry)
        registry.remove(ows.id, job_id)
    if decision == "abandon":
        _release_questions(ows, job_id)
        record_receipt(host, ows, job_id)


def _report_cancelled(ows: Any, job_id: str, reason: str) -> None:
    try:
        from orange_core.explore.pipelines import report_stopped_job

        report_stopped_job(ows.services, job_id, outcome="cancelled", reason=reason)
    except Exception as exc:
        log.warning("cannot finalize cancelled job %s: %s", job_id, redact(str(exc))[:200])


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
        # waits any more, so an exploration or a writing job becomes *paused* (resumable once the
        # user has acted) instead of staying waiting_input; scan / analyze have done their part.
        return (
            (JobState.PAUSED, reason or "blocked", None)
            if kind in ("explore", "write")
            else (JobState.COMPLETED, reason, None)
        )
    state = _OUTCOME_STATES.get(outcome, JobState.COMPLETED)
    error = reason if state == JobState.FAILED else None
    return state, reason, error


def _crash_report(host: JobHost, exc: BaseException, kind: str) -> None:
    """``[telemetry] crash_reports`` (read now): a scrubbed local report with the job kind only
    (:mod:`orange_core.privacy.crash`). A file outside the event log, so replays are unaffected."""
    try:
        enabled = bool(host.state.app_config.telemetry.crash_reports)
        record_crash(exc, enabled=enabled, home=host.state.settings.home, kind="job", job_kind=kind)
    except Exception:  # pragma: no cover - never fail the job's bookkeeping over a report
        log.debug("crash report skipped", exc_info=False)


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
            return {
                "outcome": "abandoned",
                "state": JobState.CANCELLED.value,
                "reason": REASON_ORPHAN_ABANDONED,
            }
        host.watch_workspace(ows.workspace)
        # [jobs] max_running (orange_server.jobs.capacity): wait for a slot before the job shows running;
        # nothing is recorded while it waits (not a step, so replays are unaffected)
        await host.capacity.acquire(wf_id, ows.id, job_id)
        # A job that is already final still replays: a crash right after the engine recorded its
        # final state leaves later recorded steps (e.g. the last progress) to finish; the engine's
        # own state writes ignore final jobs, and so does the bookkeeping below.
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
            result = await pipeline(_make_context(host, ows, job_id, wf_id), services, params)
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
            state, reason = JobState.FAILED, REASON_NONDETERMINISTIC
            error = "the recorded steps do not match the job's code; start the job again"
        except Exception as exc:
            if host.shutting_down or isinstance(exc, dbos_error.DBOSException):
                raise  # shutdown / DBOS internals: leave the workflow to DBOS (recovered later)
            log.exception("job %s (%s) failed", job_id, kind)
            if not isinstance(exc, OrangeError):  # an unexpected failure: a local crash report (opt-in)
                await asyncio.to_thread(_crash_report, host, exc, kind)
            state, error = JobState.FAILED, _public_error(exc)
            reason = exc.code if isinstance(exc, OrangeError) else REASON_INTERNAL
        else:
            state, reason, error = _final_state(kind, result)

        def finish() -> tuple[JobState, str | None]:
            # The exploration engine records most outcomes itself; a terminal state it wrote wins.
            with host.job_lock(ows.id, job_id):
                try:
                    view = ows.jobs.get(job_id)
                    current: JobState | None = view.state
                    control: Control | None = view.control
                except Exception:
                    current, control = None, None
                target_state, target_reason, target_error = state, reason, error
                final = current if current in TERMINAL_STATES else target_state
                late_cancel = final not in TERMINAL_STATES and control == Control.CANCEL
                if late_cancel:
                    # Cancel arrived cooperatively while the pipeline was finalizing a non-terminal
                    # state (e.g. a budget pause) with no checkpoint left; no execution remains to
                    # honour it, so apply the cancellation now.
                    target_state, target_reason, target_error = JobState.CANCELLED, "user", None
                    final = JobState.CANCELLED
                if final != current:
                    # A pipeline that honoured the cancel wrote its own report; a late cancel has none yet.
                    if late_cancel or (target_state == JobState.CANCELLED and kind == JobKind.VERIFY.value):
                        _report_cancelled(ows, job_id, target_reason or "user")
                    set_state_if_changed(
                        host, ows, job_id, target_state, reason=target_reason, error=target_error
                    )
                elif final == JobState.CANCELLED and kind == JobKind.VERIFY.value:
                    # Replay of an older cancelled verify run whose recorded cancel step did not
                    # release the queue: run the idempotent release outside recorded steps.
                    _report_cancelled(ows, job_id, target_reason or "user")
            if final == JobState.CANCELLED:
                _release_questions(ows, job_id)
            return final, target_reason

        final, final_reason = await asyncio.to_thread(finish)
        if final in TERMINAL_STATES:
            await asyncio.to_thread(record_receipt, host, ows, job_id)
        outcome = getattr(result, "outcome", None) or state.value
        if final == JobState.CANCELLED and state != JobState.CANCELLED:
            outcome = "cancelled"
        return {
            "outcome": outcome,
            "state": final.value,
            "reason": final_reason,
            "result": _dump_result(result),
        }
    finally:
        host.capacity.release(wf_id)
        if keep_awake:
            try:
                await asyncio.shield(asyncio.to_thread(host.keep_awake.stop, wf_id))
            except (RuntimeError, asyncio.CancelledError):  # executor gone / cancelled while stopping
                host.keep_awake.stop(wf_id)
        host.unregister_task(wf_id, task)
