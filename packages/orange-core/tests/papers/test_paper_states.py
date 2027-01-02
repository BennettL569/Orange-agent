"""Paper state machine: every (status, action) pair against the documented table (plan §5.14
"状态机穷举")."""

from __future__ import annotations

import itertools

import pytest
from orange_core.i18n import error_message
from orange_core.papers.states import (
    USER_ACTIONS,
    InvalidPaperTransition,
    PaperAction,
    PaperStatus,
    allowed_actions,
    plan_transition,
)

S = PaperStatus
A = PaperAction
ACTIVE = [s for s in S if s not in (S.CANCELLED, S.ARCHIVED)]

#: (status, action) → target, exactly as docs/dev/WRITING.md §2 states it (context checks passed).
EXPECTED: dict[tuple[PaperStatus, PaperAction], PaperStatus] = {
    (S.DRAFT, A.PROPOSE_OUTLINE): S.OUTLINE_PENDING,
    (S.OUTLINE_PENDING, A.PROPOSE_OUTLINE): S.OUTLINE_PENDING,
    (S.OUTLINE_CONFIRMED, A.PROPOSE_OUTLINE): S.OUTLINE_PENDING,
    (S.DRAFT, A.CONFIRM_OUTLINE): S.OUTLINE_CONFIRMED,
    (S.OUTLINE_PENDING, A.CONFIRM_OUTLINE): S.OUTLINE_CONFIRMED,
    (S.OUTLINE_CONFIRMED, A.WRITE_SECTION): S.DRAFTING,
    (S.DRAFTING, A.WRITE_SECTION): S.DRAFTING,
    (S.BUILT, A.WRITE_SECTION): S.DRAFTING,
    (S.REVISING, A.WRITE_SECTION): S.REVISING,
    (S.SUBMITTABLE, A.WRITE_SECTION): S.REVISING,
    (S.DRAFT, A.BUILD): S.DRAFT,
    (S.OUTLINE_PENDING, A.BUILD): S.OUTLINE_PENDING,
    (S.OUTLINE_CONFIRMED, A.BUILD): S.BUILT,
    (S.DRAFTING, A.BUILD): S.BUILT,
    (S.BUILT, A.BUILD): S.BUILT,
    (S.REVIEWING, A.BUILD): S.REVIEWING,
    (S.REVISING, A.BUILD): S.REVISING,
    (S.SUBMITTABLE, A.BUILD): S.SUBMITTABLE,
    (S.BUILT, A.START_REVIEW): S.REVIEWING,
    (S.REVISING, A.START_REVIEW): S.REVIEWING,
    (S.REVIEWING, A.FINISH_REVIEW): S.REVISING,
    (S.BUILT, A.MARK_SUBMITTABLE): S.SUBMITTABLE,
    (S.REVISING, A.MARK_SUBMITTABLE): S.SUBMITTABLE,
    (S.SUBMITTABLE, A.REOPEN): S.REVISING,
    **{(s, A.CANCEL): S.CANCELLED for s in ACTIVE},
    **{(s, A.ARCHIVE): S.ARCHIVED for s in S if s is not S.ARCHIVED},
    (S.CANCELLED, A.RESUME): S.DRAFT,  # no status_before given
    (S.ARCHIVED, A.RESTORE): S.DRAFT,
}


#: Every check passes and the paper still cannot be marked: what comes first.
FIRST = {S.DRAFT: "outline_first", S.OUTLINE_PENDING: "outline_first", S.OUTLINE_CONFIRMED: "build_first", S.DRAFTING: "build_first"}


@pytest.mark.parametrize(("status", "action"), list(itertools.product(S, A)))
def test_every_pair(status: PaperStatus, action: PaperAction) -> None:
    expected = EXPECTED.get((status, action))
    if expected is None:
        with pytest.raises(InvalidPaperTransition) as info:
            plan_transition(status, action, gates_passed=True)
        reason = FIRST.get(status, "not_allowed") if action is A.MARK_SUBMITTABLE else "not_allowed"
        assert info.value.details == {"status": status.value, "action": action.value, "reason": reason}
        assert action not in allowed_actions(status)
        return
    step = plan_transition(status, action, gates_passed=True)
    assert step.to_status is expected and step.from_status is status
    assert action in allowed_actions(status)


def test_the_refusal_says_what_comes_first() -> None:
    for status, reason in FIRST.items():
        words = {"outline_first": "请先确认大纲，再编译一次 PDF", "build_first": "请先编译一次 PDF"}[reason]
        assert words in error_message("papers.invalid_transition", "zh-CN", status=status.value, reason=reason)


def test_context_checks() -> None:
    with pytest.raises(InvalidPaperTransition) as info:
        plan_transition(S.BUILT, A.MARK_SUBMITTABLE, gates_passed=False)
    assert info.value.details["reason"] == "gates_failed"
    with pytest.raises(InvalidPaperTransition) as info:
        plan_transition(S.OUTLINE_PENDING, A.CONFIRM_OUTLINE, actor_kind="agent")
    assert info.value.details["reason"] == "user_only"
    with pytest.raises(InvalidPaperTransition) as info:
        plan_transition(S.REVISING, A.START_REVIEW, review_round=3, max_review_rounds=3)
    assert info.value.details["reason"] == "rounds_exhausted"
    assert (
        plan_transition(S.REVISING, A.START_REVIEW, review_round=2, max_review_rounds=3).to_status
        is S.REVIEWING
    )


@pytest.mark.parametrize("status", ACTIVE)
def test_cancel_and_resume_return_to_the_status(status: PaperStatus) -> None:
    step = plan_transition(status, A.CANCEL)
    assert step.status_before is status
    back = plan_transition(S.CANCELLED, A.RESUME, status_before=step.status_before)
    assert back.to_status is status


@pytest.mark.parametrize("status", [s for s in S if s is not S.ARCHIVED])
def test_archive_and_restore_return_to_the_status(status: PaperStatus) -> None:
    step = plan_transition(status, A.ARCHIVE)
    assert step.status_before is status
    assert plan_transition(S.ARCHIVED, A.RESTORE, status_before=status).to_status is status


def test_odd_previous_statuses_fall_back_to_draft() -> None:
    assert plan_transition(S.CANCELLED, A.RESUME, status_before="cancelled").to_status is S.DRAFT
    assert plan_transition(S.ARCHIVED, A.RESTORE, status_before="archived").to_status is S.DRAFT
    assert plan_transition(S.ARCHIVED, A.RESTORE, status_before="nonsense").to_status is S.DRAFT


def test_user_actions_are_the_documented_ones() -> None:
    assert {a.value for a in USER_ACTIONS} == {
        "confirm_outline", "mark_submittable", "reopen", "cancel", "resume", "archive", "restore"
    }  # fmt: skip
