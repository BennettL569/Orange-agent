"""Projection slice ``questions`` (questions + assumptions), ARCHITECTURE.md §4.

Event types owned here (``subject`` is always the display id)::

    question.created    subject=Q0003  data={display_id, text, why, options, category, blocking,
                                             point_id, job_id, stage, asked_by, ask_policy}
    question.reasked    subject=Q0003  data={job_id, asked_by, point_id, blocking}
                        (the same open question was asked again: a new job joins ``job_ids``, a
                        job-less asker sets ``has_direct_asker``; otherwise it only records ``idem``)
    question.released   subject=Q0003  data={job_id, reason, released_by, point_id, job_ids, blocking}
                        (a cancelled job stops waiting; the question stays open for the others —
                        ``job_ids`` lists the remaining ones)
    question.answered   subject=Q0003  data={answer, option_index, answered_by,
                                             point_id, job_id, job_ids, blocking}
    question.cancelled  subject=Q0003  data={reason, cancelled_by, point_id, job_id, job_ids, blocking}
    question.reminded   subject=Q0003  data={reminded_at, reminder_count, point_id, job_id, job_ids, blocking}
    assumption.recorded subject=A0001  data={display_id, text, category,
                                             basis: {kind, ref, quote}, point_id, job_id, recorded_by}

``point_id`` / ``job_id`` / ``job_ids`` / ``blocking`` are repeated on the follow-up events so other
slices and the server never need to look questions up: the points slice derives ``needs_input`` from
open blocking questions (see :mod:`orange_core.shared_types`); the server delivers an answer to every
job in ``job_ids`` that waits for it.

Reducers are tolerant: events for unknown questions, a second ``created`` for an existing id, an
answer to a question that is no longer open and unknown categories (→ ``other``) never raise.

Reducers never mutate a published :class:`Question`: they replace it with an updated copy, so a
reader outside the workspace lock (the server reading the inbox while a job asks) always sees a
whole question, never a half-applied answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from orange_core.clock import parse_ts
from orange_core.events import EntityRow, Event, register_slice
from orange_core.ids import DISPLAY_ID_RE
from orange_core.questions.model import (
    ASSUMPTION_PREFIX,
    AskPolicy,
    Assumption,
    Basis,
    Question,
    QuestionCategory,
    QuestionStatus,
    normalize_text,
)

__all__ = [
    "APPROVAL_REVIEWED",
    "ASSUMPTION_RECORDED",
    "EVENT_TYPES",
    "QUESTION_ANSWERED",
    "QUESTION_CANCELLED",
    "QUESTION_CREATED",
    "QUESTION_REASKED",
    "QUESTION_RELEASED",
    "QUESTION_REMINDED",
    "SLICE_NAME",
    "QuestionsState",
]

SLICE_NAME = "questions"

QUESTION_CREATED = "question.created"
QUESTION_REASKED = "question.reasked"
QUESTION_ANSWERED = "question.answered"
QUESTION_CANCELLED = "question.cancelled"
QUESTION_RELEASED = "question.released"
QUESTION_REMINDED = "question.reminded"
# Audit-only event: the inbox has no state to project for approval reviews.
APPROVAL_REVIEWED = "approval.reviewed"
ASSUMPTION_RECORDED = "assumption.recorded"

EVENT_TYPES: tuple[str, ...] = (
    QUESTION_CREATED,
    QUESTION_REASKED,
    QUESTION_ANSWERED,
    QUESTION_CANCELLED,
    QUESTION_RELEASED,
    QUESTION_REMINDED,
    ASSUMPTION_RECORDED,
)


@dataclass
class QuestionsState:
    """State of the ``questions`` slice (read it through :class:`~orange_core.questions.QuestionService`)."""

    questions: dict[str, Question] = field(default_factory=dict)
    assumptions: dict[str, Assumption] = field(default_factory=dict)
    max_assumption_number: int = 0
    """Highest ``A`` number seen (``assumption.recorded`` is not a ``*.created`` event, so the
    foundation ``counters`` slice does not count assumptions; allocation uses this instead)."""
    updated_seq: dict[str, int] = field(default_factory=dict)
    """Entity id → seq of the event that last changed it (exact ``state.db`` stamps)."""

    def open_questions(self) -> Iterator[Question]:
        """Open questions (iterates a snapshot: safe while another thread commits)."""
        return (q for q in tuple(self.questions.values()) if q.status == QuestionStatus.OPEN)

    def find_open_duplicate(
        self, text: str, point_id: str | None, *, blocking_only: bool = False
    ) -> Question | None:
        """The oldest open question with the same normalized text and the same ``point_id``
        (only blocking ones with ``blocking_only``)."""
        key = normalize_text(text)
        for q in self.open_questions():
            if blocking_only and not q.blocking:
                continue
            if q.point_id == point_id and normalize_text(q.text) == key:
                return q
        return None


# --- helpers ----------------------------------------------------------------------------------


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _category(value: Any) -> QuestionCategory:
    try:
        return QuestionCategory(value)
    except ValueError:
        return QuestionCategory.OTHER


def _policy(value: Any) -> AskPolicy:
    try:
        return AskPolicy(value)
    except ValueError:
        return AskPolicy.BALANCED


def _when(value: Any, default: datetime) -> datetime:
    if isinstance(value, str):
        try:
            return parse_ts(value)
        except ValueError:
            return default
    return default


def _subject(event: Event) -> str | None:
    subject = event.subject or event.data.get("display_id")
    return subject if isinstance(subject, str) and subject else None


def _option_index(value: Any, options: list[str]) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < len(options) else None


# --- reducers ---------------------------------------------------------------------------------


def _on_created(state: QuestionsState, event: Event) -> None:
    qid = _subject(event)
    if qid is None or qid in state.questions:
        return
    data = event.data
    raw_options = data.get("options") or []
    options = [str(o) for o in raw_options] if isinstance(raw_options, list) else []
    job_id = _str_or_none(data.get("job_id"))
    state.questions[qid] = Question(
        id=qid,
        text=str(data.get("text") or ""),
        why=str(data.get("why") or ""),
        options=options,
        category=_category(data.get("category")),
        blocking=bool(data.get("blocking", True)),
        point_id=_str_or_none(data.get("point_id")),
        job_id=job_id,
        job_ids=[job_id] if job_id else [],
        has_direct_asker=job_id is None,
        stage=_str_or_none(data.get("stage")),
        asked_by=str(data.get("asked_by") or event.actor.id),
        ask_policy=_policy(data.get("ask_policy")),
        status=QuestionStatus.OPEN,
        created_at=event.ts,
        revision=1,
    )
    state.updated_seq[qid] = event.seq


def _open_question(state: QuestionsState, event: Event) -> Question | None:
    """A private copy of the open question the event is about (``None`` if unknown or closed).
    Publish the changed copy with :func:`_publish`."""
    qid = _subject(event)
    if qid is None:
        return None
    q = state.questions.get(qid)
    if q is None or q.status != QuestionStatus.OPEN:
        return None
    return q.model_copy(deep=True)


def _publish(state: QuestionsState, q: Question, event: Event) -> None:
    """Swap in the updated question (one atomic dict assignment; readers see old or new, never half)."""
    state.questions[q.id] = q
    state.updated_seq[q.id] = event.seq


def _on_reasked(state: QuestionsState, event: Event) -> None:
    q = _open_question(state, event)
    if q is None:
        return
    job_id = _str_or_none(event.data.get("job_id"))
    if job_id:
        if job_id in q.job_ids:
            return
        q.job_ids.append(job_id)
    elif q.has_direct_asker:
        return  # only the idem key was recorded
    else:
        q.has_direct_asker = True
    _publish(state, q, event)


def _on_released(state: QuestionsState, event: Event) -> None:
    q = _open_question(state, event)
    if q is None:
        return
    job_id = _str_or_none(event.data.get("job_id"))
    if not job_id or job_id not in q.job_ids:
        return
    q.job_ids.remove(job_id)
    _publish(state, q, event)


def _on_answered(state: QuestionsState, event: Event) -> None:
    q = _open_question(state, event)
    if q is None:
        return
    data = event.data
    q.status = QuestionStatus.ANSWERED
    q.answer = str(data.get("answer") or "")
    q.option_index = _option_index(data.get("option_index"), q.options)
    q.answered_by = str(data.get("answered_by") or event.actor.id)
    q.answered_at = event.ts
    q.revision += 1
    _publish(state, q, event)


def _on_cancelled(state: QuestionsState, event: Event) -> None:
    q = _open_question(state, event)
    if q is None:
        return
    data = event.data
    q.status = QuestionStatus.CANCELLED
    q.cancel_reason = _str_or_none(data.get("reason"))
    q.cancelled_by = str(data.get("cancelled_by") or event.actor.id)
    q.cancelled_at = event.ts
    q.revision += 1
    _publish(state, q, event)


def _on_reminded(state: QuestionsState, event: Event) -> None:
    q = _open_question(state, event)
    if q is None:
        return
    q.last_reminded_at = _when(event.data.get("reminded_at"), event.ts)
    q.reminder_count += 1
    _publish(state, q, event)


def _on_assumption(state: QuestionsState, event: Event) -> None:
    aid = _subject(event)
    if aid is None or aid in state.assumptions:
        return
    data = event.data
    try:
        basis = Basis.model_validate(data.get("basis"))
    except ValidationError:
        return  # never written by this version (the service validates first); skip, don't crash
    state.assumptions[aid] = Assumption(
        id=aid,
        text=str(data.get("text") or ""),
        category=_category(data.get("category")),
        basis=basis,
        point_id=_str_or_none(data.get("point_id")),
        job_id=_str_or_none(data.get("job_id")),
        recorded_by=str(data.get("recorded_by") or event.actor.id),
        created_at=event.ts,
    )
    m = DISPLAY_ID_RE.match(aid)
    if m is not None and m.group("prefix") == ASSUMPTION_PREFIX:
        state.max_assumption_number = max(state.max_assumption_number, int(m.group("number")))
    state.updated_seq[aid] = event.seq


# --- state.db rows ----------------------------------------------------------------------------


def _rows(state: QuestionsState) -> Iterator[EntityRow]:
    for q in tuple(state.questions.values()):
        yield EntityRow(
            kind="question",
            id=q.id,
            status=q.status.value,
            revision=q.revision,
            data=q.model_dump(mode="json", exclude={"id", "status", "revision"}),
            updated_seq=state.updated_seq.get(q.id),
        )
    for a in tuple(state.assumptions.values()):
        yield EntityRow(
            kind="assumption",
            id=a.id,
            status="recorded",
            revision=1,
            data=a.model_dump(mode="json", exclude={"id"}),
            updated_seq=state.updated_seq.get(a.id),
        )


register_slice(
    SLICE_NAME,
    initial=QuestionsState,
    reducers={
        QUESTION_CREATED: _on_created,
        QUESTION_REASKED: _on_reasked,
        QUESTION_ANSWERED: _on_answered,
        QUESTION_CANCELLED: _on_cancelled,
        QUESTION_RELEASED: _on_released,
        QUESTION_REMINDED: _on_reminded,
        ASSUMPTION_RECORDED: _on_assumption,
    },
    entity_rows=_rows,
)

from orange_core.questions.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
