"""Ask-don't-guess inbox (plan §1.2 R6, §5.6).

* :mod:`~orange_core.questions.model` — :class:`Question`, :class:`Assumption`, :class:`Basis`, enums
* :mod:`~orange_core.questions.rules` — the hard-coded blocking rule (:func:`is_blocking`,
  :func:`may_assume`, :func:`classify_change`)
* :mod:`~orange_core.questions.service` — :class:`QuestionService` (ask / answer / cancel /
  assumptions / reminders)
* :mod:`~orange_core.questions.events` — the ``questions`` projection slice
* :mod:`~orange_core.questions.render` — localized text / Markdown rendering

Importing this package registers the ``questions`` slice.
"""

from __future__ import annotations

from orange_core.questions import events as events  # registers the slice
from orange_core.questions.events import QuestionsState
from orange_core.questions.model import (
    ASSUMPTION_PREFIX,
    QUESTION_PREFIX,
    AskPolicy,
    Assumption,
    Basis,
    BasisKind,
    InboxSummary,
    Question,
    QuestionCategory,
    QuestionStatus,
    event_time,
    normalize_display_id,
    normalize_option,
    normalize_text,
)
from orange_core.questions.rules import (
    BLOCKING_CATEGORIES,
    NON_BLOCKING_CATEGORIES,
    category_for_field,
    classify_change,
    is_blocking,
    may_assume,
)
from orange_core.questions.service import (
    DEFAULT_REMINDER_INTERVAL,
    AnswerForbidden,
    AssumptionNotAllowed,
    InvalidAnswer,
    InvalidQuestion,
    QuestionCancelForbidden,
    QuestionNotFound,
    QuestionNotOpen,
    QuestionService,
    strip_numbering,
)

__all__ = [
    "ASSUMPTION_PREFIX",
    "BLOCKING_CATEGORIES",
    "DEFAULT_REMINDER_INTERVAL",
    "NON_BLOCKING_CATEGORIES",
    "QUESTION_PREFIX",
    "AnswerForbidden",
    "AskPolicy",
    "Assumption",
    "AssumptionNotAllowed",
    "Basis",
    "BasisKind",
    "InboxSummary",
    "InvalidAnswer",
    "InvalidQuestion",
    "Question",
    "QuestionCancelForbidden",
    "QuestionCategory",
    "QuestionNotFound",
    "QuestionNotOpen",
    "QuestionService",
    "QuestionStatus",
    "QuestionsState",
    "category_for_field",
    "classify_change",
    "event_time",
    "events",
    "is_blocking",
    "may_assume",
    "normalize_display_id",
    "normalize_option",
    "normalize_text",
    "strip_numbering",
]
