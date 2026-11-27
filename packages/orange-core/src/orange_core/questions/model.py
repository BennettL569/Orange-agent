"""Value types of the ask-don't-guess inbox (plan §1.2 R6, §5.6).

* :class:`Question` — a typed question for the user (inbox entry). ``blocking`` is always computed by
  :func:`orange_core.questions.rules.is_blocking`; no agent output ever sets it.
* :class:`Assumption` — a non-blocking gap an agent filled itself. It always carries a
  :class:`Basis` (a paper, an earlier answer, a setting or a user note); assumptions without a basis
  are refused (:class:`~orange_core.questions.service.AssumptionNotAllowed`).

Display ids: questions are ``Q0001``…, assumptions ``A0001``….
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orange_core.clock import format_ts, parse_ts
from orange_core.ids import format_display_id
from orange_core.jobs import Answer
from orange_core.runtime_api import QuestionCategory

__all__ = [
    "ASSUMPTION_PREFIX",
    "QUESTION_PREFIX",
    "AskPolicy",
    "Assumption",
    "Basis",
    "BasisKind",
    "InboxSummary",
    "Question",
    "QuestionCategory",
    "QuestionStatus",
    "event_time",
    "normalize_display_id",
    "normalize_option",
    "normalize_text",
]

QUESTION_PREFIX = "Q"
ASSUMPTION_PREFIX = "A"


class AskPolicy(StrEnum):
    """``[points] ask_policy`` in ``orange.toml`` (plan §5.6)."""

    BALANCED = "balanced"
    """Default: the hard-coded blocking rule decides what must be asked."""
    STRICT = "strict"
    """Every gap becomes a (blocking) question; no assumptions are allowed."""


class QuestionStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    CANCELLED = "cancelled"


class BasisKind(StrEnum):
    """Where a non-blocking assumption comes from (plan §5.6: "来源文献，或者你以前的某次回答")."""

    PAPER = "paper"  # ref: doi:/arxiv:/openalex:/dblp: key or a local reference id
    PRIOR_ANSWER = "prior_answer"  # ref: the answered question id, e.g. "Q0003"
    CONFIG = "config"  # ref: dotted orange.toml key, e.g. "mve.wall_clock_hours"
    USER_NOTE = "user_note"  # ref: file / note the user wrote, e.g. "ORANGE.md#preferences"


class Basis(BaseModel):
    """The evidence a non-blocking assumption rests on."""

    model_config = ConfigDict(frozen=True)

    kind: BasisKind
    ref: str = Field(min_length=1)
    quote: str | None = None

    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("basis.ref must not be blank")
        return v

    @field_validator("quote")
    @classmethod
    def _quote(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None


class Question(BaseModel):
    """An inbox question. Projected from ``question.*`` events; never edited in place by callers
    (the service hands out copies)."""

    id: str
    """Display id, e.g. ``Q0001`` (also the event subject)."""
    text: str
    why: str = ""
    """Why the user is being asked (written by the asker)."""
    options: list[str] = Field(default_factory=list)
    category: QuestionCategory = QuestionCategory.OTHER
    blocking: bool = True
    """Computed by :func:`orange_core.questions.rules.is_blocking` when the question was created."""
    point_id: str | None = None
    job_id: str | None = None
    """Job that asked first."""
    job_ids: list[str] = Field(default_factory=list)
    """Jobs still waiting for this question (``job_id`` first; others joined by re-asking it; a job
    leaves the list when it is cancelled while the question stays open — ``question.released``)."""
    has_direct_asker: bool = False
    """Someone outside any job (the user, a foreground session) asked this question. Cancelling a
    job (:meth:`~orange_core.questions.QuestionService.cancel_open` with ``job_id``) then never
    cancels it: that asker still wants the answer."""
    stage: str | None = None
    asked_by: str = "user"
    """Agent role that asked, or ``user``."""
    status: QuestionStatus = QuestionStatus.OPEN
    answer: str | None = None
    option_index: int | None = None
    """0-based index into :attr:`options` (displayed 1-based)."""
    answered_by: str | None = None
    """``user`` for answers given by the user, else the agent role / system component."""
    created_at: datetime | None = None
    answered_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    cancelled_by: str | None = None
    last_reminded_at: datetime | None = None
    reminder_count: int = 0
    revision: int = 1
    """+1 on answer / cancel (reminders do not change the revision)."""
    ask_policy: AskPolicy = AskPolicy.BALANCED
    """Policy in force when the question was created (explains ``blocking``)."""

    @property
    def display_id(self) -> str:
        return self.id

    @property
    def is_open(self) -> bool:
        return self.status == QuestionStatus.OPEN

    @property
    def chosen_option(self) -> str | None:
        if self.option_index is None or not 0 <= self.option_index < len(self.options):
            return None
        return self.options[self.option_index]

    def to_job_answer(self) -> Answer | None:
        """The :class:`orange_core.jobs.Answer` delivered to a waiting job (``None`` unless answered)."""
        if self.status != QuestionStatus.ANSWERED or self.answer is None:
            return None
        return Answer(
            question_id=self.id,
            answer=self.answer,
            option_index=self.option_index,
            answered_by=self.answered_by or "user",
        )


class Assumption(BaseModel):
    """A recorded non-blocking assumption (always with a basis)."""

    id: str
    """Display id, e.g. ``A0001``."""
    text: str
    category: QuestionCategory
    basis: Basis
    point_id: str | None = None
    job_id: str | None = None
    created_at: datetime | None = None
    recorded_by: str = "user"

    @property
    def display_id(self) -> str:
        return self.id


class InboxSummary(BaseModel):
    """Counts for the inbox header / workspace summary."""

    open: int = 0
    open_blocking: int = 0
    answered: int = 0
    cancelled: int = 0
    assumptions: int = 0
    reminders_due: int = 0

    @property
    def open_non_blocking(self) -> int:
        return self.open - self.open_blocking


# --- helpers ----------------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_TRAILING_PUNCT = " \t\r\n?？.。!！:：;；,，、…"
_LOOSE_ID_RE = re.compile(r"^(?P<prefix>[A-Za-z]{1,3})?(?P<number>\d{1,9})$")


def normalize_text(text: str) -> str:
    """Comparison key for de-duplicating questions: NFKC, case-folded, whitespace collapsed,
    trailing punctuation (``?``, ``？``, ``.``, ``。`` …) removed."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    collapsed = _WS_RE.sub(" ", folded).strip()
    return collapsed.rstrip(_TRAILING_PUNCT).strip()


def normalize_option(text: str) -> str:
    """Comparison key for answer options: NFKC, whitespace collapsed and stripped. Case and
    punctuation are kept (``mAP`` and ``MAP`` are different metrics)."""
    return _WS_RE.sub(" ", unicodedata.normalize("NFKC", text)).strip()


def event_time(dt: datetime) -> datetime:
    """``dt`` as stored in event data: aware UTC at millisecond precision (naive means UTC, as
    everywhere in :mod:`orange_core.clock`). Compare caller-supplied times with stored ones in this form."""
    return parse_ts(format_ts(dt))


def normalize_display_id(value: str, prefix: str = QUESTION_PREFIX) -> str:
    """Accept ``Q0003``, ``q3``, ``Q3`` or ``3`` and return ``Q0003``; raises ``ValueError`` otherwise."""
    m = _LOOSE_ID_RE.match(value.strip())
    if m is None:
        raise ValueError(f"not a {prefix} id: {value!r}")
    given = m.group("prefix")
    if given is not None and given.upper() != prefix:
        raise ValueError(f"not a {prefix} id: {value!r}")
    return format_display_id(prefix, int(m.group("number")))
