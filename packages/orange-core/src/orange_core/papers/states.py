"""Paper state machine (plan §5.11 writing flow, §5.12 review loop; ``docs/dev/WRITING.md`` §2).

Pure: no I/O, no clock, no workspace. :func:`plan_transition` decides what an action does to a paper
in a given status or raises :class:`InvalidPaperTransition`; the service turns the result into a
``paper.status_changed`` event. Statuses and transitions::

    draft | outline_pending | outline_confirmed --propose_outline--> outline_pending
    draft | outline_pending      --confirm_outline-->  outline_confirmed   (user only)
    outline_confirmed | drafting | built --write_section--> drafting
    revising | submittable       --write_section-->    revising
    outline_confirmed | drafting | built --build-->    built                (a successful build)
    draft | outline_pending | reviewing | revising | submittable --build--> (unchanged)
    built | revising             --start_review-->     reviewing           (ctx: rounds left)
    reviewing                    --finish_review-->    revising
    built | revising             --mark_submittable--> submittable         (ctx: every gate passed)
    submittable                  --reopen-->           revising
    <active>                     --cancel-->           cancelled           (status kept in status_before)
    cancelled                    --resume-->           status_before
    <any but archived>           --archive-->          archived            (status kept in status_before)
    archived                     --restore-->          status_before

``<active>`` is every status except ``cancelled`` and ``archived``. Cancelled and archived papers
accept nothing else (no build, no section writes).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from orange_core.errors import OrangeError

__all__ = [
    "ACTIVE_STATUSES",
    "USER_ACTIONS",
    "InvalidPaperTransition",
    "PaperAction",
    "PaperStatus",
    "PaperTransition",
    "allowed_actions",
    "plan_transition",
]


class PaperStatus(StrEnum):
    DRAFT = "draft"
    OUTLINE_PENDING = "outline_pending"
    OUTLINE_CONFIRMED = "outline_confirmed"
    DRAFTING = "drafting"
    BUILT = "built"
    REVIEWING = "reviewing"
    REVISING = "revising"
    SUBMITTABLE = "submittable"
    CANCELLED = "cancelled"
    ARCHIVED = "archived"


class PaperAction(StrEnum):
    PROPOSE_OUTLINE = "propose_outline"
    CONFIRM_OUTLINE = "confirm_outline"
    WRITE_SECTION = "write_section"
    BUILD = "build"
    START_REVIEW = "start_review"
    FINISH_REVIEW = "finish_review"
    MARK_SUBMITTABLE = "mark_submittable"
    REOPEN = "reopen"
    CANCEL = "cancel"
    RESUME = "resume"
    ARCHIVE = "archive"
    RESTORE = "restore"


S = PaperStatus
A = PaperAction

ACTIVE_STATUSES: frozenset[PaperStatus] = frozenset(set(PaperStatus) - {S.CANCELLED, S.ARCHIVED})
#: Actions a user may send directly (``POST …/papers/{pid}/mark``, ``orange paper mark``).
USER_ACTIONS: frozenset[PaperAction] = frozenset(
    {A.CONFIRM_OUTLINE, A.MARK_SUBMITTABLE, A.REOPEN, A.CANCEL, A.RESUME, A.ARCHIVE, A.RESTORE}
)

_TABLE: dict[PaperAction, dict[PaperStatus, PaperStatus | None]] = {
    # None as target: "keep the current status"
    A.PROPOSE_OUTLINE: {
        S.DRAFT: S.OUTLINE_PENDING,
        S.OUTLINE_PENDING: S.OUTLINE_PENDING,
        S.OUTLINE_CONFIRMED: S.OUTLINE_PENDING,
    },
    A.CONFIRM_OUTLINE: {S.DRAFT: S.OUTLINE_CONFIRMED, S.OUTLINE_PENDING: S.OUTLINE_CONFIRMED},
    A.WRITE_SECTION: {
        S.OUTLINE_CONFIRMED: S.DRAFTING,
        S.DRAFTING: S.DRAFTING,
        S.BUILT: S.DRAFTING,
        S.REVISING: S.REVISING,
        S.SUBMITTABLE: S.REVISING,
    },
    A.BUILD: {
        S.DRAFT: None,
        S.OUTLINE_PENDING: None,
        S.OUTLINE_CONFIRMED: S.BUILT,
        S.DRAFTING: S.BUILT,
        S.BUILT: S.BUILT,
        S.REVIEWING: None,
        S.REVISING: None,
        S.SUBMITTABLE: None,
    },
    A.START_REVIEW: {S.BUILT: S.REVIEWING, S.REVISING: S.REVIEWING},
    A.FINISH_REVIEW: {S.REVIEWING: S.REVISING},
    A.MARK_SUBMITTABLE: {S.BUILT: S.SUBMITTABLE, S.REVISING: S.SUBMITTABLE},
    A.REOPEN: {S.SUBMITTABLE: S.REVISING},
    A.CANCEL: {s: S.CANCELLED for s in ACTIVE_STATUSES},
    A.ARCHIVE: {s: S.ARCHIVED for s in PaperStatus if s is not S.ARCHIVED},
}


#: What a paper needs before it can be marked ready to submit, besides its checks.
_FIRST = {S.DRAFT: "outline_first", S.OUTLINE_PENDING: "outline_first", S.OUTLINE_CONFIRMED: "build_first", S.DRAFTING: "build_first"}


class InvalidPaperTransition(OrangeError):
    """The action is not allowed in the paper's status (``details``: ``status``, ``action``,
    ``reason``: ``not_allowed``, ``user_only``, ``gates_failed``, ``rounds_exhausted``, ``no_previous``,
    ``outline_first``, ``build_first``)."""

    code = "papers.invalid_transition"
    http_status = 409


@dataclass(frozen=True)
class PaperTransition:
    action: PaperAction
    from_status: PaperStatus
    to_status: PaperStatus
    status_before: PaperStatus | None = None
    """Set by ``cancel`` / ``archive`` (what ``resume`` / ``restore`` return to)."""

    @property
    def changes_status(self) -> bool:
        return self.from_status is not self.to_status


def _refuse(status: PaperStatus, action: PaperAction, reason: str = "not_allowed", **extra: object) -> None:
    raise InvalidPaperTransition(
        f"cannot {action.value} a paper in status {status.value} ({reason})",
        details={"status": status.value, "action": action.value, "reason": reason, **extra},
    )


def plan_transition(
    status: PaperStatus | str,
    action: PaperAction | str,
    *,
    status_before: PaperStatus | str | None = None,
    actor_kind: str = "user",
    gates_passed: bool = False,
    review_round: int = 0,
    max_review_rounds: int = 3,
) -> PaperTransition:
    """What ``action`` does to a paper in ``status`` (see the module docstring)."""
    current = PaperStatus(status)
    act = PaperAction(action)
    if act is A.RESUME or act is A.RESTORE:
        wanted = S.CANCELLED if act is A.RESUME else S.ARCHIVED
        if current is not wanted:
            _refuse(current, act)
        try:
            back = PaperStatus(status_before) if status_before else S.DRAFT
        except ValueError:
            back = S.DRAFT
        # an archived cancelled paper is restored as cancelled; anything else odd goes back to draft
        if back is S.ARCHIVED or (back is S.CANCELLED and act is A.RESUME):
            back = S.DRAFT
        return PaperTransition(act, current, back)
    targets = _TABLE[act]
    if current not in targets:
        first = _FIRST.get(current, "not_allowed") if act is A.MARK_SUBMITTABLE else "not_allowed"
        _refuse(current, act, first)
    if act is A.CONFIRM_OUTLINE and actor_kind != "user":
        _refuse(current, act, "user_only")
    if act is A.MARK_SUBMITTABLE and not gates_passed:
        _refuse(current, act, "gates_failed")
    if act is A.START_REVIEW and review_round >= max_review_rounds:
        _refuse(current, act, "rounds_exhausted", rounds=review_round, max_rounds=max_review_rounds)
    target = targets[current] or current
    before = current if act in (A.CANCEL, A.ARCHIVE) else None
    return PaperTransition(act, current, target, before)


def allowed_actions(
    status: PaperStatus | str, *, actions: Iterable[PaperAction] = tuple(PaperAction)
) -> list[PaperAction]:
    """Actions that the table allows in ``status`` (context checks such as gates are not applied)."""
    current = PaperStatus(status)
    out: list[PaperAction] = []
    for act in actions:
        if act is A.RESUME:
            ok = current is S.CANCELLED
        elif act is A.RESTORE:
            ok = current is S.ARCHIVED
        else:
            ok = current in _TABLE[act]
        if ok:
            out.append(act)
    return out
