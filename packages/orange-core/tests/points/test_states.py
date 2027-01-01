"""Exhaustive tests of the research-point state machine (plan §5.2)."""

from __future__ import annotations

import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.errors import OrangeError
from orange_core.points.model import (
    PointFlags,
    PointRevision,
    ReasoningReview,
    ResearchPoint,
    revision_unchecked,
)
from orange_core.points.states import (
    QUEUEABLE_STATUSES,
    STAGE_ORDER,
    VERIFICATION_OUTCOMES,
    Action,
    InvalidTransition,
    PointStatus,
    Stage,
    allowed_actions,
    next_status,
    origin_status,
    plan_transition,
)
from orange_core.shared_types import Origin

S, A = PointStatus, Action

# Context that satisfies every guard; per-origin expectations follow.
FULL_CTX = {
    "outcome": S.VERIFIED,
    "direction_confirmed": True,
    "primary_venue": "ccf-a",
    "stage": Stage.EXPERIMENTING,
    "current_stage": Stage.PLANNING,
    "archived_from": S.VERIFIED,
    "stale": True,
}


def expected(status: PointStatus, action: Action, origin: Origin) -> PointStatus | None:
    """Hand-written transition table of plan §5.2 (None = not allowed)."""
    if action is A.ARCHIVE:
        return None if status is S.ARCHIVED else S.ARCHIVED
    table = {
        (S.CANDIDATE, A.ENQUEUE): S.QUEUED,
        (S.CANDIDATE, A.AGE_OUT): S.ARCHIVED,
        (S.DRAFT, A.CONFIRM): S.UNVERIFIED,
        (S.UNVERIFIED, A.REQUEST_VERIFY): S.QUEUED,
        (S.QUEUED, A.DEQUEUE): S.UNVERIFIED if origin is Origin.USER else S.CANDIDATE,
        (S.QUEUED, A.START_VERIFY): S.VERIFYING,
        (S.VERIFYING, A.FINISH_VERIFY): S.VERIFIED,
        (S.VERIFYING, A.ABORT): S.QUEUED,
        (S.INCONCLUSIVE, A.RETRY): S.QUEUED,
        (S.VERIFIED, A.RECHECK): S.QUEUED,  # FULL_CTX stale
        (S.BELOW_BAR, A.RECHECK): S.QUEUED,
        (S.REJECTED, A.RECHECK): S.QUEUED,
        (S.VERIFIED, A.SELECT): S.SELECTED,
        (S.SELECTED, A.START_WORK): S.IN_PROGRESS,
        (S.IN_PROGRESS, A.ADVANCE_STAGE): S.IN_PROGRESS,
        (S.IN_PROGRESS, A.COMPLETE): S.COMPLETED,
        (S.ARCHIVED, A.RESTORE): S.VERIFIED,  # FULL_CTX archived_from
        (S.ARCHIVED, A.PURGE): S.ARCHIVED,
        # apply_evidence is internal; FULL_CTX outcome is verified
        (S.VERIFIED, A.APPLY_EVIDENCE): S.VERIFIED,
        (S.INCONCLUSIVE, A.APPLY_EVIDENCE): S.VERIFIED,
        (S.BELOW_BAR, A.APPLY_EVIDENCE): S.VERIFIED,
        (S.REJECTED, A.APPLY_EVIDENCE): S.VERIFIED,
    }
    return table.get((status, action))


@pytest.mark.parametrize("origin", list(Origin))
@pytest.mark.parametrize(("status", "action"), list(itertools.product(PointStatus, Action)))
def test_transition_table_is_exhaustive(status: PointStatus, action: Action, origin: Origin) -> None:
    want = expected(status, action, origin)
    if want is None:
        with pytest.raises(InvalidTransition) as info:
            plan_transition(status, action, origin=origin, **FULL_CTX)
        assert info.value.status == status.value
        assert info.value.action == action.value
        assert info.value.details["reason"] in {
            "not_allowed",
            "stage_not_in_progress",
            "not_confirmed",
            "already_archived",
        }
    else:
        result = plan_transition(status, action, origin=origin, **FULL_CTX)
        assert result.status is want
        assert next_status(status, action, origin=origin, **FULL_CTX) is want
        assert result.purge is (action is A.PURGE)


def test_every_status_and_action_has_stable_values() -> None:
    assert [s.value for s in PointStatus] == [
        "draft",
        "candidate",
        "unverified",
        "queued",
        "verifying",
        "verified",
        "inconclusive",
        "below_bar",
        "rejected",
        "selected",
        "in_progress",
        "completed",
        "archived",
    ]
    assert [s.value for s in Stage] == ["planning", "experimenting", "analyzing", "writing", "reviewing"]
    assert STAGE_ORDER == tuple(Stage)
    assert len(Action) == 18
    assert Action.RECHECK.value == "recheck"
    assert Action.APPLY_EVIDENCE.value == "apply_evidence"


@pytest.mark.parametrize("status", [S.VERIFIED, S.BELOW_BAR, S.REJECTED])
def test_recheck_needs_the_stale_flag(status: PointStatus) -> None:
    """Regression: a concluded point flagged "needs re-checking" (direction changed, point.md edited
    and synced) could never be verified again; one that nothing invalidated still cannot."""
    assert plan_transition(status, A.RECHECK, stale=True).status is S.QUEUED
    assert plan_transition(status, A.RECHECK, revision_pending=True).status is S.QUEUED
    with pytest.raises(InvalidTransition) as info:
        plan_transition(status, A.RECHECK)
    assert info.value.details["reason"] == "not_stale"


@pytest.mark.parametrize("target", sorted(QUEUEABLE_STATUSES))
def test_dequeue_can_return_to_any_queueable_status(target: PointStatus) -> None:
    assert plan_transition(S.QUEUED, A.DEQUEUE, queued_from=target).status is target
    assert plan_transition(S.QUEUED, A.DEQUEUE, queued_from=target.value).status is target


@pytest.mark.parametrize(
    "bad", [s for s in PointStatus if s not in QUEUEABLE_STATUSES] + ["bogus"]
)
def test_dequeue_refuses_non_queueable_targets(bad: PointStatus | str) -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.QUEUED, A.DEQUEUE, queued_from=bad)
    assert info.value.reason == "not_allowed"


def test_allowed_actions_permits_recheck_when_revision_is_pending() -> None:
    from datetime import UTC, datetime

    rev = PointRevision(ts=datetime(2026, 12, 28, tzinfo=UTC), seq=5)
    for status in (S.REJECTED, S.BELOW_BAR, S.VERIFIED):
        plain = _point(status)
        assert A.RECHECK not in allowed_actions(plain)
        with_rev = _point(status, revisions=[rev])
        assert A.RECHECK in allowed_actions(with_rev)


def test_allowed_actions_offer_the_recheck_of_the_earlier_review_rule() -> None:
    reviews = [ReasoningReview(model=f"x:{f}", family=f, passed=True) for f in "ab"]
    for status in (S.REJECTED, S.BELOW_BAR, S.VERIFIED):
        assert A.RECHECK in allowed_actions(_point(status, reasoning_reviews=reviews))


@pytest.mark.parametrize(("evidence", "allowed"), [("reasoning", False), (None, False), ("experiment", True)])
def test_select_waits_for_the_check_of_a_revised_card(evidence: str | None, allowed: bool) -> None:
    from datetime import UTC, datetime

    rev = PointRevision(ts=datetime(2026, 12, 28, tzinfo=UTC), seq=5)
    point = _point(S.VERIFIED, revisions=[rev], evidence_type=evidence)
    assert (A.SELECT in allowed_actions(point)) == allowed
    assert revision_unchecked(point) != allowed
    context = {"direction_confirmed": True, "primary_venue": "v"}
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.VERIFIED, A.SELECT, revision_unchecked=True, **context)
    assert info.value.reason == "revision_pending"


def test_invalid_transition_error_contract() -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.CANDIDATE, A.SELECT)
    err = info.value
    assert isinstance(err, OrangeError)
    assert err.code == "point.invalid_transition"
    assert err.http_status == 409
    assert err.to_dict()["details"] == {"status": "candidate", "action": "select", "reason": "not_allowed"}


@pytest.mark.parametrize("bad", ["nope", "", "ARCHIVED"])
def test_unknown_status_or_action_is_invalid(bad: str) -> None:
    with pytest.raises(InvalidTransition):
        plan_transition(bad, A.ARCHIVE)
    with pytest.raises(InvalidTransition):
        plan_transition(S.CANDIDATE, bad)


def test_string_values_are_accepted() -> None:
    assert next_status("candidate", "enqueue") is S.QUEUED


# --- guards -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("needs_input", "paused", "reason"),
    [(True, False, "needs_input"), (False, True, "paused"), (True, True, "needs_input")],
)
def test_start_verify_is_blocked_by_flags(needs_input: bool, paused: bool, reason: str) -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.QUEUED, A.START_VERIFY, needs_input=needs_input, paused=paused)
    assert info.value.reason == reason
    assert plan_transition(S.QUEUED, A.START_VERIFY).status is S.VERIFYING


@pytest.mark.parametrize("action", [a for a in Action if a is not A.START_VERIFY])
def test_flags_only_guard_start_verify(action: Action) -> None:
    for status in PointStatus:
        want = expected(status, action, Origin.USER)
        if want is None:
            continue
        got = plan_transition(status, action, origin=Origin.USER, needs_input=True, paused=True, **FULL_CTX)
        assert got.status is want


@pytest.mark.parametrize("outcome", sorted(VERIFICATION_OUTCOMES))
def test_finish_verify_outcomes(outcome: PointStatus) -> None:
    assert next_status(S.VERIFYING, A.FINISH_VERIFY, outcome=outcome) is outcome
    assert next_status(S.VERIFYING, A.FINISH_VERIFY, outcome=outcome.value) is outcome


@pytest.mark.parametrize("outcome", [s for s in PointStatus if s not in VERIFICATION_OUTCOMES] + ["bogus"])
def test_finish_verify_rejects_other_outcomes(outcome: PointStatus | str) -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.VERIFYING, A.FINISH_VERIFY, outcome=outcome)
    assert info.value.reason == "invalid_outcome"


def test_finish_verify_needs_outcome() -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.VERIFYING, A.FINISH_VERIFY)
    assert info.value.reason == "missing_outcome"


# --- apply_evidence (design §5, test 18) --------------------------------------------------------


@pytest.mark.parametrize("status", [S.VERIFIED, S.INCONCLUSIVE, S.BELOW_BAR, S.REJECTED])
@pytest.mark.parametrize("outcome", [S.VERIFIED, S.INCONCLUSIVE, S.REJECTED])
def test_apply_evidence_transitions(status: PointStatus, outcome: PointStatus) -> None:
    assert next_status(status, A.APPLY_EVIDENCE, outcome=outcome) is outcome


@pytest.mark.parametrize(
    "status",
    [s for s in PointStatus if s not in (S.VERIFIED, S.INCONCLUSIVE, S.BELOW_BAR, S.REJECTED)],
)
def test_apply_evidence_refused_from_other_statuses(status: PointStatus) -> None:
    with pytest.raises(InvalidTransition):
        plan_transition(status, A.APPLY_EVIDENCE, outcome=S.VERIFIED)


def test_apply_evidence_needs_a_valid_outcome() -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.VERIFIED, A.APPLY_EVIDENCE)
    assert info.value.reason == "missing_outcome"
    for bad in (S.BELOW_BAR, S.SELECTED, "bogus"):
        with pytest.raises(InvalidTransition) as info:
            plan_transition(S.VERIFIED, A.APPLY_EVIDENCE, outcome=bad)
        assert info.value.reason == "invalid_outcome"


@pytest.mark.parametrize("status", list(PointStatus))
def test_apply_evidence_absent_from_allowed_actions(status: PointStatus) -> None:
    extra: dict[str, object] = {}
    if status is S.IN_PROGRESS:
        extra["stage"] = Stage.PLANNING
    if status is S.ARCHIVED:
        extra["archived_from"] = S.VERIFIED
    assert A.APPLY_EVIDENCE not in allowed_actions(_point(status, **extra))


def test_apply_evidence_refused_by_generic_transition(workspace) -> None:
    from orange_core.points.service import PointService

    svc = PointService(workspace)
    point = svc.add_user_point("an idea")
    with pytest.raises(InvalidTransition) as info:
        svc.transition(point.id, A.APPLY_EVIDENCE, outcome=S.VERIFIED)
    assert info.value.reason == "not_allowed"


@pytest.mark.parametrize(
    ("confirmed", "venue", "reason"),
    [
        (False, "ccf-a", "direction_not_confirmed"),
        (True, None, "primary_venue_missing"),
        (True, "", "primary_venue_missing"),
        (False, None, "direction_not_confirmed"),
    ],
)
def test_select_requires_direction_and_primary_venue(confirmed: bool, venue: str | None, reason: str) -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.VERIFIED, A.SELECT, direction_confirmed=confirmed, primary_venue=venue)
    assert info.value.reason == reason
    assert next_status(S.VERIFIED, A.SELECT, direction_confirmed=True, primary_venue="x") is S.SELECTED


@pytest.mark.parametrize("origin", list(Origin))
def test_dequeue_returns_to_origin_status(origin: Origin) -> None:
    assert next_status(S.QUEUED, A.DEQUEUE, origin=origin) is origin_status(origin)
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.QUEUED, A.DEQUEUE)
    assert info.value.reason == "missing_origin"


def test_start_work_stage() -> None:
    default = plan_transition(S.SELECTED, A.START_WORK)
    assert (default.status, default.stage, default.stage_changed) == (S.IN_PROGRESS, Stage.PLANNING, True)
    for stage in Stage:
        assert plan_transition(S.SELECTED, A.START_WORK, stage=stage).stage is stage


@pytest.mark.parametrize(("current", "target"), list(itertools.product(Stage, Stage)))
def test_advance_stage_ordering(current: Stage, target: Stage) -> None:
    delta = STAGE_ORDER.index(target) - STAGE_ORDER.index(current)
    if delta > 0:
        result = plan_transition(S.IN_PROGRESS, A.ADVANCE_STAGE, current_stage=current, stage=target)
        assert (result.status, result.stage) == (S.IN_PROGRESS, target)
        return
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.IN_PROGRESS, A.ADVANCE_STAGE, current_stage=current, stage=target)
    assert info.value.reason == ("stage_unchanged" if delta == 0 else "stage_backward_needs_reason")
    for blank in ("", "   "):
        with pytest.raises(InvalidTransition):
            plan_transition(S.IN_PROGRESS, A.ADVANCE_STAGE, current_stage=current, stage=target, reason=blank)
    if delta < 0:
        result = plan_transition(
            S.IN_PROGRESS,
            A.ADVANCE_STAGE,
            current_stage=current,
            stage=target,
            reason="reviewer asked for a new run",
        )
        assert result.stage is target
    else:
        with pytest.raises(InvalidTransition):
            plan_transition(S.IN_PROGRESS, A.ADVANCE_STAGE, current_stage=current, stage=target, reason="why")


def test_advance_stage_needs_a_target() -> None:
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.IN_PROGRESS, A.ADVANCE_STAGE, current_stage=Stage.PLANNING)
    assert info.value.reason == "stage_missing"
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.SELECTED, A.ADVANCE_STAGE, stage=Stage.WRITING)
    assert info.value.reason == "stage_not_in_progress"


def test_non_stage_actions_leave_stage_alone() -> None:
    result = plan_transition(S.IN_PROGRESS, A.COMPLETE)
    assert result.stage_changed is False and result.stage is None


@pytest.mark.parametrize("archived_from", [s for s in PointStatus if s is not S.ARCHIVED])
def test_restore_returns_to_archived_from(archived_from: PointStatus) -> None:
    got = next_status(S.ARCHIVED, A.RESTORE, archived_from=archived_from, origin=Origin.AGENT)
    assert got is (S.QUEUED if archived_from is S.VERIFYING else archived_from)


@pytest.mark.parametrize("origin", list(Origin))
@pytest.mark.parametrize("archived_from", [None, S.ARCHIVED, "garbage"])
def test_restore_falls_back_to_origin(origin: Origin, archived_from: object) -> None:
    assert next_status(S.ARCHIVED, A.RESTORE, archived_from=archived_from, origin=origin) is origin_status(
        origin
    )
    with pytest.raises(InvalidTransition) as info:
        plan_transition(S.ARCHIVED, A.RESTORE, archived_from=archived_from)
    assert info.value.reason == "restore_target_unknown"


@pytest.mark.parametrize("status", list(PointStatus))
def test_purge_only_from_archived(status: PointStatus) -> None:
    if status is S.ARCHIVED:
        assert plan_transition(status, A.PURGE).purge is True
    else:
        with pytest.raises(InvalidTransition):
            plan_transition(status, A.PURGE)


def test_unknown_context_keyword_is_a_type_error() -> None:
    with pytest.raises(TypeError):
        plan_transition(S.CANDIDATE, A.ENQUEUE, bogus=True)  # type: ignore[call-arg]


# --- allowed_actions --------------------------------------------------------------------------


def _point(status: PointStatus, origin: Origin = Origin.USER, **extra: object) -> ResearchPoint:
    return ResearchPoint(id="P0001", origin=origin, title="t", status=status, **extra)


@pytest.mark.parametrize("origin", list(Origin))
@pytest.mark.parametrize("status", list(PointStatus))
def test_allowed_actions_match_table(status: PointStatus, origin: Origin) -> None:
    extra: dict[str, object] = {}
    if status is S.IN_PROGRESS:
        extra["stage"] = Stage.PLANNING
    if status is S.ARCHIVED:
        extra["archived_from"] = S.VERIFIED
    got = set(allowed_actions(_point(status, origin, **extra)))
    # recheck needs the stale flag, which these points do not carry; apply_evidence is internal
    want = {
        a for a in Action if expected(status, a, origin) is not None and a not in (A.RECHECK, A.APPLY_EVIDENCE)
    }
    assert got == want
    stale = _point(status, origin, flags=PointFlags(stale=True), **extra)
    assert (A.RECHECK in allowed_actions(stale)) is (expected(status, A.RECHECK, origin) is not None)


def test_allowed_actions_apply_flags_and_context() -> None:
    queued = _point(S.QUEUED, flags=PointFlags(open_blocking_questions={"Q0001"}))
    assert A.START_VERIFY not in allowed_actions(queued)
    paused = _point(S.QUEUED, flags=PointFlags(paused=True))
    assert A.START_VERIFY not in allowed_actions(paused)
    verified = _point(S.VERIFIED)
    assert A.SELECT in allowed_actions(verified)
    assert A.SELECT not in allowed_actions(verified, direction_confirmed=False)
    assert A.SELECT not in allowed_actions(verified, primary_venue="")
    reviewing = _point(S.IN_PROGRESS, stage=Stage.REVIEWING)
    assert A.ADVANCE_STAGE in allowed_actions(reviewing)
    assert A.ADVANCE_STAGE not in allowed_actions(reviewing, reason_available=False)
    assert allowed_actions(_point(S.ARCHIVED)) == [A.RESTORE, A.PURGE]  # falls back to origin


# --- properties -------------------------------------------------------------------------------

_ctx = st.fixed_dictionaries(
    {
        "origin": st.sampled_from(list(Origin)),
        "outcome": st.one_of(st.none(), st.sampled_from(list(PointStatus))),
        "direction_confirmed": st.booleans(),
        "primary_venue": st.one_of(st.none(), st.just(""), st.just("ccf-b")),
        "stage": st.one_of(st.none(), st.sampled_from(list(Stage))),
        "current_stage": st.one_of(st.none(), st.sampled_from(list(Stage))),
        "reason": st.one_of(st.none(), st.just("because")),
        "archived_from": st.one_of(st.none(), st.sampled_from(list(PointStatus))),
        "needs_input": st.booleans(),
        "paused": st.booleans(),
    }
)


@given(status=st.sampled_from(list(PointStatus)), action=st.sampled_from(list(Action)), ctx=_ctx)
def test_transition_is_total_and_consistent(status: PointStatus, action: Action, ctx: dict) -> None:
    try:
        result = plan_transition(status, action, **ctx)
    except InvalidTransition as exc:
        assert exc.code == "point.invalid_transition"
        return
    assert isinstance(result.status, PointStatus)
    # the result never depends on anything but the documented rules
    assert expected(status, action, ctx["origin"]) is not None
    if result.status is S.ARCHIVED and action is not A.RESTORE:
        assert action in (A.ARCHIVE, A.AGE_OUT, A.PURGE)
    if action is A.START_VERIFY:
        assert not ctx["needs_input"] and not ctx["paused"]
    if result.stage_changed:
        assert result.status is S.IN_PROGRESS and result.stage is not None


@given(
    steps=st.lists(st.tuples(st.sampled_from(list(Action)), _ctx), max_size=30),
    origin=st.sampled_from(list(Origin)),
)
def test_random_walks_stay_in_the_machine(steps: list, origin: Origin) -> None:
    status = origin_status(origin)
    stage: Stage | None = None
    archived_from: PointStatus | None = None
    for action, ctx in steps:
        ctx = {**ctx, "origin": origin, "current_stage": stage, "archived_from": archived_from}
        try:
            result = plan_transition(status, action, **ctx)
        except InvalidTransition:
            continue
        if result.purge:
            break
        if result.status is S.ARCHIVED and status is not S.ARCHIVED:
            archived_from = status
        if result.stage_changed:
            stage = result.stage
        status = result.status
        if status is S.IN_PROGRESS:
            assert stage is not None
