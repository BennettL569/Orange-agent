"""Confirming a card draft (plan §5.2.1: "你确认后，状态变为 unverified").

A point the user adds through the board or ``orange point add`` starts as a **draft**: the ``draft`` job
(:mod:`orange_core.explore.drafting`) completes the card and may ask about missing information. The user
then confirms the card, possibly with last edits; :func:`confirm_draft` does that and withdraws the open
questions about the draft (they only served to complete it; a confirmed card no longer waits for them).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from orange_core.events.envelope import Actor

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.points.model import ResearchPoint
    from orange_core.points.service import PointService
    from orange_core.questions import QuestionService

__all__ = ["CONFIRM_CANCEL_REASON", "confirm_draft"]

#: ``question.cancelled`` reason of the questions withdrawn by a confirmation.
CONFIRM_CANCEL_REASON = "point_confirmed"


def confirm_draft(
    points: PointService,
    questions: QuestionService | None,
    pid: str,
    *,
    patch: Mapping[str, Any] | None = None,
    expected_revision: int | None = None,
    actor: Actor | None = None,
    idem: str | None = None,
) -> ResearchPoint:
    """Confirm the draft ``pid`` (:meth:`PointService.confirm`) and cancel its open questions. Both
    happen under the workspace lock; raises what :meth:`PointService.confirm` raises."""
    actor = actor or Actor.user()
    with points.ws.transaction():
        point = points.confirm(pid, patch=patch, expected_revision=expected_revision, actor=actor, idem=idem)
        if questions is not None and questions.list(point_id=pid):
            questions.cancel_open(CONFIRM_CANCEL_REASON, actor, point_id=pid)
        return points.get(point.id)
