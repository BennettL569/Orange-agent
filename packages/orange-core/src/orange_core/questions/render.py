"""Plain-text / Markdown rendering of inbox items for the CLI, notifications and reports.

All user-facing words come from the ``questions`` locale namespace. Functions are pure (``now`` is
passed in where elapsed time is shown). ``markdown=True`` produces Markdown (bold labels, list
items); otherwise plain text suitable for a terminal (Rich can still style it).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from orange_core.clock import utcnow
from orange_core.i18n import t
from orange_core.ids import parse_display_id
from orange_core.questions.model import (
    AskPolicy,
    Assumption,
    BasisKind,
    InboxSummary,
    Question,
    QuestionStatus,
    event_time,
)
from orange_core.questions.rules import NON_BLOCKING_CATEGORIES, coerce_category
from orange_core.runtime_api import QuestionCategory

__all__ = [
    "basis_label",
    "blocking_label",
    "category_label",
    "format_time",
    "render_assumption",
    "render_inbox",
    "render_question",
    "render_reminder",
    "render_summary",
    "status_label",
    "waiting_hours",
    "why_asked",
]


def status_label(status: QuestionStatus | str, locale: str | None = None) -> str:
    return t(f"questions.status.{QuestionStatus(status).value}", locale)


def category_label(category: QuestionCategory | str, locale: str | None = None) -> str:
    return t(f"questions.category.{coerce_category(category).value}", locale)


def blocking_label(blocking: bool, locale: str | None = None) -> str:
    return t("questions.blocking.yes" if blocking else "questions.blocking.no", locale)


def basis_label(kind: BasisKind | str, locale: str | None = None) -> str:
    return t(f"questions.basis.{BasisKind(kind).value}", locale)


def format_time(dt: datetime | None) -> str:
    """``2026-11-27 12:00 UTC`` (empty string for ``None``)."""
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def waiting_hours(q: Question, now: datetime | None = None) -> int:
    """Whole hours since the question was asked (0 if unknown or in the future; a naive ``now`` is UTC)."""
    if q.created_at is None:
        return 0
    seconds = (event_time(utcnow() if now is None else now) - event_time(q.created_at)).total_seconds()
    return max(0, int(seconds // 3600))


def _who(name: str | None, locale: str | None) -> str:
    if not name:
        return ""
    return t("questions.actor.user", locale) if name == "user" else name


def why_asked(q: Question, locale: str | None = None) -> str:
    """Rule-based explanation of why the user is asked (shown next to the asker's own ``why``).

    It states only what the rule of plan §5.6 says about the category (and what is paused); it
    never claims anything about how the question came about.
    """
    category = category_label(q.category, locale)
    if not q.blocking:
        return t("questions.why.non_blocking", locale, category=category)
    if q.category in NON_BLOCKING_CATEGORIES and q.ask_policy is AskPolicy.STRICT:
        # blocking although the category is cheap: the strict policy asks about every gap
        reason = t("questions.why.strict", locale)
    elif q.category is QuestionCategory.OTHER or q.category in NON_BLOCKING_CATEGORIES:
        reason = t("questions.why.other", locale)
    elif q.category is QuestionCategory.SCOPE:
        reason = t("questions.why.scope", locale)
    else:
        reason = t("questions.why.blocking", locale, category=category)
    if q.point_id:
        waits = t("questions.why.waits_point", locale, point=q.point_id)
    elif q.job_id:
        waits = t("questions.why.waits_job", locale, job=q.job_id)
    else:
        waits = t("questions.why.waits_general", locale)
    return _sentences(reason, waits, locale)


def _number(display_id: str) -> int:
    try:
        return parse_display_id(display_id)[1]
    except ValueError:
        return 0


def _sentences(first: str, second: str, locale: str | None) -> str:
    """Two sentences joined the local way (a space in English, nothing in Chinese)."""
    return t("questions.format.sentences", locale, first=first, second=second)


def _kv(label: str, value: str, locale: str | None, *, bold: bool = False) -> str:
    """``label: value`` with the locale's colon (``：`` in Chinese)."""
    shown = f"**{label}**" if bold else label
    return t("questions.format.label_value", locale, label=shown, value=value).rstrip()


def _line(label: str, value: str, markdown: bool, locale: str | None) -> str:
    return ("- " if markdown else "") + _kv(label, value, locale, bold=markdown)


def render_question(
    q: Question,
    locale: str | None = None,
    *,
    markdown: bool = False,
    answer_command: str | None = None,
) -> str:
    """A question card: header (id, blocking, category, point), text, why, options, status lines.

    Options are numbered from 1 (``option_index`` is 0-based). ``answer_command`` (e.g.
    ``orange answer Q0003 "…"``) adds a hint line for open questions.
    """
    head_bits = [q.id, f"[{blocking_label(q.blocking, locale)}]", category_label(q.category, locale)]
    if q.point_id:
        head_bits.append(q.point_id)
    header = " · ".join(head_bits)
    lines: list[str] = [f"### {header}" if markdown else header, q.text, ""]

    why_label = t("questions.label.why", locale)
    why_text = q.why.strip()
    rule_text = why_asked(q, locale)
    why_value = _sentences(why_text, rule_text, locale) if why_text else rule_text
    lines.append(_line(why_label, why_value, markdown, locale))

    if q.options:
        lines.append(_kv(t("questions.label.options", locale), "", locale, bold=markdown))
        for i, opt in enumerate(q.options, start=1):
            mark = "*" if q.option_index == i - 1 else " "
            lines.append(f"{i}. {opt}" if markdown else f" {mark}{i}. {opt}")

    meta = [_kv(t("questions.label.status", locale), status_label(q.status, locale), locale)]
    meta.append(_kv(t("questions.label.asked_by", locale), _who(q.asked_by, locale), locale))
    if q.created_at:
        meta.append(_kv(t("questions.label.asked_at", locale), format_time(q.created_at), locale))
    if q.job_id:
        meta.append(_kv(t("questions.label.job", locale), q.job_id, locale))
    if q.stage:
        meta.append(_kv(t("questions.label.stage", locale), q.stage, locale))
    lines.append(("- " if markdown else "") + " · ".join(meta))

    if q.status == QuestionStatus.ANSWERED:
        lines.append(_line(t("questions.label.answer", locale), q.answer or "", markdown, locale))
        by = f"{_who(q.answered_by, locale)} · {format_time(q.answered_at)}".strip(" ·")
        lines.append(_line(t("questions.label.answered_by", locale), by, markdown, locale))
    elif q.status == QuestionStatus.CANCELLED:
        reason = q.cancel_reason or t("questions.none", locale)
        lines.append(_line(t("questions.label.cancel_reason", locale), reason, markdown, locale))
    else:
        if q.options:
            lines.append(t("questions.hint.choose_option", locale))
        if answer_command:
            lines.append(t("questions.hint.answer", locale, command=answer_command))
    return "\n".join(lines).rstrip() + "\n"


def render_summary(summary: InboxSummary, locale: str | None = None, *, detailed: bool = False) -> str:
    """One line such as ``3 open questions (2 blocking)``, or the empty-inbox message.

    ``detailed=True`` adds a line with the answered / cancelled / assumption counts and, when some
    are due, a line with the number of questions due for a reminder.
    """
    if summary.open == 0:
        head = t("questions.inbox.empty", locale)
    else:
        head = t("questions.inbox.summary", locale, open=summary.open, blocking=summary.open_blocking)
    if not detailed:
        return head
    lines = [
        head,
        t(
            "questions.inbox.counts",
            locale,
            answered=summary.answered,
            cancelled=summary.cancelled,
            assumptions=summary.assumptions,
        ),
    ]
    if summary.reminders_due:
        lines.append(t("questions.inbox.reminders_due", locale, count=summary.reminders_due))
    return "\n".join(lines)


def render_inbox(
    questions: Iterable[Question],
    locale: str | None = None,
    *,
    summary: InboxSummary | None = None,
    markdown: bool = False,
    answer_command: str | None = None,
) -> str:
    """The inbox: a title, a summary line and the questions (blocking first, then oldest first).

    ``answer_command`` may contain ``{id}``, replaced per question.
    """
    items = sorted(questions, key=lambda q: (not q.blocking, _number(q.id), q.id))
    if summary is None:
        summary = InboxSummary(
            open=sum(1 for q in items if q.is_open),
            open_blocking=sum(1 for q in items if q.is_open and q.blocking),
        )
    title = t("questions.inbox.title", locale)
    parts = [f"## {title}" if markdown else title, render_summary(summary, locale), ""]
    for q in items:
        command = answer_command.replace("{id}", q.id) if answer_command else None
        parts.append(render_question(q, locale, markdown=markdown, answer_command=command))
    return "\n".join(parts).rstrip() + "\n"


def render_reminder(questions: Iterable[Question], now: datetime, locale: str | None = None) -> str:
    """Reminder text for questions that are still waiting (plan §5.6: every 12 hours).

    Empty string when there is nothing to remind about.
    """
    items = [q for q in questions if q.is_open]
    if not items:
        return ""
    lines = [t("questions.reminder.title", locale, count=len(items))]
    blocking = sum(1 for q in items if q.blocking)
    if blocking:
        lines.append(t("questions.reminder.blocking_note", locale, count=blocking))
    for q in items:
        lines.append(
            "- "
            + t(
                "questions.reminder.item",
                locale,
                id=q.id,
                category=category_label(q.category, locale),
                hours=waiting_hours(q, now),
                text=q.text,
            )
        )
    return "\n".join(lines) + "\n"


def render_assumption(a: Assumption, locale: str | None = None, *, markdown: bool = False) -> str:
    """An assumption with its basis (kind, reference and optional quote)."""
    title = t("questions.assumption.title", locale, id=a.id)
    head = f"{title} · {category_label(a.category, locale)}"
    if a.point_id:
        head += f" · {a.point_id}"
    lines = [f"### {head}" if markdown else head, a.text]
    basis = f"{basis_label(a.basis.kind, locale)} — {a.basis.ref}"
    lines.append(_line(t("questions.label.basis", locale), basis, markdown, locale))
    if a.basis.quote:
        lines.append(_line(t("questions.label.quote", locale), f"“{a.basis.quote}”", markdown, locale))
    meta = _kv(t("questions.label.recorded_by", locale), _who(a.recorded_by, locale), locale)
    if a.created_at:
        meta += f" · {format_time(a.created_at)}"
    lines.append(("- " if markdown else "") + meta)
    return "\n".join(lines) + "\n"
