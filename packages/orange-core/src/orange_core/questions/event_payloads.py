"""Payload models of the ``question.*``, ``assumption.*`` and ``approval.*`` events.

Registered when :mod:`orange_core.questions.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from orange_core.events.payloads import register_payload
from orange_core.questions.model import Basis

__all__ = [
    "ApprovalReviewedData",
    "AssumptionRecordedData",
    "QuestionAnsweredData",
    "QuestionCancelledData",
    "QuestionCreatedData",
    "QuestionReaskedData",
    "QuestionReleasedData",
    "QuestionRemindedData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class QuestionCreatedData(BaseModel):
    """``data`` of ``question.created``."""

    model_config = _CONFIG

    display_id: str
    """Question id (``Q0003``)."""
    text: str
    why: str
    options: list[str]
    """Plain-text options (no numbering prefixes)."""
    category: str
    """Question category (a ``QuestionCategory`` value; unknown reads as ``other``)."""
    blocking: bool
    """Whether a job waits for the answer."""
    point_id: str | None = None
    job_id: str | None = None
    stage: str | None = None
    asked_by: str
    """Role or ``user``."""
    ask_policy: str
    """``balanced`` / ``strict``."""


class QuestionReaskedData(BaseModel):
    """``data`` of ``question.reasked`` (the same open question asked again)."""

    model_config = _CONFIG

    job_id: str | None = None
    """The job joining, or ``None`` for a job-less direct asker."""
    asked_by: str
    point_id: str | None = None
    blocking: bool


class QuestionAnsweredData(BaseModel):
    """``data`` of ``question.answered``."""

    model_config = _CONFIG

    answer: str
    option_index: int | None = None
    answered_by: str
    point_id: str | None = None
    job_id: str | None = None
    """The first asking job."""
    job_ids: list[str]
    """Every job waiting for the answer."""
    blocking: bool


class QuestionCancelledData(BaseModel):
    """``data`` of ``question.cancelled``."""

    model_config = _CONFIG

    reason: str | None = None
    cancelled_by: str
    point_id: str | None = None
    job_id: str | None = None
    job_ids: list[str]
    blocking: bool


class QuestionReleasedData(BaseModel):
    """``data`` of ``question.released`` (a cancelled job stops waiting; the question stays open)."""

    model_config = _CONFIG

    job_id: str
    """The released job."""
    reason: str | None = None
    released_by: str
    point_id: str | None = None
    job_ids: list[str]
    """The remaining waiting jobs."""
    blocking: bool


class QuestionRemindedData(BaseModel):
    """``data`` of ``question.reminded``."""

    model_config = _CONFIG

    reminded_at: str
    """Canonical timestamp of the reminder."""
    reminder_count: int
    point_id: str | None = None
    job_id: str | None = None
    job_ids: list[str]
    blocking: bool


class AssumptionRecordedData(BaseModel):
    """``data`` of ``assumption.recorded``."""

    model_config = _CONFIG

    display_id: str
    """Assumption id (``A0001``)."""
    text: str
    category: str
    basis: Basis
    """The evidence the assumption rests on."""
    point_id: str | None = None
    job_id: str | None = None
    recorded_by: str


class ApprovalReviewedData(BaseModel):
    """``data`` of ``approval.reviewed`` (audit only; the chat approval reviewer's verdict)."""

    model_config = _CONFIG

    tool: str
    resource: str
    """The resource the tool acts on (``*`` for an unknown tool)."""
    approve: bool
    reason: str
    model: str | None = None
    """The served model that judged."""
    conversation_id: str | None = None
    tool_call_id: str | None = None


def register_payloads() -> None:
    from orange_core.questions import events as ev

    register_payload(ev.QUESTION_CREATED, QuestionCreatedData)
    register_payload(ev.QUESTION_REASKED, QuestionReaskedData)
    register_payload(ev.QUESTION_ANSWERED, QuestionAnsweredData)
    register_payload(ev.QUESTION_CANCELLED, QuestionCancelledData)
    register_payload(ev.QUESTION_RELEASED, QuestionReleasedData)
    register_payload(ev.QUESTION_REMINDED, QuestionRemindedData)
    register_payload(ev.ASSUMPTION_RECORDED, AssumptionRecordedData)
    register_payload(ev.APPROVAL_REVIEWED, ApprovalReviewedData)
