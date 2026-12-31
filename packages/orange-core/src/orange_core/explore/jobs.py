"""Background jobs of a workspace: the ``job.*`` slice commands (explore / verify / scan).

:class:`JobService` is the only writer of ``job.*`` events. orange-server creates a job here, starts
the DBOS workflow running one of :mod:`orange_core.explore.pipelines`, attaches the workflow id and
forwards control requests; the pipelines themselves record state changes and progress.

State machine (``JobState``)::

    pending → running | paused | cancelled | failed
    running → waiting_input | paused | completed | failed | cancelled | orphaned
    waiting_input → running | paused | completed | failed | cancelled | orphaned
    paused → running | cancelled | failed | orphaned
    orphaned → running | failed | cancelled
    completed / failed / cancelled: terminal

``orphaned`` (the workspace folder was unreachable when the job's run was recovered) is **not**
terminal: the job can be resumed (``run``) or cancelled, and it counts as active
(:data:`ACTIVE_STATES`), so a second exploration is refused while one is orphaned.

Control (``Control``): ``pause`` and ``cancel`` are requests the running pipeline honours at its next
checkpoint (between rounds / points); ``run`` (resume) on a paused or orphaned job increments
``resumes``, which the next attempt uses in all its idempotency keys. A requested control survives
state changes (the ``job.state_changed`` reducer never resets it), so a pause requested while a job
is pending or waiting for an answer is still honoured once it runs. Cancelling a job nothing executes
right now (pending, paused, orphaned) cancels it at once. A second active exploration is refused
with :class:`JobAlreadyRunning` (``job.already_running``).
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field

from orange_core.errors import ConflictError, NotFoundError, OrangeError
from orange_core.events import Actor, NewEvent
from orange_core.explore import events as xev
from orange_core.explore.acceptance import contract_for
from orange_core.jobs import Control, JobInfo, JobKind, JobState

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "ACTIVE_STATES",
    "TERMINAL_STATES",
    "InvalidJobTransition",
    "JobAlreadyRunning",
    "JobNotFound",
    "JobService",
    "JobView",
    "ReportNotFound",
    "allowed_transition",
    "delegation_entry",
]

#: ``delegation.via`` values (who delegated a job).
DELEGATION_VIA: frozenset[str] = frozenset({"user", "chat", "auto_verify", "auto_assess", "answer", "api"})


def delegation_entry(actor: Actor, delegation: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The delegation ledger entry of a new job: ``via`` (given, else from the actor: a person →
    ``user``, the chat agent → ``chat``, anything else → ``api``) plus the optional references."""
    given = dict(delegation or {})
    via = str(given.get("via") or "")
    if via not in DELEGATION_VIA:
        if actor.kind == "user":
            via = "user"
        elif actor.kind == "agent" and actor.id in ("chat", "orchestrator"):
            via = "chat"
        else:
            via = "api"
    out: dict[str, Any] = {"via": via}
    for key in ("conversation_id", "question_id", "parent_job_id"):
        value = given.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()[:200]
    return out


JOB_PREFIX = "J"

#: Jobs that are not finished: they hold "the" exploration of a workspace and the points they verify.
ACTIVE_STATES: frozenset[JobState] = frozenset(
    {JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT, JobState.PAUSED, JobState.ORPHANED}
)
TERMINAL_STATES: frozenset[JobState] = frozenset({JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED})

_ALLOWED: dict[JobState, frozenset[JobState]] = {
    JobState.PENDING: frozenset({JobState.RUNNING, JobState.PAUSED, JobState.CANCELLED, JobState.FAILED}),
    JobState.RUNNING: frozenset(
        {
            JobState.WAITING_INPUT,
            JobState.PAUSED,
            JobState.COMPLETED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.ORPHANED,
        }
    ),
    JobState.WAITING_INPUT: frozenset(
        {
            JobState.RUNNING,
            JobState.PAUSED,
            JobState.COMPLETED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.ORPHANED,
        }
    ),
    JobState.PAUSED: frozenset({JobState.RUNNING, JobState.CANCELLED, JobState.FAILED, JobState.ORPHANED}),
    JobState.ORPHANED: frozenset({JobState.RUNNING, JobState.FAILED, JobState.CANCELLED}),
    JobState.COMPLETED: frozenset(),
    JobState.FAILED: frozenset(),
    JobState.CANCELLED: frozenset(),
}


#: States in which nothing executes the job's pipeline: a cancel request takes effect at once.
_CANCEL_AT_ONCE: frozenset[JobState] = frozenset({JobState.PENDING, JobState.PAUSED, JobState.ORPHANED})


def allowed_transition(current: JobState | str, to: JobState | str) -> bool:
    """Whether a job may move from ``current`` to ``to`` (same state counts as allowed)."""
    a, b = JobState(current), JobState(to)
    return a == b or b in _ALLOWED[a]


class JobNotFound(NotFoundError):
    code = "job.not_found"


class JobAlreadyRunning(ConflictError):
    """An exploration is already active in this workspace (``details.job_id``)."""

    code = "job.already_running"


class InvalidJobTransition(OrangeError):
    """The requested state change / control is not possible in the job's current state."""

    code = "job.invalid_transition"
    http_status = 409


class ReportNotFound(NotFoundError):
    code = "report.not_found"


class JobView(JobInfo):
    """:class:`~orange_core.jobs.JobInfo` plus the explore bookkeeping the API shows."""

    reason: str | None = None
    control: Control = Control.RUN
    resumes: int = 0
    workflow_id: str | None = None
    resumed_at: datetime | None = Field(default=None, exclude=True)
    """Time of the last resume whose run is not attached yet (for the server's bookkeeping; not in the API)."""
    report_path: str | None = None
    rounds_completed: int = 0
    revision: int = 0
    contract: dict[str, Any] | None = None
    """Acceptance criteria recorded at creation (``orange_core.explore.acceptance``)."""
    receipt: dict[str, Any] | None = None
    """Verification receipt recorded when the job ended."""
    created_by: dict[str, Any] | None = None
    """Actor of ``job.created`` (``{kind, id}``)."""
    delegation: dict[str, Any] | None = None
    """``{via, conversation_id?, question_id?, parent_job_id?}``: who delegated the job."""
    extra: dict[str, Any] = Field(default_factory=dict)

    @property
    def has_report(self) -> bool:
        return self.report_path is not None

    def api_dict(self) -> dict[str, Any]:
        """JSON shape of the web API (``Job`` in web/sdk/src/types.ts)."""
        data = self.model_dump(mode="json", exclude={"extra"})
        data["has_report"] = self.has_report
        data["progress"] = self.progress or None
        return data


def _control(value: str) -> Control:
    try:
        return Control(value)
    except ValueError:
        return Control.RUN


def _view(record: xev.JobRecord) -> JobView:
    def _state(value: str) -> JobState:
        try:
            return JobState(value)
        except ValueError:
            return JobState.FAILED

    try:
        kind = JobKind(record.kind)
    except ValueError:
        kind = JobKind.EXPLORE
    return JobView(
        id=record.id,
        kind=kind,
        workspace_id=record.workspace_id or "",
        state=_state(record.state),
        params=dict(record.params),
        created_at=record.created_at,
        updated_at=record.updated_at,
        progress=dict(record.progress),
        error=record.error,
        reason=record.reason,
        control=_control(record.control),
        resumes=record.resumes,
        workflow_id=record.workflow_id,
        resumed_at=record.resumed_at,
        report_path=record.report_path,
        rounds_completed=record.rounds_completed,
        revision=record.revision,
        contract=dict(record.contract) if record.contract else None,
        receipt=dict(record.receipt) if record.receipt else None,
        created_by=dict(record.created_by) if record.created_by else None,
        delegation=dict(record.delegation) if record.delegation else None,
    )


def _coerce_state(value: JobState | str) -> JobState:
    try:
        return JobState(value)
    except ValueError:
        raise InvalidJobTransition(f"unknown job state {value!r}", details={"state": str(value)}) from None


class JobService:
    """Commands and queries over the ``jobs`` slice of one workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self.ws = workspace

    # --- reading ------------------------------------------------------------------------------
    @property
    def _state(self) -> xev.JobsState:
        return self.ws.state.jobs

    def _require(self, job_id: str) -> xev.JobRecord:
        record = self._state.get(job_id)
        if record is None:
            raise JobNotFound(f"job {job_id} does not exist", details={"job_id": job_id})
        return record

    def exists(self, job_id: str) -> bool:
        return self._state.get(job_id) is not None

    def get(self, job_id: str) -> JobView:
        """The job ``J0001``; raises :class:`JobNotFound`."""
        return _view(self._require(job_id))

    def list(
        self,
        kind: JobKind | str | None = None,
        state: JobState | str | None = None,
        *,
        via: str | None = None,
    ) -> builtins.list[JobView]:
        """Jobs, newest first, optionally filtered by kind, state and who delegated them (``via``:
        ``user`` | ``chat`` | ``auto_verify`` | ``answer`` | ``api``; jobs created before the ledger
        existed have none)."""
        out = []
        for record in builtins.list(self._state.jobs.values()):
            if kind is not None and record.kind != str(kind):
                continue
            if state is not None and record.state != str(state):
                continue
            if via is not None and (record.delegation or {}).get("via") != via:
                continue
            out.append(_view(record))
        out.sort(key=lambda j: j.id, reverse=True)
        return out

    def running(self, kind: JobKind | str | None = None) -> builtins.list[JobView]:
        """Active jobs (:data:`ACTIVE_STATES`: pending, running, waiting for input, paused, orphaned)."""
        return [j for j in self.list(kind) if j.state in ACTIVE_STATES]

    def control_of(self, job_id: str) -> Control:
        """The control most recently requested for the job (``run`` unless paused / cancelled)."""
        return _control(self._require(job_id).control)

    # --- writing ------------------------------------------------------------------------------
    def _replayed(self, idem: str | None) -> bool:
        return bool(idem) and self.ws.events.get_by_idem(idem) is not None

    def create(
        self,
        kind: JobKind | str,
        params: dict[str, Any] | None = None,
        *,
        actor: Actor,
        idem: str | None = None,
        delegation: Mapping[str, Any] | None = None,
    ) -> JobView:
        """Create a pending job (display id ``J0001``). Refuses a second active exploration.

        The ``job.created`` event records the kind's acceptance criteria (``contract``) and the
        delegation ledger entry (``delegation``: ``{via, conversation_id?, question_id?,
        parent_job_id?}``; default ``via`` from the actor: ``user`` for a person, ``chat`` for the chat
        agent, ``api`` otherwise)."""
        try:
            job_kind = JobKind(kind)
        except ValueError:
            raise InvalidJobTransition(f"unknown job kind {kind!r}", details={"kind": str(kind)}) from None
        with self.ws.transaction():
            if idem:
                prior = self.ws.events.get_by_idem(idem)
                if prior is not None and prior.subject:
                    return self.get(prior.subject)
            if job_kind is JobKind.EXPLORE:
                active = self.running(JobKind.EXPLORE)
                if active:
                    raise JobAlreadyRunning(
                        f"exploration {active[0].id} is still {active[0].state.value}",
                        details={"job_id": active[0].id, "state": active[0].state.value},
                    )
            if job_kind in (JobKind.WRITE, JobKind.REVIEW):
                # one writing or review job per paper: two would write the same section files, race the
                # paper's status and (writing) ask the same question
                from orange_core.papers.errors import ReviewAlreadyRunning, WritingAlreadyRunning

                paper = str((params or {}).get("paper_id") or "")
                for job in [*self.running(JobKind.WRITE), *self.running(JobKind.REVIEW)]:
                    if str(job.params.get("paper_id") or "") != paper:
                        continue
                    error = WritingAlreadyRunning if job.kind is JobKind.WRITE else ReviewAlreadyRunning
                    raise error(
                        f"{job.kind.value} job {job.id} of paper {paper} is still {job.state.value}",
                        details={"job_id": job.id, "paper": paper, "state": job.state.value},
                    )
            if job_kind is JobKind.CITE_SUPPORT:
                # one active citation support check per paper (does not exclude write or review jobs)
                from orange_core.papers.errors import CiteSupportAlreadyRunning

                paper = str((params or {}).get("paper_id") or "")
                for job in self.running(JobKind.CITE_SUPPORT):
                    if str(job.params.get("paper_id") or "") != paper:
                        continue
                    raise CiteSupportAlreadyRunning(
                        f"cite_support job {job.id} of paper {paper} is still {job.state.value}",
                        details={"job_id": job.id, "paper": paper, "state": job.state.value},
                    )
            job_id = self.ws.allocate_display_id(JOB_PREFIX)
            self.ws.commit(
                NewEvent(
                    type=xev.JOB_CREATED,
                    actor=actor,
                    subject=job_id,
                    data={
                        "display_id": job_id,
                        "kind": job_kind.value,
                        "params": dict(params or {}),
                        "workspace_id": self.ws.id,
                        "contract": contract_for(job_kind),
                        "delegation": delegation_entry(actor, delegation),
                    },
                    idem=idem,
                )
            )
        return self.get(job_id)

    def set_state(
        self,
        job_id: str,
        state: JobState | str,
        *,
        reason: str | None = None,
        error: str | None = None,
        actor: Actor,
        idem: str | None = None,
    ) -> JobView:
        """Move the job to ``state`` (see the module docstring for allowed changes). Setting the
        current state again only updates ``reason`` / ``error`` when they changed."""
        to = _coerce_state(state)
        with self.ws.transaction():
            if self._replayed(idem):
                return self.get(job_id)
            record = self._require(job_id)
            current = _coerce_state(record.state)
            if current == to and record.reason == reason and record.error == error:
                return self.get(job_id)
            if current != to and to not in _ALLOWED[current]:
                raise InvalidJobTransition(
                    f"job {job_id} cannot go from {current.value} to {to.value}",
                    details={"job_id": job_id, "from": current.value, "to": to.value},
                )
            data: dict[str, Any] = {"from": current.value, "to": to.value}
            if reason:
                data["reason"] = reason
            if error:
                data["error"] = error
            self.ws.commit(
                NewEvent(type=xev.JOB_STATE_CHANGED, actor=actor, subject=job_id, data=data, idem=idem)
            )
        return self.get(job_id)

    def progress(
        self,
        job_id: str,
        progress: dict[str, Any],
        *,
        state: JobState | str | None = None,
        idem: str | None = None,
    ) -> None:
        """Record a ``job.progress`` event (``{progress, state?}``)."""
        with self.ws.transaction():
            if self._replayed(idem):
                return
            self._require(job_id)
            data: dict[str, Any] = {"progress": dict(progress)}
            if state is not None:
                data["state"] = _coerce_state(state).value
            self.ws.commit(
                NewEvent(
                    type=xev.JOB_PROGRESS, actor=Actor.system("explore"), subject=job_id, data=data, idem=idem
                )
            )

    def request_control(self, job_id: str, control: Control | str, *, actor: Actor) -> JobView:
        """Ask a job to pause, resume (``run``) or cancel. Pausing / cancelling a finished job, or
        resuming a job that is not paused or orphaned, raises :class:`InvalidJobTransition`. A pending,
        paused or orphaned job that is cancelled is cancelled right away (no pipeline is running to
        honour the request)."""
        try:
            wanted = Control(control)
        except ValueError:
            raise InvalidJobTransition(
                f"unknown control {control!r}", details={"control": str(control)}
            ) from None
        with self.ws.transaction():
            record = self._require(job_id)
            state = _coerce_state(record.state)
            if state in TERMINAL_STATES:
                raise InvalidJobTransition(
                    f"job {job_id} is already {state.value}",
                    details={"job_id": job_id, "state": state.value, "control": wanted.value},
                )
            if wanted is Control.RUN and state not in (JobState.PAUSED, JobState.ORPHANED):
                if record.control == Control.PAUSE.value:  # pause requested but not yet honoured
                    pass
                else:
                    raise InvalidJobTransition(
                        f"job {job_id} is {state.value}, not paused",
                        details={"job_id": job_id, "state": state.value, "control": wanted.value},
                    )
            if wanted is Control.PAUSE and (state is JobState.PAUSED or record.control == wanted.value):
                return self.get(job_id)
            if wanted is Control.CANCEL and record.control == wanted.value:
                return self.get(job_id)
            events = [
                NewEvent(
                    type=xev.JOB_CONTROL_REQUESTED,
                    actor=actor,
                    subject=job_id,
                    data={"control": wanted.value, "previous": record.control},
                )
            ]
            if wanted is Control.CANCEL and state in _CANCEL_AT_ONCE:
                events.append(
                    NewEvent(
                        type=xev.JOB_STATE_CHANGED,
                        actor=actor,
                        subject=job_id,
                        data={"from": state.value, "to": JobState.CANCELLED.value, "reason": "user"},
                    )
                )
            self.ws.commit(events)
        return self.get(job_id)

    def record_receipt(self, job_id: str, receipt: Mapping[str, Any]) -> bool:
        """Append the verification receipt of a finished job once (``job.receipt_recorded``, idempotency
        key ``<job_id>:receipt``). Returns ``False`` when one was recorded already."""
        idem = f"{job_id}:receipt"
        with self.ws.transaction():
            self._require(job_id)
            if self.ws.events.get_by_idem(idem) is not None:
                return False
            self.ws.commit(
                NewEvent(
                    type=xev.JOB_RECEIPT_RECORDED,
                    actor=Actor.system("server"),
                    subject=job_id,
                    data=dict(receipt),
                    idem=idem,
                )
            )
        return True

    def attach_workflow(self, job_id: str, workflow_id: str) -> None:
        """Record the DBOS workflow id running the job."""
        with self.ws.transaction():
            record = self._require(job_id)
            if record.workflow_id == workflow_id:
                return
            self.ws.commit(
                NewEvent(
                    type=xev.JOB_WORKFLOW_ATTACHED,
                    actor=Actor.system("server"),
                    subject=job_id,
                    data={"workflow_id": workflow_id},
                )
            )

    # --- reports ------------------------------------------------------------------------------
    def report_path(self, job_id: str) -> Path:
        """Absolute path of the job's report (``direction/reports/<job>.md``); raises
        :class:`ReportNotFound` when no report was generated yet."""
        record = self._require(job_id)
        rel = record.report_path
        if not rel:
            raise ReportNotFound(f"job {job_id} has no report yet", details={"job_id": job_id})
        path = self.ws.paths.resolve_inside(rel)
        if not path.is_file():
            raise ReportNotFound(f"the report of job {job_id} is missing", details={"job_id": job_id})
        return path

    def report_markdown(self, job_id: str) -> str:
        """Markdown of the job's report (``GET /jobs/{jid}/report``)."""
        return self.report_path(job_id).read_text(encoding="utf-8")
