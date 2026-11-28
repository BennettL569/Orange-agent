"""JobService (job.* slice) and DirectionService (direction.* slice + direction/ files)."""

from __future__ import annotations

import pytest
from orange_core.errors import ConflictError
from orange_core.events import Actor
from orange_core.explore.direction import (
    DirectionService,
    NoScan,
    UnknownSubdirection,
    parse_scope_answer,
    sha256_text,
)
from orange_core.explore.jobs import (
    InvalidJobTransition,
    JobNotFound,
    JobService,
    ReportNotFound,
    allowed_transition,
)
from orange_core.jobs import Control, JobState
from orange_core.workspace import Workspace, open_workspace

# --------------------------------------------------------------------------------------------
# jobs
# --------------------------------------------------------------------------------------------


def test_job_lifecycle_and_projection(workspace: Workspace) -> None:
    jobs = JobService(workspace)
    job = jobs.create("explore", {"hours": 2}, actor=Actor.user("web"), idem="create-1")
    assert job.id == "J0001" and job.state is JobState.PENDING and job.params == {"hours": 2}
    assert jobs.create("explore", {}, actor=Actor.user(), idem="create-1").id == "J0001"  # idempotent
    jobs.attach_workflow(job.id, "wf-123")
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    jobs.progress(job.id, {"round": 1, "phase": "exploring", "rounds_completed": 0}, idem="p1")
    jobs.progress(job.id, {"round": 1, "phase": "exploring", "rounds_completed": 0}, idem="p1")
    view = jobs.get(job.id)
    assert view.workflow_id == "wf-123" and view.progress["phase"] == "exploring"
    assert [j.id for j in jobs.running()] == ["J0001"]
    api = view.api_dict()
    assert api["has_report"] is False and api["progress"]["round"] == 1 and api["state"] == "running"
    assert sum(1 for e in workspace.events.iter_events() if e.type == "job.progress") == 1

    with pytest.raises(InvalidJobTransition):
        jobs.set_state(job.id, JobState.PENDING, actor=Actor.system("x"))
    jobs.set_state(job.id, JobState.COMPLETED, reason="max_rounds", actor=Actor.system("x"))
    with pytest.raises(InvalidJobTransition):
        jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())
    with pytest.raises(ReportNotFound):
        jobs.report_markdown(job.id)
    with pytest.raises(JobNotFound):
        jobs.get("J0042")

    # the projection is rebuilt identically from the log
    rebuilt = open_workspace(workspace.root, register=False)
    try:
        again = JobService(rebuilt).get(job.id)
        assert again.model_dump() == jobs.get(job.id).model_dump()
        rows = rebuilt.query_entities("job")
        assert rows and rows[0]["status"] == "completed"
    finally:
        rebuilt.close()


def test_job_control_requests(workspace: Workspace) -> None:
    jobs = JobService(workspace)
    job = jobs.create("verify", {}, actor=Actor.user())
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    assert jobs.control_of(job.id) is Control.RUN
    with pytest.raises(InvalidJobTransition):
        jobs.request_control(job.id, Control.RUN, actor=Actor.user())  # not paused
    jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())
    jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())  # no-op
    assert jobs.control_of(job.id) is Control.PAUSE
    jobs.set_state(job.id, JobState.PAUSED, reason="user", actor=Actor.system("x"))
    resumed = jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    assert resumed.resumes == 1 and resumed.control is Control.RUN
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    assert jobs.control_of(job.id) is Control.CANCEL

    pending = jobs.create("scan", {}, actor=Actor.user())
    cancelled = jobs.request_control(pending.id, Control.CANCEL, actor=Actor.user())
    assert cancelled.state is JobState.CANCELLED  # nothing runs a pending job: cancelled at once


def test_pending_control_request_survives_the_job_becoming_running(workspace: Workspace) -> None:
    """Regression: ``job.state_changed`` to running reset ``control`` to run, silently dropping a pause
    or cancel requested while the job was pending or waiting for an answer."""
    jobs = JobService(workspace)
    job = jobs.create("explore", {}, actor=Actor.user())
    jobs.request_control(job.id, Control.PAUSE, actor=Actor.user())
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    assert jobs.control_of(job.id) is Control.PAUSE
    jobs.set_state(job.id, JobState.WAITING_INPUT, actor=Actor.system("x"))
    jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    assert jobs.control_of(job.id) is Control.CANCEL


def test_allowed_transitions() -> None:
    assert allowed_transition("paused", "running")
    assert allowed_transition("running", "running")
    assert not allowed_transition("completed", "running")
    assert not allowed_transition("pending", "paused")


# --------------------------------------------------------------------------------------------
# direction
# --------------------------------------------------------------------------------------------


def test_set_text_revision_conflict_and_hand_edit(workspace: Workspace) -> None:
    d = DirectionService(workspace)
    assert d.get().revision == 0 and d.get().text == ""
    view = d.set_text("Neural operators\n\nfor fatigue  ", expected_revision=0, actor=Actor.user())
    assert view.revision == 1 and view.text == "Neural operators\n\nfor fatigue\n"
    assert workspace.paths.direction_md.read_text(encoding="utf-8") == view.text
    assert view.text_sha256 == sha256_text(view.text)
    with pytest.raises(ConflictError) as err:
        d.set_text("other", expected_revision=0, actor=Actor.user())
    assert err.value.code == "conflict"
    # a hand edit counts as a change: a client holding revision 1 is refused
    workspace.paths.direction_md.write_text("hand edited\n", encoding="utf-8")
    assert d.get().revision == 2 and d.get().text == "hand edited\n"
    with pytest.raises(ConflictError):
        d.set_text("stale", expected_revision=1, actor=Actor.user())
    # the hand edit is recorded first, so the revision ends above the one clients saw
    assert d.set_text("fresh", expected_revision=2, actor=Actor.user()).revision == 3
    sets = [e for e in workspace.events.iter_events() if e.type == "direction.set"]
    assert [e.data.get("source") for e in sets] == [None, "hand_edit", None]
    assert sets[1].data["text_sha256"] == sha256_text("hand edited\n")


def test_two_clients_after_hand_edit_second_put_conflicts(workspace: Workspace) -> None:
    """Regression: after a hand edit both clients saw revision 2; A's PUT kept the revision at 2, so
    B's stale PUT with 2 silently overwrote A's text instead of getting 409."""
    d = DirectionService(workspace)
    d.set_text("Original direction", expected_revision=0, actor=Actor.user())
    d.path.write_text("Hand edited in an editor\n", encoding="utf-8")
    seen_by_a = d.get().revision
    seen_by_b = d.get().revision
    assert seen_by_a == seen_by_b == 2
    after_a = d.set_text("Text from client A", expected_revision=seen_by_a, actor=Actor.user())
    assert after_a.revision > seen_by_a
    with pytest.raises(ConflictError):
        d.set_text("Text from client B", expected_revision=seen_by_b, actor=Actor.user())
    assert d.read_text() == "Text from client A\n"


def test_direction_change_marks_points_stale(workspace: Workspace) -> None:
    from orange_core.points import PointService

    d = DirectionService(workspace)
    d.set_text("first", expected_revision=0, actor=Actor.user())
    point = PointService(workspace).add_user_point("an idea")
    d.set_text("second", expected_revision=1, actor=Actor.user())
    flags = PointService(workspace).get(point.id).flags
    assert flags.stale and "direction_changed" in flags.stale_reasons


def _checklist(present: set[str]) -> list[dict[str, object]]:
    items = ("domain", "problem", "method", "data", "metric", "compute")
    return [
        {"item": i, "present": i in present, "value": i if i in present else None, "suggestions": ["a", "b"]}
        for i in items
    ]


def test_record_analysis_detailed_asks_blocking_questions(workspace: Workspace) -> None:
    d = DirectionService(workspace)
    view = d.set_text("a detailed direction", expected_revision=0, actor=Actor.user())
    res = d.record_analysis(
        _checklist({"domain", "problem", "method", "data"}),
        text_sha256=view.text_sha256 or "",
        summary="s",
        job_id=None,
        locale="en",
        idem="an-1",
    )
    assert res["kind"] == "detailed" and res["missing"] == ["metric", "compute"]
    again = d.record_analysis(
        _checklist(set()), text_sha256="x", summary=None, job_id=None, locale="en", idem="an-1"
    )
    assert again == res  # idempotent per key
    from orange_core.questions import QuestionService

    qs = QuestionService(workspace)
    metric = qs.get(res["questions"]["metric"])
    assert metric.category.value == "metric" and metric.blocking and metric.options == ["a", "b"]
    view = d.get()
    assert view.analyzed and view.kind == "detailed" and view.missing == ["metric", "compute"]
    assert view.api_dict()["kind"] == "detailed"

    qs.answer(metric.id, "exact match", actor=Actor.user())
    assert d.sync_clarifications(locale="en", idem_prefix="sync") == ["metric"]
    assert d.sync_clarifications(locale="en", idem_prefix="sync") == []
    entry = next(c for c in d.get().checklist if c.item == "metric")
    assert entry.present and entry.source == "answer" and entry.value == "exact match"
    text = d.clarifications_path.read_text(encoding="utf-8")
    assert "# Clarifications" in text and "exact match" in text


def test_reask_question_replaces_a_cancelled_question(workspace: Workspace) -> None:
    from orange_core.questions import QuestionService, QuestionStatus

    d = DirectionService(workspace)
    view = d.set_text("medical imaging", expected_revision=0, actor=Actor.user())
    res = d.record_analysis(
        _checklist({"domain", "problem", "method", "data"}),
        text_sha256=view.text_sha256 or "",
        summary=None,
        job_id="J0001",
        locale="en",
        idem="an",
    )
    qs = QuestionService(workspace)
    old = res["questions"]["metric"]
    # still open / answered: kept as it is
    assert d.reask_question("metric", job_id="J0002", locale="en", idem="r0") == old
    qs.cancel_open("job cancelled", Actor.system("t"), job_id="J0001")
    assert qs.get(old).status is QuestionStatus.CANCELLED
    new = d.reask_question("metric", job_id="J0002", locale="en", idem="r1")
    assert new and new != old
    assert d.reask_question("metric", job_id="J0002", locale="en", idem="r1") == new  # idempotent
    q = qs.get(new)
    assert (
        q.is_open and q.job_ids == ["J0002"] and q.text == qs.get(old).text and q.stage == qs.get(old).stage
    )
    assert d.get().clarification_questions["metric"] == new
    assert d.get().revision == view.revision  # an agent action, not a user edit
    # the projection rebuilt from the log agrees
    rebuilt = open_workspace(workspace.root, register=False)
    try:
        assert DirectionService(rebuilt).get().clarification_questions["metric"] == new
    finally:
        rebuilt.close()


def test_record_analysis_coarse_asks_nothing(workspace: Workspace) -> None:
    d = DirectionService(workspace)
    view = d.set_text("medical imaging", expected_revision=0, actor=Actor.user())
    res = d.record_analysis(
        _checklist({"domain"}),
        text_sha256=view.text_sha256 or "",
        summary=None,
        job_id=None,
        locale="en",
        idem="a",
    )
    assert res["kind"] == "coarse" and res["questions"] == {}
    assert d.get().api_dict()["kind"] == "rough"  # the web's name for coarse


def test_scan_selection_answers_scope_question(workspace: Workspace) -> None:
    from orange_core.questions import QuestionService

    d = DirectionService(workspace)
    view = d.set_text("medical imaging", expected_revision=0, actor=Actor.user())
    with pytest.raises(NoScan):
        d.select_subdirections(["x"], expected_revision=1, actor=Actor.user())
    subs = [
        {
            "title": "Fatigue & fracture surrogates",
            "summary": "s1",
            "heat": "high",
            "key_works": ["doi:10.1/x"],
        },
        {"title": "Sparse sensing", "summary": "s2", "heat": "low", "key_works": []},
        {"title": "超声图像分割", "summary": "s3", "heat": "medium", "key_works": []},
    ]
    rec = d.record_scan(
        subs,
        text_sha256=view.text_sha256 or "",
        job_id="J0001",
        queries=["medical imaging"],
        works=[{"key": "doi:10.1/x", "title": "X", "year": 2025, "cited_by": 3}],
        dropped_keys=[],
        overview="Overview.",
        locale="en",
        idem="scan-1",
    )
    ids = [s["id"] for s in rec["subdirections"]]
    assert ids == ["sd1-fatigue-fracture", "sd2-sparse-sensing", "sd3"]
    q = QuestionService(workspace).get(rec["question_id"])
    # options never carry numbering prefixes (contract d): clients number them
    assert q.category.value == "scope" and q.options == [
        "Fatigue & fracture surrogates",
        "Sparse sensing",
        "超声图像分割",
    ]
    scan_md = d.scan_path.read_text(encoding="utf-8")
    assert "`doi:10.1/x` X" in scan_md and "Sparse sensing" in scan_md

    view = d.get()
    assert view.scanned and view.revision == 1 and view.last_scan_job_id == "J0001"
    with pytest.raises(UnknownSubdirection):
        d.select_subdirections(["nope"], expected_revision=1, actor=Actor.user())
    chosen = d.select_subdirections([ids[2], ids[0]], expected_revision=1, actor=Actor.user("web"))
    assert chosen.revision == 2 and chosen.selected == [ids[0], ids[2]]
    answered = QuestionService(workspace).get(rec["question_id"])
    assert answered.status.value == "answered" and answered.answer == "3, 1"
    # the waiting pipeline applies the answer: the user's selection is kept, no second revision
    assert d.apply_scope_answer("3, 1", None, question_id=q.id, idem="apply") == [ids[2], ids[0]]
    assert d.get().revision == 2
    api = d.get().api_dict()
    assert [s["selected"] for s in api["subdirections"]] == [True, False, True]
    assert api["subdirections"][0]["compute"] is None and api["subdirections"][0]["heat"] == "high"


@pytest.mark.parametrize(
    ("answer", "option", "expected"),
    [
        ("1,3", None, ["a", "c"]),
        ("2 — but only the cheap part", None, ["b"]),
        ("1. Alpha", 0, ["a"]),
        ("1、3", None, ["a", "c"]),
        ("c and a", None, ["a", "c"]),
        ("focus on whatever", None, []),
        ("", 1, ["b"]),
        ("9", None, []),
    ],
)
def test_parse_scope_answer(answer: str, option: int | None, expected: list[str]) -> None:
    assert parse_scope_answer(answer, option, ["a", "b", "c"]) == expected


@pytest.mark.parametrize(
    ("answer", "option", "expected"),
    [
        # the option text itself (what clients send for a picked option), with or without the index
        ("3D shape priors", None, ["b"]),
        ("3D shape priors", 1, ["b"]),
        ("3d shape priors.", None, ["b"]),
        # "option — note" with the option index: the title wins over its leading number
        ("3D shape priors — only the cheap part", 1, ["b"]),
        # numbers still name options by their 1-based position
        ("3", None, ["c"]),
        ("1, 3", None, ["a", "c"]),
        ("Mesh refinement", None, ["c"]),
        ("something else", None, []),
    ],
)
def test_parse_scope_answer_understands_titles(answer: str, option: int | None, expected: list[str]) -> None:
    titles = ["Topology optimisation", "3D shape priors", "Mesh refinement"]
    assert parse_scope_answer(answer, option, ["a", "b", "c"], titles=titles) == expected
