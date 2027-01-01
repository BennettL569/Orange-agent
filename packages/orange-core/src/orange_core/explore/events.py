"""Projection slices of the exploration engine (ARCHITECTURE.md §4: ``direction.*``, ``job.*``,
``memory.*`` and ``report.*`` are owned by explore).

Event types (``subject`` in brackets)::

    direction.set                    [direction]  {text_sha256, chars, previous_sha256, source?: hand_edit}
    direction.analyzed               [direction]  {text_sha256, kind: coarse|detailed, missing: [item],
                                                   checklist: [{item, present, value, evidence}],
                                                   summary, questions: {item: Q-id}, job_id}
    direction.scanned                [direction]  {text_sha256, subdirections: [{id, title, summary, heat,
                                                   competition, compute_need, venue_match, key_works,
                                                   datasets, open_problems}], question_id, job_id,
                                                   queries: [str], works: int, dropped_keys: [str]}
    direction.subdirections_selected [direction]  {selected: [id], question_id, source: user|answer}
    direction.clarified              [direction]  {item, question_id, answer, category}
    direction.question_reasked       [direction]  {item: scope|<checklist item>, question_id,
                                                   previous_question_id, job_id, reason}
                                                  (the scope / clarification question was cancelled
                                                   or answered without naming a sub-direction; the
                                                   new question replaces it)
    job.created                      [J0001]      {display_id, kind, params, workspace_id}
    job.state_changed                [J0001]      {from, to, reason?, error?}
    job.progress                     [J0001]      {progress: {round, max_rounds, phase, agents, ...}, state?}
    job.control_requested            [J0001]      {control: run|pause|cancel, previous}
    job.workflow_attached            [J0001]      {workflow_id}
    memory.finding_added             [J0001|None] {text, kind, job_id, round, point_id?, data}
    report.generated                 [J0001]      {path, sha256, job_id, points, kind}

``direction.revision`` counts the user's edits (``direction.set`` + ``direction.subdirections_selected``);
agent results (analysis, scan, clarifications) never change it, so a user's PUT is not refused
because an agent finished something in the meantime. :class:`~orange_core.explore.direction.DirectionService`
adds one more when ``direction/direction.md`` was edited by hand (file authority, plan §5.1).

Reducers are pure and tolerant: malformed data is ignored, never raised.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from orange_core.events import EntityRow, Event, register_slice

__all__ = [
    "DIRECTION_ANALYZED",
    "DIRECTION_CLARIFIED",
    "DIRECTION_QUESTION_REASKED",
    "DIRECTION_SCANNED",
    "DIRECTION_SET",
    "DIRECTION_SUBDIRECTIONS_SELECTED",
    "DIRECTION_SUBJECT",
    "EVENT_TYPES",
    "JOB_CONTROL_REQUESTED",
    "JOB_CREATED",
    "JOB_PROGRESS",
    "JOB_STATE_CHANGED",
    "JOB_WORKFLOW_ATTACHED",
    "MEMORY_FINDING_ADDED",
    "REPORT_GENERATED",
    "DirectionState",
    "Finding",
    "JobRecord",
    "JobsState",
    "MemoryState",
    "ReportsState",
]

log = logging.getLogger(__name__)

DIRECTION_SUBJECT = "direction"

DIRECTION_SET = "direction.set"
DIRECTION_ANALYZED = "direction.analyzed"
DIRECTION_SCANNED = "direction.scanned"
DIRECTION_SUBDIRECTIONS_SELECTED = "direction.subdirections_selected"
DIRECTION_CLARIFIED = "direction.clarified"
DIRECTION_QUESTION_REASKED = "direction.question_reasked"
JOB_CREATED = "job.created"
JOB_STATE_CHANGED = "job.state_changed"
JOB_PROGRESS = "job.progress"
JOB_CONTROL_REQUESTED = "job.control_requested"
JOB_WORKFLOW_ATTACHED = "job.workflow_attached"
JOB_RECEIPT_RECORDED = "job.receipt_recorded"
MEMORY_FINDING_ADDED = "memory.finding_added"
REPORT_GENERATED = "report.generated"

EVENT_TYPES: tuple[str, ...] = (
    DIRECTION_SET,
    DIRECTION_ANALYZED,
    DIRECTION_SCANNED,
    DIRECTION_SUBDIRECTIONS_SELECTED,
    DIRECTION_CLARIFIED,
    DIRECTION_QUESTION_REASKED,
    JOB_CREATED,
    JOB_STATE_CHANGED,
    JOB_PROGRESS,
    JOB_CONTROL_REQUESTED,
    JOB_WORKFLOW_ATTACHED,
    MEMORY_FINDING_ADDED,
    REPORT_GENERATED,
)


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _str_list(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


# ============================================================================================
# direction
# ============================================================================================


@dataclass
class DirectionState:
    """State of the ``direction`` slice (one direction per workspace)."""

    revision: int = 0
    """+1 per ``direction.set`` and ``direction.subdirections_selected`` (user edits)."""
    set_count: int = 0
    text_sha256: str | None = None
    """sha256 of the text recorded by the last ``direction.set``."""
    updated_at: datetime | None = None
    updated_seq: int | None = None
    analysis: dict[str, Any] | None = None
    """Data of the latest ``direction.analyzed`` (+ ``seq``, ``ts``)."""
    scan: dict[str, Any] | None = None
    """Data of the latest ``direction.scanned`` (+ ``seq``, ``ts``)."""
    selected: list[str] = field(default_factory=list)
    """Sub-direction ids selected after the latest scan."""
    selection: dict[str, Any] | None = None
    """Data of the latest ``direction.subdirections_selected`` (+ ``seq``, ``ts``, ``scan_seq``)."""
    clarifications: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Checklist item → ``{item, question_id, answer, category, ts, text_sha256}``."""


def _on_direction_set(state: DirectionState, event: Event) -> None:
    # earlier clarification answers are kept on a new text (they describe the user's intent); each
    # entry records the text it answered (``text_sha256``)
    state.set_count += 1
    state.revision += 1
    state.text_sha256 = _str(event.data.get("text_sha256"))
    state.updated_at = event.ts
    state.updated_seq = event.seq


def _on_direction_analyzed(state: DirectionState, event: Event) -> None:
    data = copy.deepcopy(event.data)
    if data.get("kind") not in ("coarse", "detailed"):
        log.warning("ignoring direction.analyzed #%d with kind %r", event.seq, data.get("kind"))
        return
    data["missing"] = _str_list(data.get("missing"))
    data["checklist"] = [c for c in data.get("checklist") or [] if isinstance(c, dict) and c.get("item")]
    data["seq"] = event.seq
    data["ts"] = event.ts.isoformat()
    state.analysis = data


def _on_direction_scanned(state: DirectionState, event: Event) -> None:
    data = copy.deepcopy(event.data)
    subs = [s for s in data.get("subdirections") or [] if isinstance(s, dict) and _str(s.get("id"))]
    data["subdirections"] = subs
    data["seq"] = event.seq
    data["ts"] = event.ts.isoformat()
    state.scan = data
    state.selected = []  # a new scan replaces the earlier proposals; the user selects again
    state.selection = None


def _on_subdirections_selected(state: DirectionState, event: Event) -> None:
    selected = _str_list(event.data.get("selected"))
    known = {s["id"] for s in (state.scan or {}).get("subdirections", [])}
    state.selected = [s for s in dict.fromkeys(selected) if not known or s in known]
    state.selection = {
        **copy.deepcopy(event.data),
        "selected": list(state.selected),
        "seq": event.seq,
        "ts": event.ts.isoformat(),
        "scan_seq": (state.scan or {}).get("seq"),
    }
    state.revision += 1
    state.updated_at = event.ts
    state.updated_seq = event.seq


def _on_direction_clarified(state: DirectionState, event: Event) -> None:
    item = _str(event.data.get("item"))
    if item is None:
        return
    state.clarifications[item] = {
        "item": item,
        "question_id": _str(event.data.get("question_id")),
        "answer": str(event.data.get("answer") or ""),
        "category": _str(event.data.get("category")),
        "ts": event.ts.isoformat(),
        "text_sha256": state.text_sha256,
    }


def _on_direction_question_reasked(state: DirectionState, event: Event) -> None:
    item = _str(event.data.get("item"))
    qid = _str(event.data.get("question_id"))
    if item is None or qid is None:
        return
    previous = _str(event.data.get("previous_question_id"))
    if item == "scope":
        if state.scan is not None and _str(state.scan.get("question_id")) == previous:
            state.scan["question_id"] = qid
        return
    if state.analysis is None:
        return
    questions = state.analysis.get("questions")
    if not isinstance(questions, dict):
        questions = {}
        state.analysis["questions"] = questions
    if _str(questions.get(item)) == previous:
        questions[item] = qid


def _direction_rows(state: DirectionState) -> Iterator[EntityRow]:
    if state.set_count or state.analysis or state.scan:
        yield EntityRow(
            kind="direction",
            id=DIRECTION_SUBJECT,
            status=(state.analysis or {}).get("kind"),
            revision=state.revision,
            data={
                "text_sha256": state.text_sha256,
                "missing": list((state.analysis or {}).get("missing", [])),
                "subdirections": len((state.scan or {}).get("subdirections", [])),
                "selected": list(state.selected),
            },
            updated_seq=state.updated_seq,
        )


register_slice(
    "direction",
    initial=DirectionState,
    reducers={
        DIRECTION_SET: _on_direction_set,
        DIRECTION_ANALYZED: _on_direction_analyzed,
        DIRECTION_SCANNED: _on_direction_scanned,
        DIRECTION_SUBDIRECTIONS_SELECTED: _on_subdirections_selected,
        DIRECTION_CLARIFIED: _on_direction_clarified,
        DIRECTION_QUESTION_REASKED: _on_direction_question_reasked,
    },
    entity_rows=_direction_rows,
)


# ============================================================================================
# jobs
# ============================================================================================


@dataclass
class JobRecord:
    """One background job (``J0001``) as projected from ``job.*`` events."""

    id: str
    kind: str
    workspace_id: str | None = None
    state: str = "pending"
    params: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    reason: str | None = None
    control: str = "run"
    resumes: int = 0
    """Number of ``run`` control requests (resume after pause); part of every idempotency key, so a
    resumed job never collides with the events of an earlier attempt."""
    workflow_id: str | None = None
    resumed_at: datetime | None = None
    """Time of the last resume, until the run that it starts is attached or the job is paused again."""
    report_path: str | None = None
    rounds_completed: int = 0
    created_seq: int = 0
    updated_seq: int = 0
    revision: int = 0
    contract: dict[str, Any] | None = None
    """``{version, acceptance_criteria}`` recorded at creation (``orange_core.explore.acceptance``)."""
    receipt: dict[str, Any] | None = None
    """The verification receipt (``job.receipt_recorded``) once the job ended."""
    created_by: dict[str, Any] | None = None
    """The actor of ``job.created`` (``{kind, id}``)."""
    delegation: dict[str, Any] | None = None
    """Who delegated the job: ``{via: user|chat|auto_verify|answer|api, conversation_id?, question_id?,
    parent_job_id?}`` (delegation ledger)."""


@dataclass
class JobsState:
    jobs: dict[str, JobRecord] = field(default_factory=dict)

    def get(self, job_id: str) -> JobRecord | None:
        return self.jobs.get(job_id)


def _touch(record: JobRecord, event: Event) -> None:
    record.updated_at = event.ts
    record.updated_seq = event.seq
    record.revision += 1


def _on_job_created(state: JobsState, event: Event) -> None:
    job_id = event.subject or _str(event.data.get("display_id"))
    if not job_id or job_id in state.jobs:
        return
    params = event.data.get("params")
    contract = event.data.get("contract")
    delegation = event.data.get("delegation")
    state.jobs[job_id] = JobRecord(
        id=job_id,
        kind=str(event.data.get("kind") or "explore"),
        workspace_id=_str(event.data.get("workspace_id")),
        params=copy.deepcopy(params) if isinstance(params, dict) else {},
        created_at=event.ts,
        updated_at=event.ts,
        created_seq=event.seq,
        updated_seq=event.seq,
        contract=copy.deepcopy(contract) if isinstance(contract, dict) else None,
        created_by={"kind": event.actor.kind, "id": event.actor.id},
        delegation=copy.deepcopy(delegation) if isinstance(delegation, dict) else None,
    )


def _job(state: JobsState, event: Event) -> JobRecord | None:
    return state.jobs.get(event.subject or "")


def _on_job_state_changed(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    to = _str(event.data.get("to"))
    if record is None or to is None:
        return
    record.state = to
    record.reason = _str(event.data.get("reason"))
    record.error = _str(event.data.get("error"))
    if to == "paused":
        record.resumed_at = None
    # ``control`` is left alone: a pause / cancel requested while the job was pending or waiting for
    # an answer must survive the job becoming ``running`` (only ``job.control_requested`` changes it)
    _touch(record, event)


def _on_job_progress(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    progress = event.data.get("progress")
    if record is None or not isinstance(progress, dict):
        return
    record.progress = copy.deepcopy(progress)
    done = progress.get("rounds_completed")
    if isinstance(done, int) and not isinstance(done, bool) and done > record.rounds_completed:
        record.rounds_completed = done
    _touch(record, event)


def _on_job_control(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    control = _str(event.data.get("control"))
    if record is None or control not in ("run", "pause", "cancel"):
        return
    record.control = control
    if control == "run":
        record.resumes += 1
        if record.state in ("paused", "orphaned"):  # else a pause was withdrawn: no new run
            record.resumed_at = event.ts
    _touch(record, event)


def _on_job_workflow(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    if record is None:
        return
    record.workflow_id = _str(event.data.get("workflow_id"))
    record.resumed_at = None
    _touch(record, event)


def _on_job_receipt(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    if record is None:
        return
    record.receipt = copy.deepcopy(dict(event.data))
    _touch(record, event)


def _on_report_for_job(state: JobsState, event: Event) -> None:
    record = _job(state, event)
    if record is None:
        return
    record.report_path = _str(event.data.get("path"))
    _touch(record, event)


def _job_rows(state: JobsState) -> Iterator[EntityRow]:
    for record in state.jobs.values():
        yield EntityRow(
            kind="job",
            id=record.id,
            status=record.state,
            revision=record.revision,
            data={
                "kind": record.kind,
                "control": record.control,
                "phase": record.progress.get("phase"),
                "round": record.progress.get("round"),
                "report_path": record.report_path,
                "via": (record.delegation or {}).get("via"),
                "receipt_passed": (record.receipt or {}).get("passed"),
            },
            updated_seq=record.updated_seq,
        )


register_slice(
    "jobs",
    initial=JobsState,
    reducers={
        JOB_CREATED: _on_job_created,
        JOB_STATE_CHANGED: _on_job_state_changed,
        JOB_PROGRESS: _on_job_progress,
        JOB_CONTROL_REQUESTED: _on_job_control,
        JOB_WORKFLOW_ATTACHED: _on_job_workflow,
        JOB_RECEIPT_RECORDED: _on_job_receipt,
        REPORT_GENERATED: _on_report_for_job,
    },
    entity_rows=_job_rows,
)


# ============================================================================================
# findings memory
# ============================================================================================


@dataclass
class Finding:
    """One deterministic lesson recorded during exploration (plan §5.5 findings memory)."""

    seq: int
    text: str
    kind: str
    job_id: str | None
    round: int | None
    point_id: str | None
    ts: datetime
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class MemoryState:
    findings: list[Finding] = field(default_factory=list)

    def latest(self, n: int = 20) -> list[Finding]:
        return list(self.findings[-n:]) if n > 0 else []


def _on_finding(state: MemoryState, event: Event) -> None:
    text = _str(event.data.get("text"))
    if text is None:
        return
    rnd = event.data.get("round")
    data = event.data.get("data")
    state.findings.append(
        Finding(
            seq=event.seq,
            text=text,
            kind=str(event.data.get("kind") or "note"),
            job_id=_str(event.data.get("job_id")),
            round=rnd if isinstance(rnd, int) and not isinstance(rnd, bool) else None,
            point_id=_str(event.data.get("point_id")),
            ts=event.ts,
            data=copy.deepcopy(data) if isinstance(data, dict) else {},
        )
    )


register_slice("memory", initial=MemoryState, reducers={MEMORY_FINDING_ADDED: _on_finding})


# ============================================================================================
# reports
# ============================================================================================


@dataclass
class ReportsState:
    reports: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Job id → ``{path, sha256, points, kind, ts, seq}`` of its latest report."""


def _on_report(state: ReportsState, event: Event) -> None:
    job_id = event.subject or _str(event.data.get("job_id"))
    path = _str(event.data.get("path"))
    if not job_id or path is None:
        return
    state.reports[job_id] = {
        **copy.deepcopy(event.data),
        "path": path,
        "ts": event.ts.isoformat(),
        "seq": event.seq,
    }


def _report_rows(state: ReportsState) -> Iterator[EntityRow]:
    for job_id, report in state.reports.items():
        yield EntityRow(
            kind="report",
            id=job_id,
            status="generated",
            data={"path": report.get("path"), "points": report.get("points")},
            updated_seq=report.get("seq"),
        )


register_slice(
    "report", initial=ReportsState, reducers={REPORT_GENERATED: _on_report}, entity_rows=_report_rows
)

from orange_core.explore.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
