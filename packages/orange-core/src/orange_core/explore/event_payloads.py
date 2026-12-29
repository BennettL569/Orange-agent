"""Payload models of the exploration events (``direction.*``, ``job.*``, ``memory.*``, ``report.*``).

Registered when :mod:`orange_core.explore.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel

from orange_core.events.payloads import register_payload
from orange_core.jobs import JobState

__all__ = [
    "AgentActivityData",
    "DirectionAnalyzedData",
    "DirectionChecklistItemData",
    "DirectionClarifiedData",
    "DirectionQuestionReaskedData",
    "DirectionScannedData",
    "DirectionSetData",
    "DirectionSubdirectionsSelectedData",
    "DraftDuplicateData",
    "JobControlRequestedData",
    "JobCreatedData",
    "JobCriterionData",
    "JobDelegationData",
    "JobProgressData",
    "JobProgressEnvelope",
    "JobProgressSnapshot",
    "JobReceiptRecordedData",
    "JobStateChangedData",
    "JobWorkflowAttachedData",
    "MemoryFindingAddedData",
    "ReceiptCriterionData",
    "ReportGeneratedData",
    "SubDirectionData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class DirectionSetData(BaseModel):
    """``data`` of ``direction.set``."""

    model_config = _CONFIG

    text_sha256: str | None = None
    """SHA-256 of the direction text (``None`` when blank)."""
    chars: int
    previous_sha256: str | None = None
    source: Literal["hand_edit"] | None = None
    """Only set when the text was edited by hand outside the API."""


class DirectionChecklistItemData(BaseModel):
    """One item of the direction analysis checklist."""

    model_config = _CONFIG

    item: str
    present: bool = False
    value: str | None = None
    evidence: str | None = None


class DirectionAnalyzedData(BaseModel):
    """``data`` of ``direction.analyzed``."""

    model_config = _CONFIG

    text_sha256: str | None = None
    kind: Literal["coarse", "detailed"]
    missing: list[str] = Field(default_factory=list)
    checklist: list[DirectionChecklistItemData] = Field(default_factory=list)
    summary: str | None = None
    questions: dict[str, str] = Field(default_factory=dict)
    """Checklist item → question id."""
    job_id: str | None = None


class SubDirectionData(BaseModel):
    """One proposed sub-direction of a domain scan."""

    model_config = _CONFIG

    id: str
    title: str = ""
    summary: str = ""
    heat: str | None = None
    competition: str | None = None
    compute_need: str | None = None
    venue_match: str | None = None
    key_works: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    open_problems: list[str] = Field(default_factory=list)


class DirectionScannedData(BaseModel):
    """``data`` of ``direction.scanned``."""

    model_config = _CONFIG

    text_sha256: str | None = None
    subdirections: list[SubDirectionData] = Field(default_factory=list)
    question_id: str | None = None
    job_id: str | None = None
    queries: list[str] = Field(default_factory=list)
    works: int = 0
    """Number of works retrieved (a count)."""
    dropped_keys: list[str] = Field(default_factory=list)


class DirectionSubdirectionsSelectedData(BaseModel):
    """``data`` of ``direction.subdirections_selected``."""

    model_config = _CONFIG

    selected: list[str]
    question_id: str | None = None
    source: Literal["user", "answer"]
    answer: str | None = None
    """The raw answer text, only when ``source`` is ``answer``."""


class DirectionClarifiedData(BaseModel):
    """``data`` of ``direction.clarified``."""

    model_config = _CONFIG

    item: str
    """Checklist item or ``note:<question id>``."""
    question_id: str | None = None
    answer: str = ""
    category: str | None = None
    question: str | None = None
    """The question text (only the sync variant carries it)."""


class DirectionQuestionReaskedData(BaseModel):
    """``data`` of ``direction.question_reasked``."""

    model_config = _CONFIG

    item: str
    """``scope`` or a checklist item."""
    question_id: str
    previous_question_id: str | None = None
    job_id: str | None = None
    reason: str | None = None
    """``unclear_answer`` / ``not_answerable``."""


class JobCriterionData(BaseModel):
    """One acceptance criterion of a job contract."""

    model_config = _CONFIG

    id: str
    description_key: str = ""


class JobContractData(BaseModel):
    """The acceptance contract recorded at job creation."""

    model_config = _CONFIG

    version: int = 1
    acceptance_criteria: list[JobCriterionData] = Field(default_factory=list)


class JobDelegationData(BaseModel):
    """Who delegated a job (the delegation ledger)."""

    model_config = _CONFIG

    via: str
    """``user`` / ``chat`` / ``auto_verify`` / ``auto_assess`` / ``answer`` / ``api``."""
    conversation_id: str | None = None
    question_id: str | None = None
    parent_job_id: str | None = None


class JobCreatedData(BaseModel):
    """``data`` of ``job.created``."""

    model_config = _CONFIG

    display_id: str
    """Job id (``J0001``)."""
    kind: str
    """The job kind (a ``JobKind`` value)."""
    params: dict[str, Any] = Field(default_factory=dict)
    workspace_id: str | None = None
    contract: JobContractData | None = None
    delegation: JobDelegationData | None = None


class JobStateChangedData(BaseModel):
    """``data`` of ``job.state_changed``."""

    model_config = _CONFIG

    from_: str | None = Field(default=None, alias="from")
    to: str
    reason: str | None = None
    error: str | None = None


class AgentActivityData(BaseModel):
    """One entry of ``progress.agents``."""

    model_config = _CONFIG

    role: str
    activity: str = ""
    activity_key: str = ""
    args: dict[str, str | int] = Field(default_factory=dict)


class DraftDuplicateData(BaseModel):
    """A duplicate found while importing points (draft job progress)."""

    model_config = _CONFIG

    title: str = ""
    duplicate_of: str = ""
    similarity: float = 0.0


class JobProgressSnapshot(BaseModel):
    """The progress object of a job (the ``progress`` of ``job.progress``, or a bare legacy payload)."""

    model_config = _CONFIG

    round: int = 0
    max_rounds: int = 0
    phase: str = ""
    agents: list[AgentActivityData] = Field(default_factory=list)
    points_added: int = 0
    points_dropped: int = 0
    rounds_completed: int = 0
    idle_rounds: int = 0
    verdict: str | None = None
    spent: float = 0.0
    budget: float | None = None
    currency: Literal["CNY", "USD"] | None = None
    open_questions: int = 0
    created: list[str] | None = None
    """Draft job: point ids an import created."""
    duplicates: list[DraftDuplicateData] | None = None
    outcomes: dict[str, str] | None = None
    truncated: bool | None = None
    hidden_text_removed: bool | None = None
    paper_id: str | None = None
    sections_total: int = 0
    sections_done: int = 0
    pairs_total: int = 0
    pairs_done: int = 0
    review_round: int | None = None
    open_blockers: int = 0
    verify_mode: Literal["auto", "manual"] | None = None
    """Explore job: ``[points] verify_mode`` captured for the running attempt."""


class JobProgressEnvelope(BaseModel):
    """``data`` of ``job.progress``: the progress object plus the job's state at write time."""

    model_config = _CONFIG

    progress: JobProgressSnapshot
    state: JobState | None = None


class JobProgressData(RootModel[JobProgressEnvelope | JobProgressSnapshot]):
    """``data`` of ``job.progress``: either ``{progress, state?}`` or a bare progress object (legacy)."""


class JobControlRequestedData(BaseModel):
    """``data`` of ``job.control_requested``."""

    model_config = _CONFIG

    control: Literal["run", "pause", "cancel"]
    previous: str = "run"


class JobWorkflowAttachedData(BaseModel):
    """``data`` of ``job.workflow_attached``."""

    model_config = _CONFIG

    workflow_id: str


class ReceiptCriterionData(BaseModel):
    """One checked criterion of a job's verification receipt."""

    model_config = _CONFIG

    id: str
    status: Literal["passed", "failed", "not_applicable", "error"]
    evidence: dict[str, Any] = Field(default_factory=dict)


class JobReceiptRecordedData(BaseModel):
    """``data`` of ``job.receipt_recorded`` (the receipt itself)."""

    model_config = _CONFIG

    contract_version: int = 1
    state: str
    criteria: list[ReceiptCriterionData] = Field(default_factory=list)
    passed: bool
    checked_at: str
    status: Literal["ok", "error"] = "ok"


class MemoryFindingAddedData(BaseModel):
    """``data`` of ``memory.finding_added``."""

    model_config = _CONFIG

    text: str
    kind: str = "note"
    job_id: str | None = None
    round: int | None = None
    point_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class ReportGeneratedData(BaseModel):
    """``data`` of ``report.generated``."""

    model_config = _CONFIG

    path: str
    sha256: str
    job_id: str
    points: int = 0
    kind: str = "explore"
    """``explore`` / ``write`` / ``review`` / ``cite_support``."""
    paper_id: str | None = None
    """Only writing / review / cite_support reports carry it."""


def register_payloads() -> None:
    from orange_core.explore import events as ev

    register_payload(ev.DIRECTION_SET, DirectionSetData)
    register_payload(ev.DIRECTION_ANALYZED, DirectionAnalyzedData)
    register_payload(ev.DIRECTION_SCANNED, DirectionScannedData)
    register_payload(ev.DIRECTION_SUBDIRECTIONS_SELECTED, DirectionSubdirectionsSelectedData)
    register_payload(ev.DIRECTION_CLARIFIED, DirectionClarifiedData)
    register_payload(ev.DIRECTION_QUESTION_REASKED, DirectionQuestionReaskedData)
    register_payload(ev.JOB_CREATED, JobCreatedData)
    register_payload(ev.JOB_STATE_CHANGED, JobStateChangedData)
    register_payload(ev.JOB_PROGRESS, JobProgressData)
    register_payload(ev.JOB_CONTROL_REQUESTED, JobControlRequestedData)
    register_payload(ev.JOB_WORKFLOW_ATTACHED, JobWorkflowAttachedData)
    register_payload(ev.JOB_RECEIPT_RECORDED, JobReceiptRecordedData)
    register_payload(ev.MEMORY_FINDING_ADDED, MemoryFindingAddedData)
    register_payload(ev.REPORT_GENERATED, ReportGeneratedData)
