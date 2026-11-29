"""QuestionService — the inbox API used by agents, jobs, the server and the CLI (plan §5.6).

Typical use from a durable job (ARCHITECTURE.md §6)::

    svc = QuestionService(ws)
    q = Question.model_validate(await ctx.step(
        "ask:dataset",
        lambda: svc.ask("Which dataset?", "It changes the hypothesis test.", options=["A", "B"],
                        category="dataset", point_id="P0007", job_id=ctx.job_id,
                        asked_by="verifier", idem=f"{ctx.job_id}:ask:dataset:1").model_dump(mode="json"),
    ))
    if q.blocking and q.is_open:
        answer = await ctx.wait_for_answer(q.id)

Rules enforced here:

* ``blocking`` is computed by :func:`~orange_core.questions.rules.is_blocking` from the category and
  the workspace ``[points] ask_policy`` — callers cannot pass it;
* an open question with the same normalized text for the same point is reused, not duplicated;
* blocking questions can only be answered by the user (an agent never answers its own question)
  and cannot be cancelled by an agent either (that would clear ``needs_input`` just the same);
* an assumption is recorded only when :func:`~orange_core.questions.rules.may_assume` allows it,
  otherwise :class:`AssumptionNotAllowed` is raised and the caller must ask instead
  (:meth:`QuestionService.assume_or_ask` does both).

Every mutation runs inside ``workspace.transaction()`` (state check, display-id allocation and the
append are atomic across threads and processes). Reads take no lock and iterate snapshots, so they
are safe while another thread commits. Returned models are copies. Times passed in (``now``) may be
naive (= UTC, as in :mod:`orange_core.clock`); they are compared at event precision (milliseconds).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from orange_core.clock import format_ts, utcnow
from orange_core.errors import ConflictError, NotFoundError, OrangeError, PermissionDenied, ValidationFailed
from orange_core.events import Actor, NewEvent
from orange_core.ids import format_display_id, parse_display_id
from orange_core.questions import events as qevents
from orange_core.questions.model import (
    ASSUMPTION_PREFIX,
    QUESTION_PREFIX,
    AskPolicy,
    Assumption,
    Basis,
    BasisKind,
    InboxSummary,
    Question,
    QuestionStatus,
    event_time,
    normalize_display_id,
    normalize_option,
    normalize_text,
)
from orange_core.questions.rules import coerce_category, coerce_policy, is_blocking, may_assume
from orange_core.runtime_api import NeedsInput, QuestionCategory

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "DEFAULT_REMINDER_INTERVAL",
    "AnswerForbidden",
    "AssumptionNotAllowed",
    "InvalidAnswer",
    "InvalidQuestion",
    "QuestionCancelForbidden",
    "QuestionNotFound",
    "QuestionNotOpen",
    "QuestionService",
    "strip_numbering",
]

log = logging.getLogger(__name__)

#: Plan §5.6: an unanswered question is re-announced every 12 hours.
DEFAULT_REMINDER_INTERVAL = timedelta(hours=12)


# --- errors -----------------------------------------------------------------------------------


class QuestionNotFound(NotFoundError):
    code = "question.not_found"


class QuestionNotOpen(ConflictError):
    """The question was already answered or cancelled."""

    code = "question.not_open"


class InvalidQuestion(ValidationFailed):
    """Empty question text, unknown category or malformed options."""

    code = "question.invalid"


class InvalidAnswer(ValidationFailed):
    """Empty answer without an option, or an option index out of range."""

    code = "question.invalid_answer"


class AnswerForbidden(PermissionDenied):
    """Only the user may answer a blocking question (agents may not answer themselves, plan §5.6)."""

    code = "question.answer_forbidden"


class QuestionCancelForbidden(PermissionDenied):
    """An agent may not cancel a blocking question (it would get around the no-self-answer rule,
    plan §5.6). Users and system components (job cancellation, point archiving) may."""

    code = "question.cancel_forbidden"


class AssumptionNotAllowed(OrangeError):
    """The gap may not be filled by an assumption; the caller must ask a question instead.

    ``details["reason"]`` is one of ``strict_policy``, ``blocking_category``, ``missing_basis``,
    ``basis_not_found``.
    """

    code = "question.assumption_not_allowed"
    http_status = 422


# --- service ----------------------------------------------------------------------------------

# Aliases: inside QuestionService the name ``list`` is the method, not the builtin.
QuestionList = list[Question]
AssumptionList = list[Assumption]


def _clean(text: str | None) -> str:
    return (text or "").strip()


def _clean_id(value: str | None) -> str | None:
    """Optional id / stage as the reducers store it: stripped, empty → ``None``."""
    return _clean(value) or None


#: A numbering prefix of an option: ``1. ``, ``2) ``, ``3: ``, ``(4)``, ``5、``, ``6：``.
_NUMBER_PREFIX = re.compile(
    r"^\s*(?:\((?P<a>\d{1,2})\)\s*|(?P<b>\d{1,2})[.):]\s+|(?P<c>\d{1,2})[、：]\s*)(?=\S)"
)


def _prefix_number(option: str) -> int | None:
    m = _NUMBER_PREFIX.match(option)
    return int(m.group("a") or m.group("b") or m.group("c")) if m else None


def strip_numbering(options: Sequence[str]) -> list[str]:
    """Options without numbering prefixes (contract: options never carry them; clients number them).

    Only a consistent numbering is removed - every option starts with ``1.``, ``2.``, ... in order
    (``1)``, ``(1)``, ``1、`` likewise) - so an option that merely begins with a number
    ("3D shape priors", "2. Bundesliga" alone among unnumbered options) is left alone."""
    numbers = [_prefix_number(o) for o in options]
    if not options or any(n != i for i, n in enumerate(numbers, start=1)):
        return list(options)
    return [_NUMBER_PREFIX.sub("", o, count=1) for o in options]


def _clean_options(options: Iterable[str] | None) -> list[str]:
    """Stripped options without numbering prefixes (:func:`strip_numbering`), blanks and exact
    duplicates (NFKC / whitespace only: ``mAP`` and ``MAP`` stay two options)."""
    if options is None:
        return []
    if isinstance(options, str | bytes):
        raise InvalidQuestion(
            "options must be a list of strings, not a single string", details={"options": repr(options)}
        )
    texts: list[str] = []
    for raw in options:
        if not isinstance(raw, str):
            raise InvalidQuestion("options must be strings", details={"option": repr(raw)})
        texts.append(raw.strip())
    seen: set[str] = set()
    out: list[str] = []
    for text in strip_numbering([x for x in texts if normalize_option(x)]):
        key = normalize_option(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _match_option(text: str, options: Sequence[str]) -> int | None:
    """Index of the option ``text`` names: an exact match (:func:`normalize_option`) first, else the
    only option equal after case / trailing-punctuation folding (:func:`normalize_text`)."""
    key = normalize_option(text)
    for i, opt in enumerate(options):
        if normalize_option(opt) == key:
            return i
    loose_key = normalize_text(text)
    loose = [i for i, opt in enumerate(options) if normalize_text(opt) == loose_key]
    return loose[0] if len(loose) == 1 else None


_NUMBERS_ONLY_RE = re.compile(r"^\s*\d+(?:[\s,，、;；]+\d+)*\s*$")


def compose_option_answer(option: str, note: str) -> str:
    """The stored answer for a chosen option plus a note: ``"<option> — <note>"`` (the form the web
    sends itself), so every reader of ``Question.answer`` - inbox, clarifications, agent contexts -
    sees the option. A note that already starts with the option text is kept as it is."""
    opt = (option or "").strip()
    text = (note or "").strip()
    if not opt or _NUMBERS_ONLY_RE.match(text):
        return text  # "1,3": option numbers (a multi-choice scope answer), not a note
    if normalize_text(text).startswith(normalize_text(opt)):
        return text
    return f"{opt} — {text}"


def _actor_for(name: str) -> Actor:
    """``user`` → user actor; anything else → agent actor with that role."""
    return Actor.user() if name == "user" else Actor.agent(name)


def _actor_name(actor: Actor) -> str:
    """Value stored in ``answered_by`` / ``cancelled_by``: ``user`` for any user channel."""
    return "user" if actor.kind == "user" else actor.id


class QuestionService:
    """Inbox operations over one workspace (the ``questions`` projection slice)."""

    def __init__(self, workspace: Workspace) -> None:
        self._ws = workspace

    # --- state access -------------------------------------------------------------------------
    @property
    def workspace(self) -> Workspace:
        return self._ws

    def _state(self) -> qevents.QuestionsState:
        state = self._ws.state.get(qevents.SLICE_NAME)
        if state is None:
            raise RuntimeError(
                "the 'questions' slice is not part of this workspace's projection "
                "(open the workspace after importing orange_core.questions)"
            )
        return state

    @property
    def ask_policy(self) -> AskPolicy:
        """``[points] ask_policy`` of the workspace."""
        return coerce_policy(self._ws.config.points.ask_policy)

    def is_blocking(self, category: QuestionCategory | str) -> bool:
        """:func:`~orange_core.questions.rules.is_blocking` under the workspace policy."""
        return is_blocking(category, self.ask_policy)

    def _require(self, qid: str) -> Question:
        try:
            key = normalize_display_id(qid, QUESTION_PREFIX)
        except (ValueError, AttributeError):
            raise QuestionNotFound(f"no question {qid!r}", details={"question_id": str(qid)}) from None
        q = self._state().questions.get(key)
        if q is None:
            raise QuestionNotFound(f"no question {key}", details={"question_id": key})
        return q

    # --- reading ------------------------------------------------------------------------------
    def get(self, qid: str) -> Question:
        """The question ``qid`` (``Q0003``, ``q3`` and ``3`` are accepted); raises :class:`QuestionNotFound`."""
        return self._require(qid).model_copy(deep=True)

    def list(
        self,
        status: QuestionStatus | str | None = QuestionStatus.OPEN,
        point_id: str | None = None,
        job_id: str | None = None,
        *,
        blocking: bool | None = None,
    ) -> QuestionList:
        """Questions in creation order. ``status=None`` (or ``"all"``) lists every status; ``job_id``
        matches every job waiting for a question (:attr:`Question.job_ids`)."""
        wanted: QuestionStatus | None
        if status is None or status == "all":
            wanted = None
        else:
            try:
                wanted = QuestionStatus(status)
            except ValueError:
                raise InvalidQuestion(f"unknown status {status!r}", details={"status": str(status)}) from None
        out = [
            q.model_copy(deep=True)
            for q in tuple(self._state().questions.values())
            if (wanted is None or q.status == wanted)
            and (point_id is None or q.point_id == point_id)
            and (job_id is None or job_id in q.job_ids)
            and (blocking is None or q.blocking == blocking)
        ]
        return sorted(out, key=_sort_key)

    def open_blocking_for_point(self, point_id: str) -> QuestionList:
        """Open blocking questions of one research point (the reason for its ``needs_input`` flag)."""
        return self.list(QuestionStatus.OPEN, point_id=point_id, blocking=True)

    def open_blocking_for_job(self, job_id: str) -> QuestionList:
        """Open blocking questions a job is (or will be) waiting for."""
        return self.list(QuestionStatus.OPEN, job_id=job_id, blocking=True)

    def get_assumption(self, aid: str) -> Assumption:
        try:
            key = normalize_display_id(aid, ASSUMPTION_PREFIX)
        except (ValueError, AttributeError):
            raise NotFoundError(f"no assumption {aid!r}", details={"assumption_id": str(aid)}) from None
        a = self._state().assumptions.get(key)
        if a is None:
            raise NotFoundError(f"no assumption {key}", details={"assumption_id": key})
        return a.model_copy(deep=True)

    def list_assumptions(self, point_id: str | None = None, job_id: str | None = None) -> AssumptionList:
        """Recorded assumptions in creation order."""
        out = [
            a.model_copy(deep=True)
            for a in tuple(self._state().assumptions.values())
            if (point_id is None or a.point_id == point_id) and (job_id is None or a.job_id == job_id)
        ]
        return sorted(out, key=_sort_key)

    def summary(
        self,
        point_id: str | None = None,
        *,
        now: datetime | None = None,
        interval: timedelta = DEFAULT_REMINDER_INTERVAL,
    ) -> InboxSummary:
        """Counts for the inbox header (optionally for one point)."""
        state = self._state()
        s = InboxSummary()
        for q in tuple(state.questions.values()):
            if point_id is not None and q.point_id != point_id:
                continue
            if q.status == QuestionStatus.OPEN:
                s.open += 1
                s.open_blocking += int(q.blocking)
            elif q.status == QuestionStatus.ANSWERED:
                s.answered += 1
            else:
                s.cancelled += 1
        s.assumptions = sum(
            1 for a in tuple(state.assumptions.values()) if point_id is None or a.point_id == point_id
        )
        due = self.due_reminders(utcnow() if now is None else now, interval)
        s.reminders_due = sum(1 for q in due if point_id is None or q.point_id == point_id)
        return s

    # --- asking -------------------------------------------------------------------------------
    def ask(
        self,
        text: str,
        why: str,
        *,
        options: Sequence[str] = (),
        category: QuestionCategory | str,
        point_id: str | None = None,
        job_id: str | None = None,
        stage: str | None = None,
        asked_by: str,
        idem: str | None = None,
        actor: Actor | None = None,
    ) -> Question:
        """Put a question in the inbox and return it.

        ``blocking`` is computed from ``category`` and the workspace ``ask_policy``. If an *open*
        question with the same normalized text and the same ``point_id`` exists it is returned
        instead (a blocking question is only satisfied by an open *blocking* duplicate); a different
        ``job_id`` joins the question's ``job_ids`` and a job-less asker sets ``has_direct_asker``
        (event ``question.reasked``) so the answer reaches them too. ``idem`` makes the call
        replay-safe: a second call with the same key returns the question created (or joined) first,
        whatever its state is now (a re-ask with ``idem`` always writes ``question.reasked`` to
        record the key). Empty ``point_id`` / ``job_id`` / ``stage`` mean ``None``. ``actor``
        overrides the event actor derived from ``asked_by``.
        """
        clean_text = _clean(text)
        if not clean_text:
            raise InvalidQuestion("question text must not be empty")
        asker = _clean(asked_by)
        if not asker:
            raise InvalidQuestion("asked_by must name the asking role or 'user'")
        try:
            cat = coerce_category(category)
        except ValueError as exc:
            raise InvalidQuestion(str(exc), details={"category": str(category)}) from None
        opts = _clean_options(options)
        point_id, job_id, stage = _clean_id(point_id), _clean_id(job_id), _clean_id(stage)

        with self._ws.transaction():
            if idem is not None:
                previous = self._replayed(idem, qevents.QUESTION_CREATED, qevents.QUESTION_REASKED)
                if previous is not None:
                    return self.get(previous)
            policy = self.ask_policy
            blocking = is_blocking(cat, policy)
            duplicate = self._state().find_open_duplicate(clean_text, point_id, blocking_only=blocking)
            if duplicate is not None:
                log.debug("question %s re-asked; returning the open question", duplicate.id)
                joins = job_id is not None and job_id not in duplicate.job_ids
                direct = job_id is None and not duplicate.has_direct_asker
                if joins or direct or idem is not None:
                    self._ws.commit(
                        NewEvent(
                            type=qevents.QUESTION_REASKED,
                            actor=actor or _actor_for(asker),
                            subject=duplicate.id,
                            data={
                                "job_id": job_id,
                                "asked_by": asker,
                                "point_id": duplicate.point_id,
                                "blocking": duplicate.blocking,
                            },
                            idem=idem,
                        )
                    )
                return self.get(duplicate.id)
            qid = self._ws.allocate_display_id(QUESTION_PREFIX)
            written = self._ws.commit(
                NewEvent(
                    type=qevents.QUESTION_CREATED,
                    actor=actor or _actor_for(asker),
                    subject=qid,
                    data={
                        "display_id": qid,
                        "text": clean_text,
                        "why": _clean(why),
                        "options": opts,
                        "category": cat.value,
                        "blocking": blocking,
                        "point_id": point_id,
                        "job_id": job_id,
                        "stage": stage,
                        "asked_by": asker,
                        "ask_policy": policy.value,
                    },
                    idem=idem,
                )
            )
            return self.get(written[0].subject or qid)

    def from_needs_input(
        self,
        needs_input: NeedsInput,
        *,
        point_id: str | None = None,
        job_id: str | None = None,
        stage: str | None = None,
        asked_by: str,
        idem: str | None = None,
    ) -> Question:
        """Turn an agent's :class:`~orange_core.runtime_api.NeedsInput` into an inbox question.

        Whatever the agent thinks, ``blocking`` is decided by the rule (``NeedsInput`` has no such field).
        """
        return self.ask(
            needs_input.question,
            needs_input.why,
            options=needs_input.options,
            category=needs_input.category,
            point_id=point_id,
            job_id=job_id,
            stage=stage,
            asked_by=asked_by,
            idem=idem,
        )

    # --- answering / cancelling ---------------------------------------------------------------
    def answer(
        self,
        qid: str,
        answer: str,
        *,
        option_index: int | None = None,
        actor: Actor,
        expected_revision: int | None = None,
        check: Callable[[Question, str, int | None], None] | None = None,
    ) -> Question:
        """Answer an open question.

        * ``option_index`` (0-based) must be valid for the question's options; with an empty
          ``answer`` the option text becomes the answer; with a note that names no option the answer
          is stored as ``"<option> — <note>"`` (:func:`compose_option_answer`). An answer that names an option (exactly,
          else after case / punctuation folding when that is unambiguous) selects that option; an
          answer naming a *different* option than ``option_index`` is refused (:class:`InvalidAnswer`).
        * An empty answer without an option is refused (:class:`InvalidAnswer`): blocking questions
          have no default.
        * Only user actors may answer blocking questions (:class:`AnswerForbidden`).
        * ``expected_revision`` mismatch → :class:`~orange_core.errors.ConflictError`.
        * ``check(question, answer, option_index)`` is called with the answer as it would be stored,
          inside the transaction, before anything is written: an error it raises refuses the answer and
          the question stays open (the outline question of a writing job refuses a "confirm" of an
          outline that cannot be confirmed: ``orange_core.papers.writing.check_outline_answer``).
        """
        if option_index is not None and (isinstance(option_index, bool) or not isinstance(option_index, int)):
            raise InvalidAnswer(
                "option_index must be an integer", details={"option_index": repr(option_index)}
            )
        with self._ws.transaction():
            q = self._require(qid)
            self._check_open(q)
            self._check_revision(q, expected_revision)
            if q.blocking and actor.kind != "user":
                raise AnswerForbidden(
                    "only the user can answer a blocking question",
                    details={"question_id": q.id, "actor": actor.model_dump()},
                )
            text = _clean(answer)
            index = option_index
            if index is not None:
                if not q.options:
                    raise InvalidAnswer(
                        "this question has no options", details={"question_id": q.id, "option_index": index}
                    )
                if not 0 <= index < len(q.options):
                    raise InvalidAnswer(
                        "option_index is out of range",
                        details={"question_id": q.id, "option_index": index, "options": len(q.options)},
                    )
                if not text:
                    text = q.options[index]
                else:
                    named = _match_option(text, q.options)
                    if named is not None and named != index:
                        raise InvalidAnswer(
                            "the answer names another option than option_index",
                            details={"question_id": q.id, "option_index": index, "named_option": named},
                        )
                    if named is None:
                        text = compose_option_answer(q.options[index], text)
            elif text and q.options:
                index = _match_option(text, q.options)
            if not text:
                raise InvalidAnswer("the answer must not be empty", details={"question_id": q.id})
            if check is not None:
                check(q, text, index)
            self._ws.commit(
                NewEvent(
                    type=qevents.QUESTION_ANSWERED,
                    actor=actor,
                    subject=q.id,
                    data={
                        "answer": text,
                        "option_index": index,
                        "answered_by": _actor_name(actor),
                        "point_id": q.point_id,
                        "job_id": q.job_id,
                        "job_ids": list(q.job_ids),
                        "blocking": q.blocking,
                    },
                )
            )
            return self.get(q.id)

    def cancel(
        self, qid: str, reason: str, actor: Actor, *, expected_revision: int | None = None
    ) -> Question:
        """Withdraw an open question (e.g. its job was cancelled or the point archived).

        Agents may not cancel blocking questions (:class:`QuestionCancelForbidden`)."""
        with self._ws.transaction():
            q = self._require(qid)
            self._check_open(q)
            self._check_revision(q, expected_revision)
            self._check_may_cancel(q, actor)
            self._commit_cancel(q, reason, actor)
            return self.get(q.id)

    def cancel_open(
        self,
        reason: str,
        actor: Actor,
        *,
        point_id: str | None = None,
        job_id: str | None = None,
    ) -> QuestionList:
        """Cancel every open question of a point and/or job (at least one filter is required);
        returns the cancelled questions.

        With ``job_id`` (the job was cancelled) only the job's *waiting* ends: a question that
        another job (:attr:`Question.job_ids`) or a job-less asker (:attr:`Question.has_direct_asker`)
        still waits for stays open and the job is released from it (event ``question.released``);
        the last waiter leaving cancels it. Without ``job_id`` (point archived) every open question of
        the point is cancelled. Agents may not use this on blocking questions
        (:class:`QuestionCancelForbidden`; nothing is written then).
        """
        point_id, job_id = _clean_id(point_id), _clean_id(job_id)
        if point_id is None and job_id is None:
            raise ValueError("cancel_open() needs point_id or job_id")
        with self._ws.transaction():
            targets = self.list(QuestionStatus.OPEN, point_id=point_id, job_id=job_id)
            for q in targets:
                self._check_may_cancel(q, actor)
            cancelled: list[str] = []
            for q in targets:
                if job_id is not None and (q.has_direct_asker or any(j != job_id for j in q.job_ids)):
                    self._commit_release(q, job_id, reason, actor)
                else:
                    self._commit_cancel(q, reason, actor)
                    cancelled.append(q.id)
            return [self.get(qid) for qid in cancelled]

    @staticmethod
    def _check_may_cancel(q: Question, actor: Actor) -> None:
        if q.blocking and actor.kind == "agent":
            raise QuestionCancelForbidden(
                "an agent may not cancel a blocking question; only the user (or the system) can",
                details={"question_id": q.id, "actor": actor.model_dump()},
            )

    def _commit_release(self, q: Question, job_id: str, reason: str, actor: Actor) -> None:
        self._ws.commit(
            NewEvent(
                type=qevents.QUESTION_RELEASED,
                actor=actor,
                subject=q.id,
                data={
                    "job_id": job_id,
                    "reason": _clean(reason) or None,
                    "released_by": _actor_name(actor),
                    "point_id": q.point_id,
                    "job_ids": [j for j in q.job_ids if j != job_id],
                    "blocking": q.blocking,
                },
            )
        )

    def _commit_cancel(self, q: Question, reason: str, actor: Actor) -> None:
        self._ws.commit(
            NewEvent(
                type=qevents.QUESTION_CANCELLED,
                actor=actor,
                subject=q.id,
                data={
                    "reason": _clean(reason) or None,
                    "cancelled_by": _actor_name(actor),
                    "point_id": q.point_id,
                    "job_id": q.job_id,
                    "job_ids": list(q.job_ids),
                    "blocking": q.blocking,
                },
            )
        )

    # --- reminders ----------------------------------------------------------------------------
    def due_reminders(
        self, now: datetime, interval: timedelta = DEFAULT_REMINDER_INTERVAL, *, blocking_only: bool = False
    ) -> QuestionList:
        """Open questions not announced for at least ``interval`` (since creation or the last
        reminder), in creation order. A naive ``now`` is UTC."""
        if interval <= timedelta(0):
            raise ValueError("interval must be positive")
        now = event_time(now)
        due: list[Question] = []
        for q in self._state().open_questions():
            if blocking_only and not q.blocking:
                continue
            since = q.last_reminded_at or q.created_at
            if since is None or now - since >= interval:
                due.append(q.model_copy(deep=True))
        return sorted(due, key=_sort_key)

    def mark_reminded(self, qid: str, now: datetime) -> Question:
        """Record that a reminder for ``qid`` was sent at ``now``. Idempotent for the same (or an
        earlier) ``now`` at event precision (milliseconds; a naive ``now`` is UTC); the question must
        be open."""
        now = event_time(now)
        with self._ws.transaction():
            q = self._require(qid)
            self._check_open(q)
            if q.last_reminded_at is not None and q.last_reminded_at >= now:
                return q.model_copy(deep=True)
            self._ws.commit(
                NewEvent(
                    type=qevents.QUESTION_REMINDED,
                    actor=Actor.system("reminders"),
                    subject=q.id,
                    data={
                        "reminded_at": format_ts(now),
                        "reminder_count": q.reminder_count + 1,
                        "point_id": q.point_id,
                        "job_id": q.job_id,
                        "job_ids": list(q.job_ids),
                        "blocking": q.blocking,
                    },
                )
            )
            return self.get(q.id)

    # --- assumptions --------------------------------------------------------------------------
    def record_assumption(
        self,
        text: str,
        category: QuestionCategory | str,
        basis: Basis | Mapping[str, Any] | None,
        *,
        point_id: str | None = None,
        job_id: str | None = None,
        recorded_by: str,
        ask_policy: AskPolicy | str | None = None,
        idem: str | None = None,
    ) -> Assumption:
        """Record a non-blocking assumption, or raise :class:`AssumptionNotAllowed`.

        Allowed only when :func:`~orange_core.questions.rules.may_assume` says so for ``category``,
        ``basis`` and the effective policy — the stricter of ``ask_policy`` and the workspace setting
        (``None`` → the workspace setting; a caller can never loosen the user's ``strict``). A
        ``prior_answer`` basis must name a question of this inbox that the user answered (``Q0003``,
        ``q3`` or ``3``; stored as ``Q0003``) — the inbox is the only record of the user's answers.
        Empty ``point_id`` / ``job_id`` mean ``None``.
        """
        clean_text = _clean(text)
        if not clean_text:
            raise InvalidQuestion("assumption text must not be empty")
        recorder = _clean(recorded_by)
        if not recorder:
            raise InvalidQuestion("recorded_by must name the recording role or 'user'")
        try:
            cat = coerce_category(category)
        except ValueError as exc:
            raise InvalidQuestion(str(exc), details={"category": str(category)}) from None
        parsed_basis = _parse_basis(basis)
        point_id, job_id = _clean_id(point_id), _clean_id(job_id)

        with self._ws.transaction():
            if idem is not None:
                previous = self._replayed(idem, qevents.ASSUMPTION_RECORDED)
                if previous is not None:
                    return self.get_assumption(previous)
            policy = self._effective_policy(ask_policy)
            details: dict[str, Any] = {"category": cat.value, "ask_policy": policy.value}
            if not may_assume(cat, parsed_basis, policy):
                if policy is AskPolicy.STRICT:
                    reason = "strict_policy"
                elif is_blocking(cat, policy):
                    reason = "blocking_category"
                else:
                    reason = "missing_basis"
                raise AssumptionNotAllowed(
                    f"an assumption is not allowed here ({reason}); ask the user instead",
                    details={**details, "reason": reason},
                )
            assert parsed_basis is not None  # guaranteed by may_assume
            parsed_basis = self._check_prior_answer(parsed_basis, details)
            aid = self._allocate_assumption_id()
            written = self._ws.commit(
                NewEvent(
                    type=qevents.ASSUMPTION_RECORDED,
                    actor=_actor_for(recorder),
                    subject=aid,
                    data={
                        "display_id": aid,
                        "text": clean_text,
                        "category": cat.value,
                        "basis": parsed_basis.model_dump(mode="json"),
                        "point_id": point_id,
                        "job_id": job_id,
                        "recorded_by": recorder,
                    },
                    idem=idem,
                )
            )
            return self.get_assumption(written[0].subject or aid)

    def assume_or_ask(
        self,
        text: str,
        category: QuestionCategory | str,
        basis: Basis | Mapping[str, Any] | None,
        *,
        question: str,
        why: str,
        options: Sequence[str] = (),
        point_id: str | None = None,
        job_id: str | None = None,
        stage: str | None = None,
        by: str,
        idem: str | None = None,
    ) -> Assumption | Question:
        """Record the assumption ``text`` if the rule allows it, otherwise ask ``question``.

        The usual entry point for agents' "I need to fill a gap" tool. ``idem`` (if given) is
        suffixed with ``:assume`` / ``:ask``; a replay returns what the first call produced (the
        same question or assumption) even if the rule would decide differently now.
        """
        assume_key = f"{idem}:assume" if idem else None
        ask_key = f"{idem}:ask" if idem else None
        with self._ws.transaction():
            if ask_key is not None and assume_key is not None:
                asked = self._replayed(ask_key, qevents.QUESTION_CREATED, qevents.QUESTION_REASKED)
                if asked is not None:
                    return self.get(asked)
                assumed = self._replayed(assume_key, qevents.ASSUMPTION_RECORDED)
                if assumed is not None:
                    return self.get_assumption(assumed)
            try:
                return self.record_assumption(
                    text,
                    category,
                    basis,
                    point_id=point_id,
                    job_id=job_id,
                    recorded_by=by,
                    idem=assume_key,
                )
            except AssumptionNotAllowed as exc:
                log.debug("assumption refused (%s); asking instead", exc.details.get("reason"))
            return self.ask(
                question,
                why,
                options=options,
                category=category,
                point_id=point_id,
                job_id=job_id,
                stage=stage,
                asked_by=by,
                idem=ask_key,
            )

    # --- internals ----------------------------------------------------------------------------
    def _replayed(self, idem: str, *event_types: str) -> str | None:
        """Subject of the event already written with ``idem`` (``None`` if there is none)."""
        previous = self._ws.events.get_by_idem(idem)
        if previous is None:
            return None
        if previous.type not in event_types or not previous.subject:
            raise ValueError(f"idempotency key {idem!r} was already used for a {previous.type} event")
        return previous.subject

    def _effective_policy(self, requested: AskPolicy | str | None) -> AskPolicy:
        """The stricter of the requested policy and the workspace setting (a caller can tighten the
        user's ``ask_policy`` but never loosen it)."""
        configured = self.ask_policy
        if requested is None:
            return configured
        wanted = coerce_policy(requested)
        return AskPolicy.STRICT if AskPolicy.STRICT in (wanted, configured) else AskPolicy.BALANCED

    def _check_open(self, q: Question) -> None:
        if q.status != QuestionStatus.OPEN:
            raise QuestionNotOpen(
                f"question {q.id} is {q.status.value}",
                details={"question_id": q.id, "status": q.status.value},
            )

    @staticmethod
    def _check_revision(q: Question, expected_revision: int | None) -> None:
        if expected_revision is not None and expected_revision != q.revision:
            raise ConflictError(
                f"question {q.id} changed (revision {q.revision}, expected {expected_revision})",
                details={"question_id": q.id, "revision": q.revision, "expected_revision": expected_revision},
            )

    def _check_prior_answer(self, basis: Basis, details: dict[str, Any]) -> Basis:
        """A ``prior_answer`` basis must name a question the *user* answered; returns the basis with
        the canonical id (``q3`` → ``Q0003``). Other kinds are returned unchanged."""
        if basis.kind != BasisKind.PRIOR_ANSWER:
            return basis
        refused = {**details, "reason": "basis_not_found", "basis_ref": basis.ref}
        try:
            qid = normalize_display_id(basis.ref, QUESTION_PREFIX)
        except ValueError:
            raise AssumptionNotAllowed(
                f"a prior_answer basis must name an answered inbox question (e.g. Q0003), not {basis.ref!r}",
                details=refused,
            ) from None
        q = self._state().questions.get(qid)
        if q is None or q.status != QuestionStatus.ANSWERED or q.answered_by != "user":
            raise AssumptionNotAllowed(f"basis {qid} is not a question the user answered", details=refused)
        return basis if basis.ref == qid else basis.model_copy(update={"ref": qid})

    def _allocate_assumption_id(self) -> str:
        """Next ``A`` id. ``assumption.recorded`` is not a ``*.created`` event, so the foundation
        counter is combined with the slice's own high-water mark (we are inside the transaction)."""
        candidate = self._ws.allocate_display_id(ASSUMPTION_PREFIX)
        _, number = parse_display_id(candidate)
        floor = self._state().max_assumption_number + 1
        return candidate if number >= floor else format_display_id(ASSUMPTION_PREFIX, floor)


def _parse_basis(basis: Basis | Mapping[str, Any] | None) -> Basis | None:
    if basis is None or isinstance(basis, Basis):
        return basis
    try:
        return Basis.model_validate(dict(basis))
    except (ValidationError, TypeError, ValueError):
        return None


def _sort_key(item: Question | Assumption) -> tuple[int, str]:
    try:
        return parse_display_id(item.id)[1], item.id
    except ValueError:
        return 0, item.id
