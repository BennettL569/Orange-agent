"""Did a run start before or after a lock? The limits, and what the log says whatever the clocks say."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from orange_core.experiments.model import TimeKind, check_start

from .lab import HOUR, IMPORT, LOCK, PRE, START, SWAP, Lab, metric

SECOND, MINUTE = timedelta(seconds=1), timedelta(minutes=1)
F1 = [metric("f1")]


def _order(lab: Lab, rid: str, version: int = 1) -> tuple[str, str]:
    check = lab.plans.check(lab.points.get(lab.pid), [])
    assert check is not None
    return check.order(check.runs[rid], lab.plans.version(lab.pid, version))


def _text(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S")


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (LOCK, ("after", "")),
        (LOCK - SECOND, ("unknown", "close")),
        (LOCK - 10 * MINUTE, ("unknown", "close")),
        (LOCK - 10 * MINUTE - SECOND, ("before", "started_before")),
        ("2027-01-01T01:12:00+08:00", ("after", "")),
        ("2027-01-01T01:11:59+08:00", ("unknown", "close")),
        (_text(LOCK + 14 * HOUR), ("after", "")),
        (_text(LOCK + 14 * HOUR - SECOND), ("unknown", "no_zone")),
        (_text(LOCK - 12 * HOUR), ("unknown", "no_zone")),
        (_text(LOCK - 12 * HOUR - SECOND), ("before", "started_before")),
        ("2026-12-31", ("unknown", "date_only")),
        ("2026-12-30", ("before", "started_before")),
        ("2027-01-01", ("unknown", "date_only")),
        ("2027-01-02", ("after", "")),
        ("2026-12-31T17Z", ("unknown", "date_only")),
        (None, ("unknown", "no_start")),
        ("some day", ("unknown", "no_start")),
        (12345.6, ("unknown", "start_impossible")),
        (0, ("unknown", "start_impossible")),
    ],
)
def test_limits(lab: Lab, start: datetime | str | float | None, expected: tuple[str, str]) -> None:
    lab.lock()
    assert _order(lab, lab.run("method", 1, {"acc": 0.9}, start=start)) == expected


@pytest.mark.parametrize(
    ("start", "end", "kind", "expected"),
    [
        (10 * MINUTE, None, "zoned", "zoned"),
        (10 * MINUTE + SECOND, None, "zoned", "impossible"),
        (-HOUR, 10 * MINUTE + SECOND, "zoned", "impossible"),
        (14 * HOUR + 10 * MINUTE, None, "no_zone", "no_zone"),
        (14 * HOUR + 10 * MINUTE + SECOND, None, "no_zone", "impossible"),
        (HOUR, 14 * HOUR + 11 * MINUTE, "no_zone", "impossible"),
        (14 * HOUR, None, "date_only", "date_only"),
        (15 * HOUR, None, "date_only", "impossible"),
        (None, None, "zoned", None),
    ],
)
def test_a_start_or_end_after_the_import(
    start: timedelta | None, end: timedelta | None, kind: TimeKind, expected: str | None
) -> None:
    at = [None if delta is None else IMPORT + delta for delta in (start, end)]
    assert check_start(at[0], at[1], IMPORT, start=kind, end=kind) == expected


def test_each_time_has_its_own_zone() -> None:
    later = IMPORT + 8 * HOUR
    assert check_start(IMPORT - HOUR, later, IMPORT, start="zoned", end="no_zone") == "zoned"
    assert check_start(IMPORT - HOUR, later, IMPORT, start="no_zone", end="zoned") == "impossible"


def test_no_run_started_before_the_year_2000() -> None:
    at = datetime(2000, 1, 1, tzinfo=UTC)
    assert check_start(at, None, IMPORT, start="zoned", end="zoned") == "zoned"
    assert check_start(at - SECOND, None, IMPORT, start="zoned", end="zoned") == "impossible"
    assert check_start(datetime.min.replace(tzinfo=UTC), None, IMPORT, start="no_zone", end="no_zone") == "impossible"


def test_runs_imported_by_an_earlier_orange_count_as_without_a_zone(lab: Lab) -> None:
    lab.lock()
    near, far = (lab.run("method", n, {"acc": 0.9}, start=LOCK + hours * HOUR) for n, hours in ((1, 3), (2, 15)))
    future = lab.run("method", 3, {"acc": 0.9}, start=IMPORT + 15 * HOUR)
    runs = lab.ws.state.experiments.runs
    for rid in (near, far, future):
        runs[rid] = runs[rid].model_copy(update={"start_check": None})
    assert _order(lab, near) == ("unknown", "zone_not_noted")  # nobody knows that run.json has no zone
    assert _order(lab, far) == ("after", "")
    assert _order(lab, future) == ("unknown", "start_impossible")


def test_files_imported_before_the_lock_started_before_it_even_when_imported_again(lab: Lab) -> None:
    rid = lab.run("method", 1, {"acc": 0.9}, start=None, imported=LOCK - HOUR)
    lab.lock()
    assert _order(lab, rid) == ("before", "imported_before")
    lab.experiments.mark_run(rid, "void", reason="wrong title")
    again = lab.bring(lab.folders[rid])
    assert _order(lab, again) == ("before", "imported_before")


def test_an_import_in_the_second_of_the_lock_is_judged_by_the_log(lab: Lab) -> None:
    """The lock has the date of the next full second."""
    moment = LOCK + timedelta(milliseconds=200)
    first = lab.run("method", 1, {"acc": 0.9}, start=None, imported=moment)
    lab.lock(moment)
    second = lab.run("method", 2, {"acc": 0.9}, start=LOCK + SECOND, end=LOCK + SECOND, imported=moment)
    assert lab.plans.version(lab.pid).locked_at == LOCK + SECOND
    assert _order(lab, first) == ("before", "imported_before")
    assert _order(lab, second) == ("after", "")


def test_a_clock_that_was_set_back_before_the_lock_does_not_hide_an_earlier_import(lab: Lab) -> None:
    rid = lab.run("method", 1, {"acc": 0.9}, start=LOCK, imported=LOCK + 2 * HOUR)
    lab.lock(LOCK - HOUR)  # the next thing that happened, on a clock that was corrected in between
    assert _order(lab, rid) == ("before", "imported_before")


def test_one_import_with_a_wrong_date_casts_doubt_on_all_runs_of_the_point(lab: Lab) -> None:
    lab.lock()
    first = lab.run("method", 1, {"acc": 0.9}, start=LOCK - 4 * HOUR, imported=LOCK - 2 * HOUR)
    second = lab.run("method", 2, {"acc": 0.9}, start=LOCK - HOUR)
    assert _order(lab, first) == _order(lab, second) == ("unknown", "clock_back")


def test_a_wrong_date_at_another_point_does_not_matter(lab: Lab) -> None:
    mine, lab.pid = lab.pid, lab.points.add_user_point("another question", hypothesis="H1", method="M").id
    lab.run("method", 1, {"acc": 0.9}, imported=LOCK + 9000 * HOUR)
    lab.pid = mine
    lab.lock()
    assert _order(lab, lab.run("method", 1, {"acc": 0.9})) == ("after", "")


def test_a_clock_that_was_set_back_after_the_lock_does_not_make_the_runs_too_early(lab: Lab) -> None:
    lab.lock(LOCK + 1000 * HOUR)  # a wrong date, corrected before the runs came
    lab.all()
    assert _order(lab, "R0001") == ("unknown", "clock_back")
    evidence = lab.evidence()
    assert evidence.plan is not None
    assert [evidence.plan.answers[item].answer for item in (PRE, SWAP)] == ["cannot_tell"] * 2
    assert evidence.passes  # the user's own answers count


@pytest.mark.parametrize("metric_used", ["acc", "f1"])
@pytest.mark.parametrize(
    ("dates", "start"),
    [
        # the clock was behind at the second lock: it may really have been locked after the run
        ((LOCK, LOCK - HOUR), LOCK + 30 * MINUTE),
        # it was ahead at the first lock: it may really have been locked before the run
        ((LOCK + 20 * HOUR, LOCK), LOCK - 2 * HOUR),
        ((LOCK + 20 * HOUR, LOCK), LOCK + 30 * HOUR),
    ],
)
def test_dates_that_fall_order_nothing(
    lab: Lab, dates: tuple[datetime, datetime], start: datetime, metric_used: str
) -> None:
    lab.lock(dates[0])
    lab.lock(dates[1], metrics=F1)
    lab.all(lambda seed, ours: {"acc": 0.9 + ours / 100 + seed / 1000, "f1": 0.8 + ours / 100 + seed / 1000}, start=start)
    assert _order(lab, "R0001", 1) == _order(lab, "R0001", 2) == ("unknown", "clock_back")
    evidence = lab.evidence(metric_used)
    assert evidence.plan is not None
    for answer in evidence.plan.answers.values():
        assert (answer.answer, answer.reason, answer.source) == ("cannot_tell", "start_unknown", "user")
        assert {run.why for run in answer.runs} == {"clock_back"}
    page = lab.page()
    assert page.time is not None and page.time.state == "cannot_tell"
    assert page.deviations == []


def test_a_version_between_two_runs(lab: Lab) -> None:
    """The version in force when a run started decides, run by run."""
    lab.lock()
    lab.run("method", 1, {"acc": 0.9, "f1": 0.8}, start=START, imported=START + HOUR)
    lab.lock(START + 2 * HOUR, metrics=F1)
    lab.run("Dense transformer", 1, {"acc": 0.8, "f1": 0.7}, start=START + 3 * HOUR)
    # R0001 was imported before version 2, whatever its times say; only run.json says that R0002 is younger than it
    for name, guilty, reason in (("acc", "R0002", "other_version"), ("f1", "R0001", "metric_not_in_plan")):
        evidence = lab.evidence(name)
        assert evidence.plan is not None
        answer = evidence.plan.answers[PRE]
        assert (answer.answer, answer.reason, [r.run for r in answer.runs]) == ("no", reason, [guilty])
