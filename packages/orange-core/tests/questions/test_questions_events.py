"""The ``questions`` projection slice: reducers on raw events (tolerance, forward compatibility)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from orange_core.events import Actor, Event, StateContainer, registered_slices
from orange_core.events.registry_modules import SLICE_MODULES
from orange_core.questions import events as qevents
from orange_core.questions.model import AskPolicy, QuestionCategory, QuestionStatus

T0 = datetime(2026, 11, 27, 12, tzinfo=UTC)


class Feeder:
    def __init__(self) -> None:
        specs = registered_slices()
        self.state = StateContainer(slices={"questions": specs["questions"]}, strict=True)
        self.seq = 0

    def __call__(self, type_: str, subject: str | None, data: dict, *, minutes: int = 0, actor=None) -> None:
        self.seq += 1
        self.state.apply(
            Event(
                seq=self.seq,
                id=f"evt_{self.seq}",
                ts=T0 + timedelta(minutes=minutes),
                type=type_,
                actor=actor or Actor.agent("explorer"),
                subject=subject,
                data=data,
            )
        )

    @property
    def qs(self) -> qevents.QuestionsState:
        return self.state.questions


def created(qid: str = "Q0001", **data) -> dict:
    base = {"display_id": qid, "text": "Which?", "why": "w", "options": ["A", "B"], "category": "metric",
            "blocking": True, "point_id": "P0001", "job_id": None, "stage": None, "asked_by": "explorer",
            "ask_policy": "balanced"}  # fmt: skip
    base.update(data)
    return base


def test_slice_is_registered_and_listed_in_slice_modules():
    assert "questions" in registered_slices()
    assert "orange_core.questions.events" in SLICE_MODULES
    spec = registered_slices()["questions"]
    assert set(spec.reducers) == set(qevents.EVENT_TYPES)


def test_full_lifecycle():
    f = Feeder()
    f("question.created", "Q0001", created())
    q = f.qs.questions["Q0001"]
    assert q.status is QuestionStatus.OPEN and q.revision == 1 and q.created_at == T0
    f(
        "question.reminded",
        "Q0001",
        {"reminded_at": "2026-11-28T00:00:00.000Z", "reminder_count": 1},
        minutes=5,
    )
    q = f.qs.questions["Q0001"]
    assert (
        q.reminder_count == 1 and q.last_reminded_at == datetime(2026, 11, 28, tzinfo=UTC) and q.revision == 1
    )
    f("question.answered", "Q0001", {"answer": "B", "option_index": 1, "answered_by": "user"}, minutes=10)
    q = f.qs.questions["Q0001"]
    assert (q.status, q.answer, q.option_index, q.answered_by, q.revision) == (
        QuestionStatus.ANSWERED, "B", 1, "user", 2,
    )  # fmt: skip
    assert q.answered_at == T0 + timedelta(minutes=10)
    assert f.qs.updated_seq["Q0001"] == 3


def test_events_for_unknown_or_closed_questions_are_ignored():
    f = Feeder()
    f("question.answered", "Q0042", {"answer": "x"})
    f("question.cancelled", "Q0042", {})
    f("question.reminded", "Q0042", {})
    f("question.answered", None, {"answer": "x"})
    assert f.qs.questions == {}
    f("question.created", "Q0001", created())
    f("question.cancelled", "Q0001", {"reason": "gone", "cancelled_by": "jobs"})
    f("question.answered", "Q0001", {"answer": "late"})
    f("question.reminded", "Q0001", {})
    q = f.qs.questions["Q0001"]
    assert q.status is QuestionStatus.CANCELLED and q.answer is None and q.reminder_count == 0
    assert q.cancel_reason == "gone" and q.cancelled_by == "jobs" and q.revision == 2


def test_reasked_reducer():
    f = Feeder()

    def q():
        return f.qs.questions["Q0001"]

    f("question.reasked", "Q0001", {"job_id": "J0002"})  # unknown question: ignored
    f("question.created", "Q0001", created(job_id="J0001"))
    assert q().job_ids == ["J0001"] and q().has_direct_asker is False
    f("question.reasked", "Q0001", {"job_id": "J0002"})
    f("question.reasked", "Q0001", {"job_id": "J0002"})  # already joined
    assert q().job_ids == ["J0001", "J0002"] and f.qs.updated_seq["Q0001"] == 3
    f("question.reasked", "Q0001", {"job_id": None})  # a job-less asker now waits too
    assert q().job_ids == ["J0001", "J0002"] and q().has_direct_asker is True and q().revision == 1
    assert f.qs.updated_seq["Q0001"] == 5
    f("question.reasked", "Q0001", {"job_id": ""})  # idem-only re-ask: no change
    assert f.qs.updated_seq["Q0001"] == 5
    f("question.answered", "Q0001", {"answer": "x"})
    f("question.reasked", "Q0001", {"job_id": "J0003"})  # closed: ignored
    assert q().job_ids == ["J0001", "J0002"]
    f("question.created", "Q0002", created("Q0002", job_id=None))
    assert f.qs.questions["Q0002"].job_ids == [] and f.qs.questions["Q0002"].has_direct_asker is True


def test_released_reducer():
    f = Feeder()

    def q():
        return f.qs.questions["Q0001"]

    f("question.released", "Q0001", {"job_id": "J0001"})  # unknown question: ignored
    f("question.created", "Q0001", created(job_id="J0001"))
    f("question.reasked", "Q0001", {"job_id": "J0002"})
    f("question.released", "Q0001", {"job_id": "J0009"})  # not waiting: ignored
    f("question.released", "Q0001", {})  # malformed: ignored
    assert q().job_ids == ["J0001", "J0002"] and f.qs.updated_seq["Q0001"] == 3
    f("question.released", "Q0001", {"job_id": "J0001"})
    assert q().job_ids == ["J0002"] and q().job_id == "J0001"  # job_id keeps the first asker
    assert q().status is QuestionStatus.OPEN and q().revision == 1 and f.qs.updated_seq["Q0001"] == 6
    f("question.cancelled", "Q0001", {})
    f("question.released", "Q0001", {"job_id": "J0002"})  # closed: ignored
    assert q().job_ids == ["J0002"]


def test_reducers_replace_instead_of_mutating_published_questions():
    """A reader holding a question (no lock) never sees a half-applied event."""
    f = Feeder()
    f("question.created", "Q0001", created(job_id="J0001"))
    before = f.qs.questions["Q0001"]
    f("question.reasked", "Q0001", {"job_id": "J0002"})
    f("question.reminded", "Q0001", {"reminded_at": "2026-11-28T00:00:00.000Z"})
    f("question.released", "Q0001", {"job_id": "J0001"})
    f("question.answered", "Q0001", {"answer": "B", "option_index": 1, "answered_by": "user"})
    assert before.status is QuestionStatus.OPEN and before.answer is None and before.revision == 1
    assert before.job_ids == ["J0001"] and before.reminder_count == 0
    after = f.qs.questions["Q0001"]
    assert after is not before and after.answer == "B" and after.job_ids == ["J0002"]
    f("question.created", "Q0002", created("Q0002"))
    second = f.qs.questions["Q0002"]
    f("question.cancelled", "Q0002", {"reason": "x"})
    assert second.status is QuestionStatus.OPEN and f.qs.questions["Q0002"].cancel_reason == "x"


def test_open_questions_iterates_a_snapshot():
    f = Feeder()
    f("question.created", "Q0001", created())
    it = f.qs.open_questions()
    first = next(it)
    f("question.created", "Q0002", created("Q0002"))  # the dict grows while the generator is live
    assert first.id == "Q0001" and list(it) == []


def test_duplicate_created_keeps_the_first():
    f = Feeder()
    f("question.created", "Q0001", created(text="first"))
    f("question.created", "Q0001", created(text="second"))
    assert f.qs.questions["Q0001"].text == "first"


def test_forward_compatible_values():
    f = Feeder()
    f("question.created", None, created("Q0002", category="from_the_future", ask_policy="paranoid",
                                        options="not a list", extra_field=1))  # fmt: skip
    q = f.qs.questions["Q0002"]  # subject falls back to data.display_id
    assert q.category is QuestionCategory.OTHER and q.ask_policy is AskPolicy.BALANCED and q.options == []
    f("question.answered", "Q0002", {"answer": "x", "option_index": 9})
    q = f.qs.questions["Q0002"]
    assert q.answer == "x" and q.option_index is None  # out-of-range index dropped
    f("question.created", "Q0003", created("Q0003"))
    f("question.reminded", "Q0003", {"reminded_at": "garbage"}, minutes=7)
    assert f.qs.questions["Q0003"].last_reminded_at == T0 + timedelta(minutes=7)  # falls back to event.ts


def test_missing_fields_get_defaults():
    f = Feeder()
    f("question.created", "Q0001", {"display_id": "Q0001"}, actor=Actor.agent("scanner"))
    q = f.qs.questions["Q0001"]
    assert (
        q.text == ""
        and q.blocking is True
        and q.asked_by == "scanner"
        and q.category is QuestionCategory.OTHER
    )
    f("question.answered", "Q0001", {"option_index": True}, actor=Actor.user("web"))
    q = f.qs.questions["Q0001"]
    assert q.status is QuestionStatus.ANSWERED and q.answered_by == "web" and q.option_index is None


def test_assumption_reducer():
    f = Feeder()
    data = {"display_id": "A0007", "text": "t", "category": "wording", "basis": {"kind": "paper", "ref": "doi:x"},
            "point_id": "P0001", "job_id": None, "recorded_by": "writer"}  # fmt: skip
    f("assumption.recorded", "A0007", data)
    a = f.qs.assumptions["A0007"]
    assert a.basis.ref == "doi:x" and a.created_at == T0 and f.qs.max_assumption_number == 7
    f("assumption.recorded", "A0007", {**data, "text": "again"})
    assert f.qs.assumptions["A0007"].text == "t"
    f("assumption.recorded", "A0008", {**data, "basis": {"kind": "rumour", "ref": ""}})
    assert "A0008" not in f.qs.assumptions  # invalid basis: skipped, never crashes
    f("assumption.recorded", "A0002", {**data, "display_id": "A0002"})
    assert f.qs.max_assumption_number == 7


def test_find_open_duplicate():
    f = Feeder()
    f("question.created", "Q0001", created(text="Which metric?"))
    f("question.created", "Q0002", created("Q0002", text="Which metric?", point_id="P0002"))
    assert f.qs.find_open_duplicate("which METRIC", "P0001").id == "Q0001"
    assert f.qs.find_open_duplicate("which metric", "P0002").id == "Q0002"
    assert f.qs.find_open_duplicate("which metric", None) is None
    f("question.answered", "Q0001", {"answer": "x"})
    assert f.qs.find_open_duplicate("which metric", "P0001") is None


def test_entity_rows():
    f = Feeder()
    f("question.created", "Q0001", created())
    f(
        "assumption.recorded",
        "A0001",
        {"text": "t", "category": "wording", "basis": {"kind": "config", "ref": "k"}},
    )
    rows = {(r.kind, r.id): r for r in registered_slices()["questions"].entity_rows(f.qs)}
    q = rows[("question", "Q0001")]
    assert q.status == "open" and q.revision == 1 and q.updated_seq == 1
    assert q.data["point_id"] == "P0001" and q.data["blocking"] is True and "id" not in q.data
    a = rows[("assumption", "A0001")]
    assert a.status == "recorded" and a.data["basis"] == {"kind": "config", "ref": "k", "quote": None}


@pytest.mark.parametrize("event_type", qevents.EVENT_TYPES)
def test_event_type_names_follow_the_convention(event_type):
    from orange_core.events import EVENT_TYPE_RE

    assert EVENT_TYPE_RE.match(event_type)
