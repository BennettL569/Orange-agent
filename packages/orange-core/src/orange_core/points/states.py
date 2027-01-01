"""Research-point state machine (plan §5.2).

Everything here is **pure**: no I/O, no clock, no workspace. :func:`plan_transition` (and its thin
wrapper :func:`next_status`) decides what a given action does to a point in a given status, or raises
:class:`InvalidTransition`. The service (:mod:`orange_core.points.service`) only turns the result into
events; CLI and web only send actions.

Main statuses and transitions (``ctx`` = keyword arguments of :func:`plan_transition`)::

    draft       --confirm-->        unverified
    candidate   --enqueue-->        queued
    candidate   --age_out-->        archived
    unverified  --request_verify--> queued
    queued      --dequeue-->        queued_from | unverified (origin=user) | candidate (origin=agent)
    queued      --start_verify-->   verifying          (refused while needs_input or paused)
    verifying   --finish_verify-->  verified | inconclusive | below_bar | rejected   (ctx outcome)
    verifying   --abort-->          queued
    inconclusive--retry-->          queued
    verified | below_bar | rejected --recheck--> queued   (only when stale or outdated)
    verified    --select-->         selected           (ctx direction_confirmed and primary_venue)
    selected    --start_work-->     in_progress        (ctx stage, default planning)
    in_progress --advance_stage-->  in_progress        (forward only; backward needs a reason)
    in_progress --complete-->       completed
    <any but archived> --archive--> archived
    archived    --restore-->        archived_from      (verifying is restored as queued)
    archived    --purge-->          (deleted; status stays archived until the point is removed)

Stage order: planning → experimenting → analyzing → writing → reviewing. ``advance_stage`` may skip
forward; it never moves backward unless a non-empty ``reason`` is given.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from orange_core.errors import OrangeError
from orange_core.shared_types import Origin

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.points.model import ResearchPoint

__all__ = [
    "ACTIVE_WORK_STATUSES",
    "CONCLUDED_STATUSES",
    "PRE_VERIFICATION_STATUSES",
    "QUEUEABLE_STATUSES",
    "STAGE_ORDER",
    "VERIFICATION_OUTCOMES",
    "Action",
    "InvalidTransition",
    "PointStatus",
    "Stage",
    "TransitionResult",
    "allowed_actions",
    "next_status",
    "origin_status",
    "plan_transition",
]


class PointStatus(StrEnum):
    """Main status of a research point (stable English values)."""

    DRAFT = "draft"
    CANDIDATE = "candidate"  # agent-generated, pre-screened, has pre-verification scores
    UNVERIFIED = "unverified"  # added by the user
    QUEUED = "queued"
    VERIFYING = "verifying"
    VERIFIED = "verified"
    INCONCLUSIVE = "inconclusive"
    BELOW_BAR = "below_bar"
    REJECTED = "rejected"
    SELECTED = "selected"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class Stage(StrEnum):
    """Work stage while ``in_progress``."""

    PLANNING = "planning"
    EXPERIMENTING = "experimenting"
    ANALYZING = "analyzing"
    WRITING = "writing"
    REVIEWING = "reviewing"


STAGE_ORDER: tuple[Stage, ...] = (
    Stage.PLANNING,
    Stage.EXPERIMENTING,
    Stage.ANALYZING,
    Stage.WRITING,
    Stage.REVIEWING,
)


class Action(StrEnum):
    """Everything that can be done to a point's main status."""

    CONFIRM = "confirm"
    ENQUEUE = "enqueue"
    AGE_OUT = "age_out"
    REQUEST_VERIFY = "request_verify"
    DEQUEUE = "dequeue"
    START_VERIFY = "start_verify"
    FINISH_VERIFY = "finish_verify"
    ABORT = "abort"
    RETRY = "retry"
    RECHECK = "recheck"
    SELECT = "select"
    START_WORK = "start_work"
    ADVANCE_STAGE = "advance_stage"
    COMPLETE = "complete"
    ARCHIVE = "archive"
    RESTORE = "restore"
    PURGE = "purge"
    APPLY_EVIDENCE = "apply_evidence"
    """Internal: record experiment evidence (``PointService.record_evidence``); not a user action."""


#: Results of ``finish_verify`` (plan §5.2 "conclusion states").
VERIFICATION_OUTCOMES: frozenset[PointStatus] = frozenset(
    {PointStatus.VERIFIED, PointStatus.INCONCLUSIVE, PointStatus.BELOW_BAR, PointStatus.REJECTED}
)
#: Statuses before any verification result exists.
PRE_VERIFICATION_STATUSES: frozenset[PointStatus] = frozenset(
    {PointStatus.DRAFT, PointStatus.CANDIDATE, PointStatus.UNVERIFIED, PointStatus.QUEUED, PointStatus.VERIFYING}
)
#: Statuses a point may be queued from for verification (and returned to by ``dequeue``).
QUEUEABLE_STATUSES: frozenset[PointStatus] = frozenset(
    {
        PointStatus.CANDIDATE,
        PointStatus.UNVERIFIED,
        PointStatus.INCONCLUSIVE,
        PointStatus.VERIFIED,
        PointStatus.BELOW_BAR,
        PointStatus.REJECTED,
    }
)
#: Statuses that carry a verification conclusion.
CONCLUDED_STATUSES: frozenset[PointStatus] = VERIFICATION_OUTCOMES
#: The user picked the point (scheduling priority "selected").
ACTIVE_WORK_STATUSES: frozenset[PointStatus] = frozenset(
    {PointStatus.SELECTED, PointStatus.IN_PROGRESS, PointStatus.COMPLETED}
)


class InvalidTransition(OrangeError):
    """The action is not allowed for the point's current status (or a guard refused it).

    ``reason`` is a stable code (also in ``details["reason"]``; localized as
    ``points.transition_error.<reason>``): ``not_confirmed``, ``not_allowed``, ``needs_input``, ``paused``,
    ``already_archived``, ``missing_outcome``, ``invalid_outcome``, ``direction_not_confirmed``,
    ``primary_venue_missing``, ``missing_origin``, ``stage_not_in_progress``, ``stage_missing``, ``stage_unchanged``,
    ``stage_backward_needs_reason``, ``restore_target_unknown``, ``invalid_stage``, ``invalid_origin``,
    ``not_stale`` (re-checking a concluded point that nothing has invalidated), ``revision_pending``
    (selecting a point whose card was revised after its last check).
    """

    code = "point.invalid_transition"
    http_status = 409

    def __init__(
        self,
        status: PointStatus | str,
        action: Action | str,
        reason: str = "not_allowed",
        message: str | None = None,
        **details: Any,
    ) -> None:
        self.status = str(status)
        self.action = str(action)
        self.reason = reason
        super().__init__(
            message
            or f"action {self.action!r} is not allowed for a point in status {self.status!r} ({reason})",
            details={"status": self.status, "action": self.action, "reason": reason, **details},
        )


@dataclass(frozen=True)
class TransitionResult:
    """Outcome of :func:`plan_transition`: the new status and stage (``stage_changed`` tells whether
    the stage must be written; it is ``False`` when the action leaves the stage alone)."""

    status: PointStatus
    stage: Stage | None = None
    stage_changed: bool = False
    purge: bool = False


def origin_status(origin: Origin | str) -> PointStatus:
    """The entry status of a point of this origin: ``unverified`` (user) or ``candidate`` (agent)."""
    return PointStatus.UNVERIFIED if Origin(origin) == Origin.USER else PointStatus.CANDIDATE


def _stage(value: Stage | str | None, status: PointStatus, action: Action) -> Stage | None:
    if value is None:
        return None
    try:
        return Stage(value)
    except ValueError:
        raise InvalidTransition(status, action, "invalid_stage", stage=str(value)) from None


def _entry_status(origin: Origin | str, status: PointStatus, action: Action) -> PointStatus:
    try:
        return origin_status(origin)
    except ValueError:
        raise InvalidTransition(status, action, "invalid_origin", origin=str(origin)) from None


def plan_transition(
    status: PointStatus | str,
    action: Action | str,
    *,
    origin: Origin | str | None = None,
    outcome: PointStatus | str | None = None,
    direction_confirmed: bool = False,
    primary_venue: str | None = None,
    stage: Stage | str | None = None,
    current_stage: Stage | str | None = None,
    reason: str | None = None,
    archived_from: PointStatus | str | None = None,
    needs_input: bool = False,
    paused: bool = False,
    stale: bool = False,
    revise: bool = False,
    revision_pending: bool = False,
    revision_unchecked: bool = False,
    queued_from: PointStatus | str | None = None,
) -> TransitionResult:
    """Pure transition function (plan §5.2). Raises :class:`InvalidTransition`.

    Context keywords:

    * ``origin`` — needed by ``dequeue`` (back to the origin's entry status when ``queued_from`` is
      not given) and as the fallback of ``restore`` when ``archived_from`` is unknown;
    * ``queued_from`` — status the point had before a verify job queued it (``dequeue`` returns to
      any :data:`QUEUEABLE_STATUSES` value);
    * ``outcome`` — ``finish_verify``: one of :data:`VERIFICATION_OUTCOMES`;
    * ``direction_confirmed`` / ``primary_venue`` — ``select`` needs both;
    * ``stage`` — target stage of ``start_work`` (default planning) and ``advance_stage`` (required);
    * ``current_stage`` — the point's stage (``advance_stage``);
    * ``reason`` — makes a backward ``advance_stage`` legal;
    * ``archived_from`` — status before archiving (``restore``);
    * ``needs_input`` / ``paused`` — flags; ``start_verify`` is refused while either is set;
    * ``stale`` — true for a stale point, one checked under the earlier reasoning rule, or one whose
      card is not the text its reasoning check judged.
      A pending revision or eligible on-demand ``revise`` also allows ``recheck``;
    * ``revision_unchecked`` — the verdict is older than the card's last revision: refuses ``select``.
    """
    try:
        status = PointStatus(status)
    except ValueError:
        raise InvalidTransition(status, action, "not_allowed") from None
    try:
        action = Action(action)
    except ValueError:
        raise InvalidTransition(status, action, "not_allowed") from None
    S, A = PointStatus, Action

    if action is A.ARCHIVE:
        if status is S.ARCHIVED:
            raise InvalidTransition(status, action, "already_archived")
        return TransitionResult(S.ARCHIVED)

    if action is A.APPLY_EVIDENCE:
        if status not in (S.VERIFIED, S.INCONCLUSIVE, S.BELOW_BAR, S.REJECTED):
            raise InvalidTransition(status, action)
        if outcome is None:
            raise InvalidTransition(status, action, "missing_outcome")
        try:
            result = PointStatus(outcome)
        except ValueError:
            raise InvalidTransition(status, action, "invalid_outcome", outcome=str(outcome)) from None
        if result not in (S.VERIFIED, S.INCONCLUSIVE, S.REJECTED):
            raise InvalidTransition(status, action, "invalid_outcome", outcome=str(outcome))
        return TransitionResult(result)

    if status is S.DRAFT:
        if action is A.CONFIRM:
            return TransitionResult(S.UNVERIFIED)
        if action is A.REQUEST_VERIFY:
            raise InvalidTransition(status, action, "not_confirmed")

    elif status is S.CANDIDATE:
        if action is A.ENQUEUE:
            return TransitionResult(S.QUEUED)
        if action is A.AGE_OUT:
            return TransitionResult(S.ARCHIVED)

    elif status is S.UNVERIFIED:
        if action is A.REQUEST_VERIFY:
            return TransitionResult(S.QUEUED)

    elif status is S.QUEUED:
        if action is A.DEQUEUE:
            if queued_from is not None:
                try:
                    target = PointStatus(queued_from)
                except ValueError:
                    raise InvalidTransition(
                        status, action, "not_allowed", queued_from=str(queued_from)
                    ) from None
                if target not in QUEUEABLE_STATUSES:
                    raise InvalidTransition(status, action, "not_allowed", queued_from=target.value)
                return TransitionResult(target)
            if origin is None:
                raise InvalidTransition(status, action, "missing_origin")
            return TransitionResult(_entry_status(origin, status, action))
        if action is A.START_VERIFY:
            if needs_input:
                raise InvalidTransition(status, action, "needs_input")
            if paused:
                raise InvalidTransition(status, action, "paused")
            return TransitionResult(S.VERIFYING)

    elif status is S.VERIFYING:
        if action is A.FINISH_VERIFY:
            if outcome is None:
                raise InvalidTransition(status, action, "missing_outcome")
            try:
                result = PointStatus(outcome)
            except ValueError:
                raise InvalidTransition(status, action, "invalid_outcome", outcome=str(outcome)) from None
            if result not in VERIFICATION_OUTCOMES:
                raise InvalidTransition(status, action, "invalid_outcome", outcome=str(outcome))
            return TransitionResult(result)
        if action is A.ABORT:
            return TransitionResult(S.QUEUED)

    elif status is S.INCONCLUSIVE:
        if action is A.RETRY:
            return TransitionResult(S.QUEUED)

    if action is A.RECHECK and status in (S.VERIFIED, S.BELOW_BAR, S.REJECTED):
        if not stale and not revision_pending and not revise:
            raise InvalidTransition(status, action, "not_stale")
        return TransitionResult(S.QUEUED)

    if status is S.VERIFIED:
        if action is A.SELECT:
            if revision_unchecked:
                raise InvalidTransition(status, action, "revision_pending")
            if not direction_confirmed:
                raise InvalidTransition(status, action, "direction_not_confirmed")
            if not primary_venue:
                raise InvalidTransition(status, action, "primary_venue_missing")
            return TransitionResult(S.SELECTED)

    elif status is S.SELECTED:
        if action is A.START_WORK:
            target = _stage(stage, status, action) or Stage.PLANNING
            return TransitionResult(S.IN_PROGRESS, target, stage_changed=True)

    elif status is S.IN_PROGRESS:
        if action is A.ADVANCE_STAGE:
            target = _stage(stage, status, action)
            if target is None:
                raise InvalidTransition(status, action, "stage_missing")
            current = _stage(current_stage, status, action)
            if current is not None:
                delta = STAGE_ORDER.index(target) - STAGE_ORDER.index(current)
                if delta == 0:
                    raise InvalidTransition(status, action, "stage_unchanged", stage=str(target))
                if delta < 0 and not (reason and reason.strip()):
                    raise InvalidTransition(
                        status, action, "stage_backward_needs_reason", stage=str(target), current=str(current)
                    )
            return TransitionResult(S.IN_PROGRESS, target, stage_changed=True)
        if action is A.COMPLETE:
            return TransitionResult(S.COMPLETED)

    elif status is S.ARCHIVED:
        if action is A.RESTORE:
            target_status: PointStatus | None = None
            if archived_from is not None:
                try:
                    target_status = PointStatus(archived_from)
                except ValueError:
                    target_status = None
            if target_status is None or target_status is S.ARCHIVED:
                if origin is None:
                    raise InvalidTransition(status, action, "restore_target_unknown")
                target_status = _entry_status(origin, status, action)
            if target_status is S.VERIFYING:
                # Archiving interrupted the verification; nothing is verifying it any more.
                target_status = S.QUEUED
            return TransitionResult(target_status)
        if action is A.PURGE:
            return TransitionResult(S.ARCHIVED, purge=True)

    if action is A.ADVANCE_STAGE:
        raise InvalidTransition(status, action, "stage_not_in_progress")
    raise InvalidTransition(status, action)


def next_status(status: PointStatus | str, action: Action | str, **ctx: Any) -> PointStatus:
    """The status after ``action`` (see :func:`plan_transition` for ``ctx``); raises
    :class:`InvalidTransition`. ``purge`` returns ``archived`` (the point is then removed)."""
    return plan_transition(status, action, **ctx).status


def allowed_actions(
    point: ResearchPoint,
    *,
    direction_confirmed: bool | None = None,
    primary_venue: str | None = None,
    reason_available: bool = True,
) -> list[Action]:
    """Actions that can currently be applied to ``point``, in :class:`Action` order.

    Flags (``needs_input``, ``paused``) and the point's own data (origin, stage, ``archived_from``) are
    taken into account. Context only known to the caller is optimistic when left ``None``:
    ``select`` is listed for a verified point unless ``direction_confirmed=False`` or
    ``primary_venue=""`` is passed. ``advance_stage`` is listed when some target stage is reachable
    (backward moves count only while ``reason_available``).
    """
    from orange_core.points.model import revision_pending, revision_unchecked, verdict_outdated

    actions: list[Action] = []
    base: dict[str, Any] = {
        "origin": point.origin,
        "current_stage": point.stage,
        "archived_from": point.archived_from,
        "needs_input": point.flags.needs_input,
        "paused": point.flags.paused,
        "stale": verdict_outdated(point),
        "revision_pending": revision_pending(point),
        "revision_unchecked": revision_unchecked(point),
        "direction_confirmed": True if direction_confirmed is None else direction_confirmed,
        "primary_venue": "?" if primary_venue is None else primary_venue,
    }
    for action in Action:
        if action is Action.APPLY_EVIDENCE:
            continue  # internal: only PointService.record_evidence applies it
        candidates: Iterable[dict[str, Any]]
        if action is Action.FINISH_VERIFY:
            candidates = [{"outcome": PointStatus.VERIFIED}]
        elif action is Action.ADVANCE_STAGE:
            candidates = [{"stage": s, "reason": "x" if reason_available else None} for s in STAGE_ORDER]
        else:
            candidates = [{}]
        for extra in candidates:
            try:
                plan_transition(point.status, action, **{**base, **extra})
            except InvalidTransition:
                continue
            actions.append(action)
            break
    return actions
