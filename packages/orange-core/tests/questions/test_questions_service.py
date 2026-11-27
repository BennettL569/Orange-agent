from __future__ import annotations

import asyncio
import sys
import threading
from datetime import UTC, datetime, timedelta

import pytest
from orange_core.clock import frozen_clock
from orange_core.config import patch_config
from orange_core.errors import ConflictError, NotFoundError, PermissionDenied, ValidationFailed
from orange_core.events import Actor
from orange_core.jobs import InMemoryJobContext
from orange_core.questions import (
    AnswerForbidden,
    AskPolicy,
    Assumption,
    AssumptionNotAllowed,
    Basis,
    BasisKind,
    InvalidAnswer,
    InvalidQuestion,
    Question,
    QuestionCancelForbidden,
    QuestionNotFound,
    QuestionNotOpen,
    QuestionService,
    QuestionStatus,
)
from orange_core.runtime_api import NeedsInput, QuestionCategory
from orange_core.workspace import open_workspace

USER = Actor.user("cli")
WEB = Actor.user("web")
AGENT = Actor.agent("explorer")
T0 = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
PAPER = Basis(kind=BasisKind.PAPER, ref="doi:10.1000/xyz", quote="we use lr=3e-4")


@pytest.fixture
def svc(workspace) -> QuestionService:
    return QuestionService(workspace)


def set_policy(ws, policy: str) -> None:
    ws.save_config(patch_config(ws.config, {"points": {"ask_policy": policy}}))


def events_of(ws, prefix: str):
    return [e for e in ws.events.iter_events() if e.type.startswith(prefix)]


def ask(svc: QuestionService, text: str = "Which dataset should P0007 use?", **kw) -> Question:
    kw.setdefault("category", "dataset")
    kw.setdefault("asked_by", "verifier")
    kw.setdefault("point_id", "P0007")
    return svc.ask(text, kw.pop("why", "It decides the test."), **kw)


# --- ask -----------------------------------------------------------------------------------------


def test_ask_creates_question_and_event_contract(workspace, svc):
    with frozen_clock(T0):
        q = ask(svc, options=["CIFAR-10", " ImageNet ", "", "CIFAR-10 "], job_id="J0001", stage="verify")
    assert q.id == "Q0001" and q.status is QuestionStatus.OPEN and q.revision == 1
    assert q.blocking is True and q.category is QuestionCategory.DATASET
    assert q.options == ["CIFAR-10", "ImageNet"]  # stripped, blanks and exact duplicates dropped
    assert (q.point_id, q.job_id, q.stage, q.asked_by) == ("P0007", "J0001", "verify", "verifier")
    assert q.created_at == T0 and q.ask_policy is AskPolicy.BALANCED

    (ev,) = events_of(workspace, "question.")
    assert ev.type == "question.created" and ev.subject == "Q0001"
    assert ev.actor == Actor.agent("verifier")
    # shared_types.py cross-module contract
    for key in ("display_id", "blocking", "point_id", "job_id", "category"):
        assert key in ev.data
    assert ev.data["display_id"] == "Q0001" and ev.data["blocking"] is True
    assert ev.data["point_id"] == "P0007" and ev.data["job_id"] == "J0001"
    assert ev.data["category"] == "dataset"


def test_ask_ids_are_sequential_and_bump_foundation_counter(workspace, svc):
    ids = [ask(svc, f"Question {i}?").id for i in range(3)]
    assert ids == ["Q0001", "Q0002", "Q0003"]
    assert workspace.state.counters["Q"] == 3


@pytest.mark.parametrize("category", list(QuestionCategory))
@pytest.mark.parametrize("policy", ["balanced", "strict"])
def test_blocking_is_computed_by_the_rule(workspace, svc, category, policy):
    from orange_core.questions.rules import is_blocking

    set_policy(workspace, policy)
    q = ask(svc, f"About {category}?", category=category)
    assert q.blocking is is_blocking(category, policy)
    assert q.ask_policy == policy


def test_ask_has_no_blocking_parameter(svc):
    with pytest.raises(TypeError):
        svc.ask("x?", "y", category="wording", asked_by="a", blocking=False)  # type: ignore[call-arg]


def test_ask_validation(svc):
    with pytest.raises(InvalidQuestion):
        ask(svc, "   ")
    with pytest.raises(InvalidQuestion):
        ask(svc, category="vibes")
    with pytest.raises(InvalidQuestion):
        ask(svc, asked_by=" ")
    with pytest.raises(InvalidQuestion):
        ask(svc, options=["a", 3])  # type: ignore[list-item]
    assert isinstance(InvalidQuestion(), ValidationFailed)


def test_options_as_a_single_string_are_refused(svc):
    """Regression: ``options="Yes"`` became ``["Y", "e", "s"]``."""
    with pytest.raises(InvalidQuestion):
        ask(svc, options="Yes")  # type: ignore[arg-type]
    assert ask(svc, options=None).options == []  # type: ignore[arg-type]


def test_options_differing_in_case_are_distinct(svc):
    """Regression: ``["mAP", "MAP"]`` was collapsed into one option."""
    q = ask(svc, "Which metric?", category="metric", options=["mAP", "MAP", "mAP ", "m\u00a0AP", "m AP"])
    assert q.options == ["mAP", "MAP", "m\u00a0AP"]  # NFKC / whitespace duplicates dropped only
    assert svc.answer(q.id, "MAP", actor=USER).option_index == 1


@pytest.mark.parametrize(
    ("answer", "index"),
    [("mAP", 0), ("MAP", 1), (" MAP ", 1), ("map", None), ("Top-1 accuracy", 2), ("top-1 accuracy.", 2)],
)
def test_answer_matches_options_exactly_first(svc, answer, index):
    q = ask(svc, "Which metric?", category="metric", options=["mAP", "MAP", "Top-1 accuracy"])
    r = svc.answer(q.id, answer, actor=USER)
    assert r.option_index == index and r.answer == answer.strip()


def test_answer_naming_another_option_than_option_index_is_refused(svc):
    q = ask(svc, options=["A", "B"])
    with pytest.raises(InvalidAnswer):
        svc.answer(q.id, "A", option_index=1, actor=USER)
    assert svc.get(q.id).is_open
    # free text alongside an index is fine
    r = svc.answer(q.id, "B, but only the train split", option_index=1, actor=USER)
    assert r.option_index == 1 and r.answer == "B, but only the train split"


def test_ask_dedupes_open_question_with_same_normalized_text_and_point(workspace, svc):
    q1 = ask(svc, "Which dataset should P0007 use?")
    q2 = ask(svc, "  which DATASET should P0007   use？", asked_by="other_role", category="metric")
    assert q2.id == q1.id
    assert len(events_of(workspace, "question.created")) == 1


def test_ask_does_not_dedupe_across_points_or_closed_questions(svc):
    q1 = ask(svc, "Same text?", point_id="P0001")
    q2 = ask(svc, "Same text?", point_id="P0002")
    q3 = ask(svc, "Same text?", point_id=None)
    q4 = ask(svc, "Same text?", point_id=None)
    assert len({q1.id, q2.id, q3.id}) == 3 and q4.id == q3.id
    svc.answer(q1.id, "yes", actor=USER)
    q5 = ask(svc, "Same text?", point_id="P0001")
    assert q5.id not in {q1.id, q2.id, q3.id}


def test_ask_dedupe_never_downgrades_blocking(svc):
    """A blocking re-ask is not swallowed by an open non-blocking question with the same text."""
    nb = ask(svc, "Shall we call it X?", category="wording")
    assert not nb.blocking
    b = ask(svc, "Shall we call it X?", category="hypothesis")
    assert b.blocking and b.id != nb.id
    # a non-blocking re-ask is satisfied by the oldest open match, a blocking one by the blocking match
    assert ask(svc, "Shall we call it X?", category="wording").id == nb.id
    assert ask(svc, "Shall we call it X?", category="metric").id == b.id
    svc.answer(nb.id, "yes", actor=USER)
    assert ask(svc, "Shall we call it X?", category="wording").id == b.id


def test_reask_from_another_job_joins_the_question(workspace, svc):
    q = ask(svc, job_id="J0001")
    assert q.job_ids == ["J0001"]
    same_job = ask(svc, job_id="J0001")
    assert same_job.id == q.id and events_of(workspace, "question.reasked") == []
    joined = ask(svc, "which dataset should P0007 use", job_id="J0002", asked_by="explorer", idem="J2:ask:1")
    assert joined.id == q.id and joined.job_ids == ["J0001", "J0002"] and joined.job_id == "J0001"
    (ev,) = events_of(workspace, "question.reasked")
    assert ev.subject == q.id and ev.data["job_id"] == "J0002" and ev.actor == Actor.agent("explorer")
    # replay of the joining call: no new event, same question
    assert ask(svc, "anything", job_id="J0002", idem="J2:ask:1").id == q.id
    assert len(events_of(workspace, "question.reasked")) == 1
    assert [x.id for x in svc.list(job_id="J0002")] == [q.id]
    assert [x.id for x in svc.open_blocking_for_job("J0002")] == [q.id]
    # cancelling one job leaves a question another job waits for (the job is only released)
    assert svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0001") == []
    assert svc.get(q.id).is_open and svc.list(job_id="J0001") == []
    answered = svc.answer(q.id, "ImageNet", actor=USER)
    assert answered.job_ids == ["J0002"] and answered.job_id == "J0001"
    assert events_of(workspace, "question.answered")[0].data["job_ids"] == ["J0002"]
    # a job-less re-ask never emits question.reasked
    q2 = ask(svc, "Fresh?")
    assert ask(svc, "Fresh?").id == q2.id and len(events_of(workspace, "question.reasked")) == 1


@pytest.mark.parametrize("job_id", ["J0001", None])
def test_idem_of_a_deduped_reask_survives_the_answer(workspace, svc, job_id):
    """Regression: a re-ask that wrote no event lost its idem key; replaying it after the answer
    created a second question."""
    q1 = ask(svc, "Which dataset?", job_id=job_id, idem="k:1")
    q2 = ask(svc, "Which dataset?", job_id=job_id, idem="k:2", asked_by="other")
    assert q2.id == q1.id
    (ev,) = events_of(workspace, "question.reasked")
    assert ev.idem == "k:2" and ev.subject == q1.id
    svc.answer(q1.id, "CIFAR", actor=USER)
    replay = ask(svc, "Which dataset?", job_id=job_id, idem="k:2", asked_by="other")
    assert replay.id == q1.id and replay.status is QuestionStatus.ANSWERED
    assert len(events_of(workspace, "question.created")) == 1
    assert len(events_of(workspace, "question.reasked")) == 1


def test_reask_without_idem_writes_nothing_when_nothing_changes(workspace, svc):
    q = ask(svc, job_id="J0001")
    assert ask(svc, job_id="J0001").id == q.id
    q2 = ask(svc, "Job-less?")
    assert ask(svc, "Job-less?").id == q2.id
    assert events_of(workspace, "question.reasked") == []


def test_empty_ids_are_none(workspace, svc):
    """Regression: ``point_id=""`` never deduped, ``job_id=""`` wrote a useless reasked every time."""
    q1 = ask(svc, point_id="", job_id="", stage=" ")
    assert (q1.point_id, q1.job_id, q1.stage, q1.job_ids) == (None, None, None, [])
    assert ask(svc, point_id="", job_id="").id == q1.id
    assert ask(svc, point_id=None, job_id=" ").id == q1.id
    assert [e.type for e in events_of(workspace, "question.")] == ["question.created"]
    created = events_of(workspace, "question.created")[0]
    assert (
        created.data["point_id"] is None and created.data["job_id"] is None and created.data["stage"] is None
    )
    a = svc.record_assumption("x", "wording", PAPER, point_id="", job_id=" ", recorded_by="w")
    assert a.point_id is None and a.job_id is None
    assert events_of(workspace, "assumption.")[0].data["point_id"] is None


def test_ask_idempotent_replay_returns_first_question(workspace, svc):
    q1 = ask(svc, "Pick a metric?", category="metric", idem="J0001:ask:metric:1")
    svc.answer(q1.id, "accuracy", actor=USER)
    replay = ask(svc, "Pick a metric?", category="metric", idem="J0001:ask:metric:1")
    assert replay.id == q1.id and replay.status is QuestionStatus.ANSWERED
    assert len(events_of(workspace, "question.created")) == 1
    # a fresh key creates a new question
    assert ask(svc, "Pick a metric?", category="metric", idem="J0001:ask:metric:2").id == "Q0002"


def test_ask_idem_key_reused_for_other_event_type_is_an_error(svc):
    svc.record_assumption("t", "wording", PAPER, recorded_by="writer", idem="k1")
    with pytest.raises(ValueError, match="already used"):
        ask(svc, idem="k1")


def test_user_asked_question_uses_user_actor(workspace, svc):
    q = ask(svc, asked_by="user")
    assert q.asked_by == "user"
    assert events_of(workspace, "question.created")[0].actor.kind == "user"
    q2 = ask(svc, "Other?", asked_by="user", actor=WEB)
    assert events_of(workspace, "question.created")[-1].actor == WEB and q2.asked_by == "user"


def test_from_needs_input(workspace, svc):
    ni = NeedsInput(
        question="Which venue tier?", why="It changes the bar.", options=["CCF-A", "CCF-B"], category="venue"
    )
    q = svc.from_needs_input(ni, point_id="P0003", job_id="J0002", asked_by="venue_judge", idem="J2:s1")
    assert (q.text, q.why, q.options, q.category, q.blocking) == (
        "Which venue tier?",
        "It changes the bar.",
        ["CCF-A", "CCF-B"],
        QuestionCategory.VENUE,
        True,
    )
    assert (
        svc.from_needs_input(ni, point_id="P0003", job_id="J0002", asked_by="venue_judge", idem="J2:s1").id
        == q.id
    )
    # NeedsInput defaults to OTHER, which blocks
    other = svc.from_needs_input(NeedsInput(question="Hmm?", why=""), asked_by="x")
    assert other.category is QuestionCategory.OTHER and other.blocking


# --- answer --------------------------------------------------------------------------------------


def test_answer_with_option_index_uses_option_text(workspace, svc):
    q = ask(svc, options=["CIFAR-10", "ImageNet"])
    with frozen_clock(T0 + timedelta(hours=1)):
        a = svc.answer(q.id, "", option_index=1, actor=USER, expected_revision=1)
    assert a.status is QuestionStatus.ANSWERED and a.answer == "ImageNet" and a.option_index == 1
    assert a.answered_by == "user" and a.answered_at == T0 + timedelta(hours=1) and a.revision == 2
    (ev,) = events_of(workspace, "question.answered")
    assert ev.subject == q.id and ev.actor == USER
    assert ev.data["answer"] == "ImageNet" and ev.data["option_index"] == 1
    assert ev.data["point_id"] == "P0007" and ev.data["blocking"] is True


def test_answer_text_with_option_index_is_kept(svc):
    q = ask(svc, options=["A", "B"])
    a = svc.answer(q.id, "B, but only the 10% subset", option_index=1, actor=USER)
    assert a.answer == "B, but only the 10% subset" and a.option_index == 1


def test_answer_matching_option_text_selects_it(svc):
    q = ask(svc, options=["CIFAR-10", "ImageNet"])
    a = svc.answer(q.id, " imagenet ", actor=WEB)
    assert a.option_index == 1 and a.answer == "imagenet"


def test_free_text_answer_without_options(svc):
    q = ask(svc)
    a = svc.answer(q.id, "Use my own data in data/raw", actor=USER)
    assert a.answer == "Use my own data in data/raw" and a.option_index is None


@pytest.mark.parametrize(
    ("options", "answer", "index"),
    [
        (["A", "B"], "", None),  # empty, no option
        (["A", "B"], "   ", None),
        ([], "", None),
        (["A", "B"], "", 2),  # out of range
        (["A", "B"], "", -1),
        (["A", "B"], "x", 5),
        ([], "x", 0),  # no options at all
        (["A", "B"], "", True),  # bool is not an index
        (["A", "B"], "", "1"),
    ],
)
def test_invalid_answers(svc, options, answer, index):
    q = ask(svc, options=options)
    with pytest.raises(InvalidAnswer):
        svc.answer(q.id, answer, option_index=index, actor=USER)  # type: ignore[arg-type]
    assert svc.get(q.id).status is QuestionStatus.OPEN


def test_agents_cannot_answer_blocking_questions(svc):
    q = ask(svc)
    for actor in (AGENT, Actor.system("scheduler")):
        with pytest.raises(AnswerForbidden) as exc:
            svc.answer(q.id, "ImageNet", actor=actor)
        assert isinstance(exc.value, PermissionDenied)
    assert svc.get(q.id).is_open


def test_agents_may_answer_non_blocking_questions(svc):
    q = ask(svc, "Title wording?", category="wording")
    a = svc.answer(q.id, "Keep it", actor=AGENT)
    assert a.answered_by == "explorer"


def test_answer_revision_conflict(svc):
    q = ask(svc)
    with pytest.raises(ConflictError):
        svc.answer(q.id, "x", actor=USER, expected_revision=7)
    svc.answer(q.id, "x", actor=USER, expected_revision=1)


def test_answer_accepts_loose_ids_and_reports_unknown(svc):
    q = ask(svc)
    assert svc.answer("q1", "x", actor=USER).id == q.id
    with pytest.raises(QuestionNotFound) as exc:
        svc.answer("Q0099", "x", actor=USER)
    assert isinstance(exc.value, NotFoundError) and exc.value.code == "question.not_found"
    with pytest.raises(QuestionNotFound):
        svc.get("not-an-id")


def test_reminder_does_not_change_revision(svc):
    q = ask(svc)
    svc.mark_reminded(q.id, T0 + timedelta(days=1))
    assert svc.answer(q.id, "x", actor=USER, expected_revision=1).revision == 2


# --- the question state machine, exhaustively -------------------------------------------------------

OPS = ("answer", "cancel", "remind")


def _do(svc, q, op):
    if op == "answer":
        return svc.answer(q.id, "x", actor=USER)
    if op == "cancel":
        return svc.cancel(q.id, "not needed", USER)
    return svc.mark_reminded(q.id, T0 + timedelta(days=30))


@pytest.mark.parametrize("start", ["open", "answered", "cancelled"])
@pytest.mark.parametrize("op", OPS)
def test_state_machine(svc, start, op):
    q = ask(svc)
    if start == "answered":
        svc.answer(q.id, "first", actor=USER)
    elif start == "cancelled":
        svc.cancel(q.id, "gone", USER)
    before = svc.get(q.id)
    if start != "open":
        with pytest.raises(QuestionNotOpen) as exc:
            _do(svc, q, op)
        assert exc.value.code == "question.not_open" and exc.value.http_status == 409
        assert svc.get(q.id) == before
        return
    after = _do(svc, q, op)
    expected = {
        "answer": QuestionStatus.ANSWERED,
        "cancel": QuestionStatus.CANCELLED,
        "remind": QuestionStatus.OPEN,
    }
    assert after.status is expected[op]
    assert after.revision == (1 if op == "remind" else 2)


# --- cancel --------------------------------------------------------------------------------------


def test_cancel(workspace, svc):
    q = ask(svc, job_id="J0004")
    c = svc.cancel(q.id, "  job cancelled  ", Actor.system("jobs"), expected_revision=1)
    assert c.status is QuestionStatus.CANCELLED and c.cancel_reason == "job cancelled"
    assert c.cancelled_by == "jobs" and c.answer is None
    (ev,) = events_of(workspace, "question.cancelled")
    assert ev.data["point_id"] == "P0007" and ev.data["job_id"] == "J0004" and ev.data["blocking"] is True
    with pytest.raises(ConflictError):
        svc.cancel(ask(svc, "Another?").id, "x", USER, expected_revision=3)


def test_cancel_open_for_job_and_point(svc):
    a = ask(svc, "A?", job_id="J0001", point_id="P0001")
    b = ask(svc, "B?", job_id="J0001", point_id="P0002")
    c = ask(svc, "C?", job_id="J0002", point_id="P0001")
    svc.answer(b.id, "done", actor=USER)
    cancelled = svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0001")
    assert [q.id for q in cancelled] == [a.id]
    assert svc.get(c.id).is_open
    assert [q.id for q in svc.cancel_open("archived", USER, point_id="P0001")] == [c.id]
    with pytest.raises(ValueError):
        svc.cancel_open("x", USER)
    with pytest.raises(ValueError):  # empty ids are no filter
        svc.cancel_open("x", USER, point_id=" ", job_id="")


def test_cancel_open_last_waiting_job_cancels(workspace, svc):
    """Regression: with two waiting jobs the question used to stay open forever."""
    q = ask(svc, "Which metric?", category="metric", job_id="J0001")
    ask(svc, "Which metric?", category="metric", job_id="J0002")
    assert svc.get(q.id).job_ids == ["J0001", "J0002"]
    assert svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0001") == []
    (rel,) = events_of(workspace, "question.released")
    assert rel.subject == q.id and rel.data["job_id"] == "J0001" and rel.data["job_ids"] == ["J0002"]
    assert rel.data["blocking"] is True and rel.data["point_id"] == "P0007"
    still = svc.get(q.id)
    assert still.is_open and still.job_ids == ["J0002"]
    (gone,) = svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0002")
    assert gone.id == q.id and gone.status is QuestionStatus.CANCELLED
    assert events_of(workspace, "question.cancelled")[0].data["job_ids"] == ["J0002"]


def test_cancel_open_keeps_a_question_a_job_less_asker_waits_for(svc):
    """Regression: a job joining a job-less question could cancel it for the original asker."""
    q = ask(svc, "Which metric?", category="metric", asked_by="orchestrator")
    assert q.has_direct_asker and q.job_ids == []
    ask(svc, "Which metric?", category="metric", job_id="J0002")
    assert svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0002") == []
    q = svc.get(q.id)
    assert q.is_open and q.job_ids == [] and q.has_direct_asker
    # the point being archived still cancels it
    assert [x.id for x in svc.cancel_open("archived", USER, point_id="P0007")] == [q.id]


def test_job_less_reask_marks_a_direct_asker(workspace, svc):
    q = ask(svc, "Which metric?", category="metric", job_id="J0001")
    assert not q.has_direct_asker
    joined = ask(svc, "Which metric?", category="metric", asked_by="orchestrator")
    assert joined.id == q.id and joined.has_direct_asker and joined.job_ids == ["J0001"]
    (ev,) = events_of(workspace, "question.reasked")
    assert ev.data["job_id"] is None
    assert svc.cancel_open("job cancelled", Actor.system("jobs"), job_id="J0001") == []
    assert svc.get(q.id).is_open


def test_agent_cannot_cancel_a_blocking_question(workspace, svc):
    """Regression: cancel() was a way around the no-self-answer rule (it clears needs_input too)."""
    q = ask(svc, "Which metric?", category="metric", job_id="J0001", asked_by="explorer")
    with pytest.raises(AnswerForbidden):
        svc.answer(q.id, "accuracy", actor=AGENT)
    with pytest.raises(QuestionCancelForbidden) as exc:
        svc.cancel(q.id, "decided myself", AGENT)
    assert isinstance(exc.value, PermissionDenied) and exc.value.code == "question.cancel_forbidden"
    with pytest.raises(QuestionCancelForbidden):
        svc.cancel_open("decided myself", AGENT, job_id="J0001")
    with pytest.raises(QuestionCancelForbidden):
        svc.cancel_open("decided myself", AGENT, point_id="P0007")
    assert svc.get(q.id).is_open and events_of(workspace, "question.cancelled") == []
    assert events_of(workspace, "question.released") == []
    # users and system components (job cancellation, archiving) still can
    assert svc.cancel(q.id, "job cancelled", Actor.system("jobs")).status is QuestionStatus.CANCELLED
    q2 = ask(svc, "Which dataset?", category="dataset")
    assert svc.cancel(q2.id, "not needed", USER).cancelled_by == "user"


def test_agent_cancel_open_is_all_or_nothing(workspace, svc):
    nb = ask(svc, "Title wording?", category="wording", job_id="J0001")
    b = ask(svc, "Which metric?", category="metric", job_id="J0001")
    with pytest.raises(QuestionCancelForbidden):
        svc.cancel_open("x", AGENT, job_id="J0001")
    assert svc.get(nb.id).is_open and svc.get(b.id).is_open
    assert events_of(workspace, "question.cancelled") == []


def test_agent_may_cancel_a_non_blocking_question(svc):
    q = ask(svc, "Title wording?", category="wording")
    assert svc.cancel(q.id, "not needed", AGENT).cancelled_by == "explorer"


def test_agent_cancel_of_strict_policy_question_is_forbidden(workspace, svc):
    set_policy(workspace, "strict")
    q = ask(svc, "Title wording?", category="wording")
    assert q.blocking
    with pytest.raises(QuestionCancelForbidden):
        svc.cancel(q.id, "x", AGENT)


# --- listing ---------------------------------------------------------------------------------------


def test_list_filters(svc):
    q1 = ask(svc, "One?", point_id="P0001", job_id="J0001")
    q2 = ask(svc, "Two?", point_id="P0002", category="wording")
    q3 = ask(svc, "Three?", point_id="P0001")
    svc.answer(q3.id, "x", actor=USER)
    assert [q.id for q in svc.list()] == [q1.id, q2.id]
    assert [q.id for q in svc.list("answered")] == [q3.id]
    assert [q.id for q in svc.list(None)] == [q1.id, q2.id, q3.id]
    assert [q.id for q in svc.list("all", point_id="P0001")] == [q1.id, q3.id]
    assert [q.id for q in svc.list(job_id="J0001")] == [q1.id]
    assert [q.id for q in svc.list(blocking=False)] == [q2.id]
    assert svc.list(QuestionStatus.CANCELLED) == []
    with pytest.raises(InvalidQuestion):
        svc.list("weird")


def test_open_blocking_for_point_and_job(svc):
    b = ask(svc, "B?", point_id="P0001", job_id="J0001")
    ask(svc, "Wording?", point_id="P0001", category="wording")
    ask(svc, "Other point?", point_id="P0002")
    assert [q.id for q in svc.open_blocking_for_point("P0001")] == [b.id]
    assert [q.id for q in svc.open_blocking_for_job("J0001")] == [b.id]
    svc.answer(b.id, "x", actor=USER)
    assert svc.open_blocking_for_point("P0001") == []


def test_returned_models_are_copies(svc):
    q = ask(svc)
    q.text = "mutated"
    q.options.append("evil")
    assert svc.get(q.id).text != "mutated"
    listed = svc.list()[0]
    listed.status = QuestionStatus.ANSWERED
    assert svc.get(q.id).is_open


def test_summary(svc):
    with frozen_clock(T0):
        ask(svc, "A?")
        ask(svc, "B?", category="ordering", point_id="P0002")
        c = ask(svc, "C?")
        d = ask(svc, "D?")
        svc.answer(c.id, "x", actor=USER)
        svc.cancel(d.id, "x", USER)
        svc.record_assumption("Order by score", "ordering", PAPER, recorded_by="ranker", point_id="P0002")
    s = svc.summary(now=T0 + timedelta(hours=13))
    assert (s.open, s.open_blocking, s.answered, s.cancelled, s.assumptions, s.reminders_due) == (
        2,
        1,
        1,
        1,
        1,
        2,
    )
    s2 = svc.summary("P0002", now=T0)
    assert (s2.open, s2.open_blocking, s2.assumptions, s2.reminders_due) == (1, 0, 1, 0)


# --- reminders -------------------------------------------------------------------------------------


def test_due_reminders_every_12_hours(workspace, svc):
    with frozen_clock(T0):
        q1 = ask(svc, "First?")
    with frozen_clock(T0 + timedelta(hours=2)):
        q2 = ask(svc, "Second?", category="wording")
    assert svc.due_reminders(T0 + timedelta(hours=11, minutes=59)) == []
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=12))] == [q1.id]
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=14))] == [q1.id, q2.id]
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=14), blocking_only=True)] == [q1.id]

    r = svc.mark_reminded(q1.id, T0 + timedelta(hours=12))
    assert r.reminder_count == 1 and r.last_reminded_at == T0 + timedelta(hours=12)
    (ev,) = events_of(workspace, "question.reminded")
    assert ev.data["reminder_count"] == 1 and ev.data["point_id"] == "P0007" and ev.actor.kind == "system"
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=14))] == [q2.id]
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=24))] == [q1.id, q2.id]
    assert [q.id for q in svc.due_reminders(T0 + timedelta(hours=13), interval=timedelta(hours=1))] == [
        q1.id,
        q2.id,
    ]
    with pytest.raises(ValueError):
        svc.due_reminders(T0, interval=timedelta(0))


def test_answered_questions_are_never_due(svc):
    with frozen_clock(T0):
        q = ask(svc)
    svc.answer(q.id, "x", actor=USER)
    assert svc.due_reminders(T0 + timedelta(days=10)) == []


def test_reminders_accept_naive_now_as_utc(svc):
    """Regression: a naive ``now`` raised TypeError (orange_core.clock treats naive as UTC)."""
    with frozen_clock(T0):
        q = ask(svc)
    naive = datetime(2026, 11, 28, 0, 0)  # = T0 + 12 h in UTC
    assert [x.id for x in svc.due_reminders(naive)] == [q.id]
    assert svc.due_reminders(datetime(2026, 11, 27, 23, 59)) == []
    r = svc.mark_reminded(q.id, naive)
    assert r.last_reminded_at == T0 + timedelta(hours=12) and r.reminder_count == 1
    assert svc.mark_reminded(q.id, naive).reminder_count == 1
    assert svc.summary(now=datetime(2026, 11, 28, 12, 0)).reminders_due == 1


def test_mark_reminded_is_idempotent_with_sub_millisecond_now(svc):
    """Regression: the stored time is truncated to milliseconds, so a retry with the same
    microsecond ``now`` wrote a second reminder."""
    with frozen_clock(T0):
        q = ask(svc)
    now = T0 + timedelta(hours=13, microseconds=123456)
    assert svc.mark_reminded(q.id, now).reminder_count == 1
    assert svc.mark_reminded(q.id, now).reminder_count == 1
    assert svc.mark_reminded(q.id, now + timedelta(microseconds=500)).reminder_count == 1  # same ms
    assert svc.mark_reminded(q.id, now + timedelta(milliseconds=1)).reminder_count == 2


def test_mark_reminded_is_idempotent_for_same_time(workspace, svc):
    q = ask(svc)
    svc.mark_reminded(q.id, T0 + timedelta(hours=12))
    again = svc.mark_reminded(q.id, T0 + timedelta(hours=12))
    earlier = svc.mark_reminded(q.id, T0 + timedelta(hours=1))
    assert again.reminder_count == earlier.reminder_count == 1
    assert len(events_of(workspace, "question.reminded")) == 1
    assert svc.mark_reminded(q.id, T0 + timedelta(hours=24)).reminder_count == 2


# --- assumptions -----------------------------------------------------------------------------------


def test_record_assumption(workspace, svc):
    with frozen_clock(T0):
        a = svc.record_assumption(
            "Use lr=3e-4 as in the reference implementation",
            "default_param",
            PAPER,
            point_id="P0007",
            job_id="J0001",
            recorded_by="designer",
        )
    assert isinstance(a, Assumption) and a.id == "A0001" and a.basis == PAPER and a.created_at == T0
    assert (a.point_id, a.job_id, a.recorded_by, a.category) == (
        "P0007",
        "J0001",
        "designer",
        QuestionCategory.DEFAULT_PARAM,
    )
    (ev,) = events_of(workspace, "assumption.")
    assert ev.type == "assumption.recorded" and ev.subject == "A0001" and ev.actor == Actor.agent("designer")
    assert ev.data["basis"] == {"kind": "paper", "ref": "doi:10.1000/xyz", "quote": "we use lr=3e-4"}
    assert ev.data["display_id"] == "A0001" and ev.data["category"] == "default_param"


def test_assumption_ids_are_sequential_and_survive_reopen(workspace, svc):
    ids = [svc.record_assumption(f"a{i}", "wording", PAPER, recorded_by="w").id for i in range(3)]
    assert ids == ["A0001", "A0002", "A0003"]
    reopened = open_workspace(workspace.root, strict_reducers=True)
    try:
        assert (
            QuestionService(reopened).record_assumption("a4", "wording", PAPER, recorded_by="w").id == "A0004"
        )
    finally:
        reopened.close()


def test_record_assumption_accepts_basis_mapping(svc):
    a = svc.record_assumption("x", "ordering", {"kind": "config", "ref": "explore.top_k"}, recorded_by="r")
    assert a.basis == Basis(kind=BasisKind.CONFIG, ref="explore.top_k")


@pytest.mark.parametrize("category", sorted(c.value for c in QuestionCategory))
@pytest.mark.parametrize("policy", ["balanced", "strict"])
@pytest.mark.parametrize("basis", [PAPER, None, {"kind": "paper", "ref": "  "}, {"nope": 1}])
def test_record_assumption_table(workspace, svc, category, policy, basis):
    from orange_core.questions.rules import NON_BLOCKING_CATEGORIES

    set_policy(workspace, policy)
    allowed = policy == "balanced" and category in NON_BLOCKING_CATEGORIES and basis is PAPER
    if allowed:
        assert svc.record_assumption("t", category, basis, recorded_by="r").id == "A0001"
        return
    with pytest.raises(AssumptionNotAllowed) as exc:
        svc.record_assumption("t", category, basis, recorded_by="r")
    err = exc.value
    assert err.code == "question.assumption_not_allowed"
    expected_reason = (
        "strict_policy"
        if policy == "strict"
        else "blocking_category"
        if category not in NON_BLOCKING_CATEGORIES
        else "missing_basis"
    )
    assert err.details["reason"] == expected_reason
    assert err.details["category"] == category and err.details["ask_policy"] == policy
    assert events_of(workspace, "assumption.") == []


def test_explicit_policy_can_tighten_but_never_loosen(workspace, svc):
    with pytest.raises(AssumptionNotAllowed):
        svc.record_assumption("t", "wording", PAPER, recorded_by="r", ask_policy="strict")
    set_policy(workspace, "strict")
    with pytest.raises(AssumptionNotAllowed) as exc:
        svc.record_assumption("t", "wording", PAPER, recorded_by="r", ask_policy="balanced")
    assert exc.value.details["reason"] == "strict_policy"
    set_policy(workspace, "balanced")
    assert svc.record_assumption("t", "wording", PAPER, recorded_by="r", ask_policy=AskPolicy.BALANCED)


def test_prior_answer_basis_must_be_an_answered_question(svc):
    q = ask(svc, "Title style?", category="wording")
    basis = Basis(kind=BasisKind.PRIOR_ANSWER, ref=q.id)
    with pytest.raises(AssumptionNotAllowed) as exc:
        svc.record_assumption("Use sentence case", "wording", basis, recorded_by="writer")
    assert exc.value.details["reason"] == "basis_not_found"
    with pytest.raises(AssumptionNotAllowed):
        svc.record_assumption("x", "wording", Basis(kind="prior_answer", ref="Q0099"), recorded_by="w")
    svc.answer(q.id, "sentence case", actor=USER)
    a = svc.record_assumption(
        "Use sentence case", "wording", Basis(kind="prior_answer", ref="q0001"), recorded_by="w"
    )
    assert a.basis.ref == "Q0001"  # stored canonically
    # the inbox is the only record of the user's answers: other references are refused
    with pytest.raises(AssumptionNotAllowed) as exc:
        svc.record_assumption(
            "x", "wording", Basis(kind="prior_answer", ref="chat:2026-11-20"), recorded_by="w"
        )
    assert exc.value.details["reason"] == "basis_not_found"


@pytest.mark.parametrize("ref", ["Q3", "q3", "3", "Q0003", "Q00003", " q03 "])
def test_prior_answer_short_and_wide_ids_are_checked(svc, ref):
    """Regression: only 4+-digit ids used to be checked; ``Q3`` passed unchecked."""
    for i in range(3):
        ask(svc, f"Style {i}?", category="wording")
    basis = Basis(kind=BasisKind.PRIOR_ANSWER, ref=ref)
    with pytest.raises(AssumptionNotAllowed) as exc:  # Q0003 is still open
        svc.record_assumption("Use sentence case", "wording", basis, recorded_by="writer")
    assert exc.value.details["reason"] == "basis_not_found"
    svc.answer("Q0003", "sentence case", actor=USER)
    a = svc.record_assumption("Use sentence case", "wording", basis, recorded_by="writer")
    assert a.basis.ref == "Q0003"
    assert workspace_events_basis(svc) == ["Q0003"]


@pytest.mark.parametrize("ref", ["Q9", "q9", "9", "P0001", "A0001", "Q", "chat:1"])
def test_prior_answer_unknown_or_foreign_refs_are_refused(svc, ref):
    q = ask(svc, "Style?", category="wording")
    svc.answer(q.id, "sentence case", actor=USER)
    with pytest.raises(AssumptionNotAllowed) as exc:
        svc.record_assumption("x", "wording", Basis(kind="prior_answer", ref=ref), recorded_by="w")
    assert exc.value.details["reason"] == "basis_not_found" and exc.value.details["basis_ref"] == ref.strip()
    assert svc.list_assumptions() == []


def test_prior_answer_must_be_the_users_answer(svc):
    """Plan §5.6: the basis is "your earlier answer" — a non-blocking question an agent answered is not."""
    q = ask(svc, "Style?", category="wording")
    svc.answer(q.id, "sentence case", actor=AGENT)
    with pytest.raises(AssumptionNotAllowed):
        svc.record_assumption("x", "wording", Basis(kind="prior_answer", ref=q.id), recorded_by="w")
    cancelled = ask(svc, "Other style?", category="wording")
    svc.cancel(cancelled.id, "x", USER)
    with pytest.raises(AssumptionNotAllowed):
        svc.record_assumption("x", "wording", Basis(kind="prior_answer", ref=cancelled.id), recorded_by="w")


def workspace_events_basis(svc: QuestionService) -> list[str]:
    return [
        e.data["basis"]["ref"] for e in svc.workspace.events.iter_events() if e.type == "assumption.recorded"
    ]


def test_record_assumption_validation(svc):
    with pytest.raises(InvalidQuestion):
        svc.record_assumption("  ", "wording", PAPER, recorded_by="w")
    with pytest.raises(InvalidQuestion):
        svc.record_assumption("x", "vibes", PAPER, recorded_by="w")
    with pytest.raises(InvalidQuestion):
        svc.record_assumption("x", "wording", PAPER, recorded_by="")


def test_record_assumption_idempotent_even_after_policy_change(workspace, svc):
    a = svc.record_assumption("x", "wording", PAPER, recorded_by="w", idem="J1:assume:1")
    set_policy(workspace, "strict")
    assert svc.record_assumption("x", "wording", PAPER, recorded_by="w", idem="J1:assume:1").id == a.id
    assert len(events_of(workspace, "assumption.")) == 1


def test_get_and_list_assumptions(svc):
    a1 = svc.record_assumption("x", "wording", PAPER, recorded_by="w", point_id="P0001")
    a2 = svc.record_assumption("y", "ordering", PAPER, recorded_by="w", job_id="J0001")
    assert svc.get_assumption("a1") == a1
    assert [a.id for a in svc.list_assumptions()] == [a1.id, a2.id]
    assert [a.id for a in svc.list_assumptions(point_id="P0001")] == [a1.id]
    assert [a.id for a in svc.list_assumptions(job_id="J0001")] == [a2.id]
    with pytest.raises(NotFoundError):
        svc.get_assumption("A0099")
    with pytest.raises(NotFoundError):
        svc.get_assumption("Q0001")


def test_assume_or_ask(workspace, svc):
    kwargs = dict(question="Which learning rate?", why="No default given.", point_id="P0001", by="designer")
    a = svc.assume_or_ask("lr=3e-4", "default_param", PAPER, **kwargs)
    assert isinstance(a, Assumption)
    q = svc.assume_or_ask("lr=3e-4", "default_param", None, **kwargs)  # no basis → ask
    assert isinstance(q, Question) and not q.blocking and q.category is QuestionCategory.DEFAULT_PARAM
    q2 = svc.assume_or_ask("accuracy", "metric", PAPER, **{**kwargs, "question": "Which metric?"})
    assert isinstance(q2, Question) and q2.blocking
    set_policy(workspace, "strict")
    q3 = svc.assume_or_ask("Title", "wording", PAPER, **{**kwargs, "question": "Title?"}, idem="J9:gap:1")
    assert isinstance(q3, Question) and q3.blocking
    assert (
        svc.assume_or_ask("Title", "wording", PAPER, **{**kwargs, "question": "Title?"}, idem="J9:gap:1").id
        == q3.id
    )


def test_assume_or_ask_replay_returns_the_first_outcome(workspace, svc):
    """Regression: a replay re-applied the rule; if the outcome changed it recorded an assumption
    and left the question it had asked open."""
    gate = ask(svc, "Use seed 0 as before?", category="default_param", point_id=None)
    basis = Basis(kind=BasisKind.PRIOR_ANSWER, ref=gate.id)
    kwargs = dict(question="Which seed?", why="w", point_id="P0007", by="designer", idem="J1:gap:seed")
    first = svc.assume_or_ask("seed=0", "default_param", basis, **kwargs)
    assert isinstance(first, Question)
    svc.answer(gate.id, "yes", actor=USER)  # the rule would now allow the assumption
    replay = svc.assume_or_ask("seed=0", "default_param", basis, **kwargs)
    assert isinstance(replay, Question) and replay.id == first.id
    assert svc.list_assumptions() == []


def test_assume_or_ask_replay_after_policy_change_returns_the_assumption(workspace, svc):
    kwargs = dict(question="Which lr?", why="w", point_id="P0007", by="designer", idem="J1:gap:lr")
    first = svc.assume_or_ask("lr=3e-4", "default_param", PAPER, **kwargs)
    assert isinstance(first, Assumption)
    set_policy(workspace, "strict")  # would now ask
    replay = svc.assume_or_ask("lr=3e-4", "default_param", PAPER, **kwargs)
    assert isinstance(replay, Assumption) and replay.id == first.id
    assert svc.list(None) == []


# --- persistence, projection mirror, concurrency ------------------------------------------------------


def test_state_survives_reopen_and_rebuild(workspace, svc):
    with frozen_clock(T0):
        q1 = ask(svc, options=["A", "B"])
        q2 = ask(svc, "Other?", category="wording")
        svc.answer(q1.id, "", option_index=0, actor=USER)
        svc.mark_reminded(q2.id, T0 + timedelta(hours=12))
        svc.record_assumption("x", "wording", PAPER, recorded_by="w")
    snapshot = (svc.list(None), svc.list_assumptions())
    reopened = open_workspace(workspace.root, strict_reducers=True)
    try:
        assert (
            QuestionService(reopened).list(None),
            QuestionService(reopened).list_assumptions(),
        ) == snapshot
        reopened.rebuild_state()
        assert QuestionService(reopened).list(None) == snapshot[0]
    finally:
        reopened.close()


def test_entity_rows_in_state_db(workspace, svc):
    q = ask(svc)
    svc.answer(q.id, "x", actor=USER)
    ask(svc, "Second?")
    svc.record_assumption("x", "wording", PAPER, recorded_by="w")
    rows = workspace.query_entities("question")
    assert [(r["id"], r["status"], r["revision"]) for r in rows] == [
        ("Q0001", "answered", 2),
        ("Q0002", "open", 1),
    ]
    assert rows[0]["data"]["answer"] == "x" and rows[0]["data"]["point_id"] == "P0007"
    assert rows[0]["updated_seq"] is not None
    assert [r["id"] for r in workspace.query_entities("question", "open")] == ["Q0002"]
    (arow,) = workspace.query_entities("assumption")
    assert arow["id"] == "A0001" and arow["data"]["basis"]["kind"] == "paper"


def test_concurrent_asks_get_distinct_ids(workspace, svc):
    results: list[str] = []
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            results.append(svc.ask(f"Question {i}?", "w", category="metric", asked_by="r").id)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
    assert sorted(results) == [f"Q{i:04d}" for i in range(1, 9)]


def test_concurrent_same_question_is_deduped(workspace, svc):
    results: list[str] = []

    def worker() -> None:
        results.append(svc.ask("Same?", "w", category="metric", asked_by="r", point_id="P0001").id)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert set(results) == {"Q0001"}


def test_concurrent_answers_only_one_wins(svc):
    q = ask(svc)
    outcomes: list[str] = []

    def worker(i: int) -> None:
        try:
            svc.answer(q.id, f"answer {i}", actor=USER, expected_revision=1)
            outcomes.append("ok")
        except (ConflictError, QuestionNotOpen):
            outcomes.append("conflict")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert outcomes.count("ok") == 1 and outcomes.count("conflict") == 4


def test_two_workspace_objects_see_each_others_questions(workspace, svc):
    other = open_workspace(workspace.root, strict_reducers=True)
    try:
        q = ask(svc)
        other_svc = QuestionService(other)
        # a write transaction catches up with the log, so dedupe works across processes/objects
        assert ask(other_svc).id == q.id
        other_svc.answer(q.id, "x", actor=USER)
        workspace.refresh()
        assert svc.get(q.id).status is QuestionStatus.ANSWERED
    finally:
        other.close()


@pytest.mark.parametrize("reader", ["list", "list_assumptions", "due_reminders", "summary", "get"])
def test_reads_while_another_thread_commits(workspace, svc, reader):
    """Regression: reads iterated the live projection dicts and failed with "dictionary changed size
    during iteration" (or could see a half-applied answer) while another thread committed."""
    first = ask(svc, "Seed question?", category="wording")
    later = T0 + timedelta(days=30)
    reads = {
        "list": lambda: svc.list(None),
        "list_assumptions": lambda: svc.list_assumptions(),
        "due_reminders": lambda: svc.due_reminders(later),
        "summary": lambda: svc.summary(now=later),
        "get": lambda: svc.get(first.id),
    }
    errors: list[BaseException] = []
    torn: list[Question] = []
    stop = threading.Event()

    def read_loop() -> None:
        while not stop.is_set():
            try:
                result = reads[reader]()
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)
                return
            for q in result if isinstance(result, list) else [result]:
                if (
                    isinstance(q, Question)
                    and q.status is QuestionStatus.ANSWERED
                    and (q.answer is None or q.revision != 2 or q.answered_at is None)
                ):
                    torn.append(q)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    th = threading.Thread(target=read_loop)
    th.start()
    try:
        for i in range(40):
            q = svc.ask(f"Question {i}?", "w", category="wording", asked_by="v")
            svc.record_assumption(f"a{i}", "wording", PAPER, recorded_by="w")
            svc.answer(q.id, "x", actor=USER)
        svc.answer(first.id, "y", actor=USER)
    finally:
        stop.set()
        th.join()
        sys.setswitchinterval(old_interval)
    assert not errors, errors[:1]
    assert not torn, torn[:1]


def test_read_only_slice_missing_raises_clear_error(workspace):
    svc = QuestionService(workspace)
    workspace.state._states.pop("questions")  # simulate a projection built without the slice
    with pytest.raises(RuntimeError, match="questions"):
        svc.list()


# --- durable-job flow (InMemoryJobContext) -------------------------------------------------------------


async def test_job_asks_in_a_step_and_waits_for_the_answer(workspace, svc):
    ctx = InMemoryJobContext(job_id="J0001", workspace_id=workspace.id)

    async def pipeline() -> str:
        dumped = await ctx.step(
            "ask:dataset",
            lambda: svc.ask(
                "Which dataset?",
                "It changes the test.",
                options=["A", "B"],
                category="dataset",
                point_id="P0001",
                job_id=ctx.job_id,
                asked_by="verifier",
                idem=f"{ctx.job_id}:ask:dataset:1",
            ).model_dump(mode="json"),
        )
        q = Question.model_validate(dumped)
        assert q.blocking
        answer = await ctx.wait_for_answer(q.id, timeout_s=5)
        assert answer is not None
        return answer.answer

    task = asyncio.create_task(pipeline())
    for _ in range(100):
        await asyncio.sleep(0)
        if svc.list():
            break
    (q,) = svc.open_blocking_for_job("J0001")
    answered = svc.answer(q.id, "", option_index=1, actor=WEB)
    job_answer = answered.to_job_answer()
    assert job_answer is not None
    ctx.provide_answer(job_answer)
    assert await task == "B"
    # replaying the step (recovery) does not create a second question
    replay = svc.ask(
        "Which dataset?", "x", category="dataset", asked_by="verifier", idem="J0001:ask:dataset:1"
    )
    assert replay.id == q.id and replay.status is QuestionStatus.ANSWERED
