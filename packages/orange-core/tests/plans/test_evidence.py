"""Evidence of a point with a locked plan: whose answer counts, what is shown, and what was previewed gets recorded."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest
from orange_core.errors import ConflictError
from orange_core.experiments import LedgerUnreadable
from orange_core.i18n import t
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.points.model import ExperimentEvidence
from orange_core.points.plan_text import answer_text, plan_lines
from orange_core.points.views import render_views
from orange_core.shared_types import RigorItem

from .lab import HOUR, IMPORT, LOCK, PRE, START, SWAP, YES, Lab, metric

LOCALES = ("en", "zh-CN")


def _answers(evidence: ExperimentEvidence) -> list[tuple[str, str, str, bool | None]]:
    assert evidence.plan is not None
    found = evidence.plan.answers
    return [(found[i].answer, found[i].reason, found[i].source, evidence.rigor[i]) for i in (PRE, SWAP)]


@pytest.mark.parametrize("said", [True, False, None])
def test_where_the_plan_cannot_tell_the_users_answer_counts(lab: Lab, said: bool | None) -> None:
    lab.lock()
    lab.all(start=None)
    evidence = lab.evidence(rigor={**YES, PRE: said, SWAP: said})
    assert _answers(evidence) == [("cannot_tell", "start_unknown", "user", said)] * 2
    assert evidence.passes is (said is True)


@pytest.mark.parametrize("said", [True, False, None])
def test_what_the_plan_knows_counts_and_the_other_items_stay_the_users(lab: Lab, said: bool | None) -> None:
    lab.lock()
    lab.all(lambda seed, ours: {"acc": 0.9 + ours / 50 + seed / 1000, "f1": 0.8 + ours / 50 + seed / 1000})
    rigor = {**YES, PRE: said, SWAP: said, RigorItem.NO_LEAKAGE: False}
    source = ("user", False) if said is False else ("plan", True)
    assert _answers(lab.evidence(rigor=rigor)) == [("yes", "planned_before_runs", *source)] * 2
    evidence = lab.evidence("f1", rigor=rigor, rigor_notes={PRE: "in the proposal of June"})
    assert _answers(evidence) == [("no", "metric_not_in_plan", "plan", False)] * 2
    assert evidence.rigor[RigorItem.NO_LEAKAGE] is False and evidence.rigor[RigorItem.FAIR_BASELINE] is True
    assert [evidence.answered_by(item) for item in RigorItem] == [
        "plan" if item in (PRE, SWAP) else "user" for item in RigorItem
    ]


@pytest.mark.parametrize(
    ("said", "note", "source", "counts"),
    [
        (True, "", "plan", False),
        (True, "  ", "plan", False),
        (False, "in the proposal of June", "plan", False),
        (True, "in the proposal of June", "user", True),
    ],
)
def test_runs_older_than_the_plan_need_a_note_where_the_metric_was_fixed(
    lab: Lab, said: bool, note: str, source: str, counts: bool
) -> None:
    lab.all(imported=LOCK - HOUR, start=LOCK - 5 * HOUR)
    lab.lock(count_earlier_runs=True)
    evidence = lab.evidence(rigor={**YES, PRE: said}, rigor_notes={PRE: note})
    assert _answers(evidence) == [
        ("no", "locked_after_runs", source, counts),
        ("cannot_tell", "locked_after_runs", "user", True),
    ]
    assert evidence.passes is counts
    asks = t("plans.answer.locked_after_runs", "en", runs="", metric="", version=0, planned="")[-30:]
    assert (asks in answer_text(evidence, PRE, "en")) is (source == "plan")
    assert asks not in answer_text(evidence, SWAP, "en")


@pytest.mark.parametrize("locale", LOCALES)
def test_a_no_of_the_user_is_never_turned_into_a_yes(lab: Lab, locale: str) -> None:
    """Orange only knows the times in run.json; the user may know that the metric was changed."""
    lab.lock()
    lab.all()
    words = "changed from f1 after the first results"
    request = lab.request(rigor={**YES, SWAP: False}, rigor_notes={SWAP: words})
    lab.points.record_evidence(lab.pid, request)
    evidence = lab.points.get(lab.pid).experiment_evidence
    assert evidence is not None and not evidence.passes
    assert _answers(evidence) == [
        ("yes", "planned_before_runs", "plan", True),
        ("yes", "planned_before_runs", "user", False),
    ]
    text = answer_text(evidence, SWAP, locale)
    assert text == t("plans.answer.planned_before_runs_user", locale, version=1) != answer_text(evidence, PRE, locale)
    lines = render_views(lab.points.get(lab.pid), locale)["evidence.md"].splitlines()
    (line,) = [line for line in lines if words in line]
    assert line.startswith("- [ ]") and t("plans.evidence.by_user", locale) in line
    assert any(text in line for line in lines)


def test_an_older_run_is_named_with_what_orange_knows_about_it(lab: Lab) -> None:
    """What was imported before the lock is certain. A time in run.json is not: it may be a local time with a Z."""
    first = lab.run("method", 1, {"acc": 0.93}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR)
    lab.lock(count_earlier_runs=True)
    second = lab.run("Dense transformer", 1, {"acc": 0.9}, start=LOCK - 6 * HOUR)
    evidence = lab.evidence()
    assert evidence.plan is not None
    assert [(run.run, run.why) for run in evidence.plan.answers[PRE].runs] == [
        (first, "imported_before"),
        (second, "started_before"),
    ]
    text = answer_text(evidence, PRE, "en")
    assert f"{first} (imported before the lock); {second} (by the time in run.json, started before the lock)" in text
    assert "a time in run.json is wrong" in text


@pytest.mark.parametrize("locale", LOCALES)
def test_a_no_that_rests_on_a_time_in_run_json_can_be_corrected_with_a_note(lab: Lab, locale: str) -> None:
    """The metric was changed before the runs; the script wrote a local time of UTC-8 with a false Z."""
    lab.lock()
    change = LOCK + 20 * HOUR
    lab.lock(change, metrics=[metric("f1")])
    lab.all(lambda seed, ours: {"acc": 0.9, "f1": 0.8 + ours / 50 + seed / 1000}, start=change + HOUR - 8 * HOUR)
    note = {item: "run.json has the local time" for item in (PRE, SWAP)}
    assert _answers(lab.evidence("f1")) == [("no", "other_version", "plan", False)] * 2
    assert "run.json" in answer_text(lab.evidence("f1"), PRE, locale)
    evidence = lab.evidence("f1", rigor_notes=note)
    assert _answers(evidence) == [("no", "other_version", "user", True)] * 2
    assert evidence.passes
    assert answer_text(evidence, PRE, locale) != answer_text(lab.evidence("f1"), PRE, locale)


def test_a_no_that_the_log_proves_needs_another_metric(lab: Lab) -> None:
    """Version 2 was locked after the import, so no time in run.json matters."""
    lab.lock()
    lab.all(lambda seed, ours: {"acc": 0.9 + ours / 50 + seed / 1000, "f1": 0.8 + ours / 50 + seed / 1000})
    lab.lock(START + 100 * HOUR, metrics=[metric("f1")])
    evidence = lab.evidence("f1", rigor_notes=dict.fromkeys((PRE, SWAP), "the time is wrong"))
    assert _answers(evidence) == [("no", "metric_not_in_plan", "plan", False)] * 2
    assert "say so on the plan page" in answer_text(evidence, PRE, "en")


@pytest.mark.parametrize("locale", LOCALES)
def test_what_came_into_the_plan_after_the_runs_is_named(lab: Lab, locale: str) -> None:
    """A weaker baseline and another dataset, planned once the results were known."""
    lab.lock()
    ours = [lab.run("method", seed, {"acc": 0.93 + seed / 1000}, dataset="SVHN") for seed in (1, 2)]
    weak = [lab.run("weak MLP", seed, {"acc": 0.6 + seed / 1000}, dataset="SVHN") for seed in (1, 2)]
    lab.lock(START + 100 * HOUR, baselines=[{"name": "weak MLP"}], datasets=[{"name": "SVHN"}])
    evidence = lab.evidence(method=ours, baseline=weak)
    assert evidence.plan is not None
    assert evidence.plan.compared.baselines == ["weak MLP"]
    assert evidence.plan.compared.added_later == ["weak MLP", "SVHN"]
    names = t("points.view.list_separator", locale).join(["weak MLP", "SVHN"])
    assert t("plans.evidence.added_later", locale, names=names) in plan_lines(evidence.plan, locale)
    lab.lock(START + 101 * HOUR, baselines=[{"name": "weak MLP"}, {"name": "CNN"}], stop="other words")
    later = [lab.run(plan, 3, {"acc": 0.9}, dataset="SVHN", start=START + 102 * HOUR, imported=START + 110 * HOUR) for plan in ("method", "CNN")]
    evidence = lab.evidence(method=later[:1], baseline=later[1:])
    assert evidence.plan is not None and evidence.plan.compared.added_later == []
    assert not any(t("plans.evidence.added_later", locale, names="")[:-1] in line for line in plan_lines(evidence.plan, locale))


@pytest.mark.parametrize("locale", LOCALES)
def test_what_was_taken_out_of_the_plan_after_the_runs_is_named(lab: Lab, locale: str) -> None:
    two = [{"name": "CIFAR-100"}, {"name": "ImageNet-100"}]
    lab.lock(datasets=two, baselines=[{"name": "Dense transformer"}, {"name": "Linear attention"}])
    lab.all()
    plan = lab.evidence().plan
    assert plan is not None and plan.compared.dropped_later == []
    lab.lock(IMPORT + HOUR, datasets=two[:1], baselines=[{"name": "Dense transformer"}], ablations=[])
    evidence = lab.evidence(ablation=[])
    assert evidence.plan is not None and {answer for answer, *_ in _answers(evidence)} == {"yes"}
    gone = ["Linear attention", "ImageNet-100", "without the gate"]
    assert evidence.plan.compared.dropped_later == gone and evidence.plan.compared.added_later == []
    line = t("plans.evidence.dropped_later", locale, names=t("points.view.list_separator", locale).join(gone))
    assert line in plan_lines(evidence.plan, locale)


def test_what_left_the_plan_before_the_runs_is_not_named(lab: Lab) -> None:
    lab.lock(LOCK - 24 * HOUR, datasets=[{"name": "CIFAR-100"}, {"name": "SVHN"}])
    lab.lock(datasets=[{"name": "CIFAR-100"}])
    lab.all()
    plan = lab.evidence().plan
    assert plan is not None and plan.compared.dropped_later == []


def test_runs_from_before_the_whole_plan_are_measured_by_its_first_version(lab: Lab) -> None:
    """The answer says already that the plan is later; only what version 2 brought is named besides."""
    days = {"start": LOCK - 5 * HOUR, "imported": LOCK - HOUR}
    ours = lab.run("method", 1, {"acc": 0.9}, **days)
    theirs = [lab.run(plan, 1, {"acc": 0.8}, **days) for plan in ("Dense transformer", "weak MLP")]
    lab.lock(count_earlier_runs=True)
    lab.lock(LOCK + HOUR, baselines=[{"name": "Dense transformer"}, {"name": "weak MLP"}])
    for baseline, later in zip(theirs, ([], ["weak MLP"]), strict=True):
        evidence = lab.evidence(method=[ours], baseline=[baseline])
        assert evidence.plan is not None and evidence.plan.compared.added_later == later


@pytest.mark.parametrize("locale", LOCALES)
def test_a_run_that_was_set_aside_is_shown_with_its_date_and_the_users_words(lab: Lab, locale: str) -> None:
    """After a *no*, setting the runs aside makes the user's answer count. That has to be visible."""
    early = lab.run("method", 9, {"f1": 0.9}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR)
    lab.lock()
    ids = lab.all(lambda seed, ours: {"acc": 0.9 + seed / 1000, "f1": 0.8 + ours / 50 + seed / 1000})
    arms = {"method": [early, *ids[:3]], "baseline": ids[3:6], "ablation": ids[6:]}
    assert _answers(lab.evidence("f1", **{**arms, "method": ids[:3]}))[0][:2] == ("no", "metric_not_in_plan")
    lab.say(runs={rid: {"kind": "none", "why": "belongs to\na pilot"} for rid in ids})
    evidence = lab.evidence("f1", **arms)
    assert evidence.plan is not None
    first, *others = evidence.plan.answers[PRE].runs
    assert (first.run, first.why, first.said, first.at) == (early, "before_plan", "", LOCK)
    assert {(run.why, run.said, run.at) for run in others} == {("set_aside", "belongs to\na pilot", IMPORT)}
    text, day = answer_text(evidence, PRE, locale), f"{IMPORT.astimezone():%Y-%m-%d}"  # the user's own day
    assert t("plans.why.before_plan", locale) in text
    assert t("plans.why.set_aside_because", locale, date=day, words="belongs to a pilot") in text
    lab.say(runs={ids[0]: {"kind": "none"}})
    left = lab.evidence("f1", method=ids[1:3], baseline=ids[3:6]).plan
    assert left is not None
    assert (ids[0], "set_aside", IMPORT) in [(run.run, run.reason, run.at) for run in left.left_out]
    lines = " ".join(plan_lines(left, locale))
    assert t("plans.why.set_aside_on", locale, date=day) in lines and "belongs to a pilot" in lines


def test_the_reason_named_first_is_the_one_the_user_can_settle(lab: Lab) -> None:
    """Three runs, three versions: for one the name is open, for one the split, for one the direction differs."""
    lab.lock(metrics=[metric("accuracy")])
    days = [START + n * 24 * HOUR for n in range(3)]
    test = {"name": "acc", "value": 0.9, "split": "test"}
    lab.run("method", 1, [test], start=days[0], imported=days[0] + HOUR)
    lab.lock(days[0] + 2 * HOUR, metrics=[metric("acc", "lower")])
    lab.run("Dense transformer", 1, [test], start=days[1], imported=days[1] + HOUR)
    lab.lock(days[1] + 2 * HOUR, metrics=[metric("top1")])
    lab.run("method", 2, [test, {**test, "split": "val"}], start=days[2], imported=days[2] + HOUR)

    def reason() -> str:
        return _answers(lab.evidence("acc", split="test"))[0][1]

    assert reason() == "name_open"
    here = [{"name": "acc", "split": "test"}]
    lab.say(values={"accuracy": here, "acc": here, "top1": [{"name": "acc", "split": "val"}]})
    assert reason() == "split_open"
    lab.say(values={"top1": here})
    assert reason() == "direction_differs"


def test_what_was_previewed_is_what_gets_recorded(lab: Lab) -> None:
    lab.lock()
    lab.all()
    preview = lab.points.preview_evidence(lab.pid, lab.request())
    assert preview.evidence.plan is not None
    lab.lock(START + 100 * HOUR, metrics=[metric("f1")])
    with pytest.raises(ConflictError) as info:
        lab.points.record_evidence(
            lab.pid, lab.request(), expected_revision=preview.revision, plan_seq=preview.plan_seq
        )
    assert info.value.details["expected_plan_seq"] == preview.plan_seq != info.value.details["plan_seq"]
    assert lab.points.get(lab.pid).experiment_evidence is None
    again = lab.points.preview_evidence(lab.pid, lab.request())
    lab.points.record_evidence(lab.pid, lab.request(), expected_revision=again.revision, plan_seq=again.plan_seq)
    recorded = lab.points.get(lab.pid).experiment_evidence
    assert recorded is not None and recorded.plan == again.evidence.plan
    assert recorded.plan is not None and recorded.plan.version == 2
    assert lab.points.get(lab.pid).status is again.point.status


def test_a_word_about_the_runs_also_makes_a_preview_old(lab: Lab) -> None:
    lab.lock()
    ids = lab.all()
    preview = lab.points.preview_evidence(lab.pid, lab.request())
    request = lab.request()
    lab.say(runs={ids[0]: {"kind": "none"}})
    with pytest.raises(ConflictError):
        lab.points.record_evidence(lab.pid, request, plan_seq=preview.plan_seq)


def test_only_a_planned_metric_passes(lab: Lab) -> None:
    lab.lock()
    lab.all(lambda seed, ours: {"acc": 0.9 + ours / 50 + seed / 1000, "f1": 0.8 + ours / 50 + seed / 1000})
    assert lab.points.preview_evidence(lab.pid, lab.request()).evidence.passes
    assert not lab.points.preview_evidence(lab.pid, lab.request("f1")).evidence.passes


@pytest.mark.parametrize("locale", LOCALES)
def test_runs_that_call_the_metric_by_another_name_are_used_as_the_user_said(lab: Lab, locale: str) -> None:
    """Two baseline runs log ``acc``, as the code of other people does: the seeds are there, so the evidence has them."""
    lab.lock(metrics=[metric("accuracy"), metric("peak memory", "lower")], ablations=[])
    ours = [lab.run("method", seed, {"accuracy": 0.93 + seed / 1000, "peak memory": 4}) for seed in (1, 2, 3)]
    theirs = [lab.run("Dense transformer", 1, {"accuracy": 0.901, "peak memory": 8})]
    theirs += [lab.run("Dense transformer", seed, {"acc": 0.9 + seed / 1000, "mem": 8}) for seed in (2, 3)]

    def used() -> dict[str, str | None]:
        runs = lab.evidence("accuracy").runs
        return {run.run_id: run.metric or "accuracy" for run in runs if run.used}

    assert list(used()) == [*ours, theirs[0]]  # nobody has said yet what ``acc`` is
    assert lab.page().pairs[0].renamed == {} and lab.page().pairs[0].baseline == theirs[:1]
    lab.say(values={"accuracy": [{"name": "accuracy"}, {"name": "acc"}]})
    assert used() == {**dict.fromkeys([*ours, theirs[0]], "accuracy"), **dict.fromkeys(theirs[1:], "acc")}
    page = lab.page()
    pairs = {pair.planned_metric: pair for pair in page.pairs}
    assert pairs["accuracy"].baseline == theirs and [*pairs["accuracy"].renamed] == theirs[1:]
    assert pairs["peak memory"].baseline == theirs[:1]  # its other name is not explained yet
    evidence = lab.evidence("accuracy", baseline=pairs["accuracy"].baseline)
    assert evidence.baseline.seeds == [1, 2, 3] and evidence.plan is not None
    assert evidence.difference == pytest.approx(page.numbers[0].rows[1].difference)  # the same number on both pages
    assert {(answer, reason) for answer, reason, *_ in _answers(evidence)} == {("yes", "planned_before_runs")}
    assert {said.name for said in evidence.plan.said} == {"accuracy", "acc"} and evidence.plan.left_out == []
    assert evidence.plan.other_metrics[0].metric == "peak memory" and evidence.passes
    lab.points.record_evidence(lab.pid, lab.request("accuracy"))
    text = render_views(lab.points.get(lab.pid), locale)["evidence.md"]
    other = t("points.evidence.other_name", locale, value="acc")
    assert [line for line in text.splitlines() if line.endswith(other)] == [
        line for line in text.splitlines() if any(f"`{run}`" in line for run in theirs[1:])
    ]
    # the same the other way round, and nothing else the runs hold is ever taken for it
    assert lab.evidence("acc").method.seeds == [1, 2, 3]
    assert [run.reason for run in lab.evidence("mem", "lower").runs if run.arm == "method"] == ["metric_missing"] * 3


def test_picking_the_best_runs_shows(lab: Lab) -> None:
    lab.run("method", 9, {"acc": 0.95}, start=LOCK - timedelta(days=2), imported=LOCK - HOUR)
    lab.lock(count_earlier_runs=True, seeds=5, baselines=[{"name": "Dense transformer"}, {"name": "Linear attention"}])
    ours = [lab.run("method", seed, {"acc": 0.9 + seed / 100}) for seed in range(1, 6)]
    theirs = [lab.run("Dense transformer", seed, {"acc": 0.85 + seed / 100}) for seed in range(1, 6)]
    other = lab.run("Linear attention", 1, {"acc": 0.99})
    failed, unsaid = (lab.run(None, seed, {"acc": 0.1}) for seed in (6, 7))
    lab.say(runs={failed: {"kind": "none", "why": "the GPU failed"}})
    evidence = lab.evidence(method=ours[2:], baseline=theirs[:3])
    assert evidence.plan is not None
    left = {run.run: (run.reason, run.why) for run in evidence.plan.left_out}
    assert left == {
        "R0001": ("before_lock", ""),
        **{run: ("not_selected", "") for run in (*ours[:2], *theirs[3:])},
        failed: ("set_aside", "the GPU failed"),
        unsaid: ("not_said", ""),
    }
    assert other not in left  # the baseline that was not compared is named in the next lines instead
    did = evidence.plan.compared
    assert (did.baselines, did.baselines_planned, did.datasets, did.datasets_planned) == (
        ["Dense transformer"],
        2,
        ["CIFAR-100"],
        1,
    )
    still = [(i.kind, i.name, i.got, i.wanted) for i in evidence.plan.still_to_run]
    assert still == [("baseline", "Linear attention", 1, 5), ("ablation", "without the gate", 0, 1)]


def test_what_else_was_planned_is_shown_whatever_came_of_it(lab: Lab) -> None:
    lab.lock(metrics=[metric("accuracy"), metric("memory", "lower"), metric("speed"), metric("loss", "lower")])

    def values(seed: int, ours: bool) -> Any:
        return {"acc": (0.929 if ours else 0.932) + seed / 1000, "memory": 4 if ours else 8}

    lab.all(values)
    lab.say(values={"accuracy": [{"name": "acc"}], "speed": "not_measured"})
    evidence = lab.evidence("memory", "lower")
    assert evidence.plan is not None
    others = [(o.metric, o.better, o.dataset, o.method_mean is not None) for o in evidence.plan.other_metrics]
    assert others == [
        ("accuracy", "higher", "CIFAR-100", True),
        ("speed", "higher", "CIFAR-100", False),
        ("loss", "lower", "CIFAR-100", False),
    ]
    assert evidence.plan.other_metrics[0].difference == pytest.approx(-0.003)
    assert [(said.metric, said.name) for said in evidence.plan.said] == [("speed", None)]
    assert [(said.metric, said.name) for said in lab.evidence("acc").plan.said] == [("accuracy", "acc"), ("speed", None)]


def test_a_fraction_beside_a_percentage_is_named_for_the_other_planned_metrics_too(lab: Lab) -> None:
    lab.lock(metrics=[metric("accuracy"), metric("memory", "lower")])

    def values(unit: str | None) -> Any:
        return lambda seed, ours: [
            {"name": "accuracy", "value": 92.2 if ours else 0.902, "unit": unit if ours else unit and "1"},
            {"name": "memory", "value": 4 if ours else 8},
        ]

    lab.all(values(None))
    evidence = lab.evidence("memory", "lower")
    assert evidence.plan is not None
    (other,) = evidence.plan.other_metrics
    assert other.looks_percent and other.difference == pytest.approx(91.298)
    hint = t("plans.numbers.looks_percent", "en", metric="accuracy", dataset="CIFAR-100", names="Dense transformer")
    assert hint in plan_lines(evidence.plan, "en")


def test_values_of_another_planned_metric_with_two_units_are_not_compared(lab: Lab) -> None:
    """As on the plan page, and as evidence on this metric, which is refused."""
    lab.lock(metrics=[metric("accuracy"), metric("memory", "lower")])
    lab.all(
        lambda seed, ours: [
            {"name": "accuracy", "value": 92.2 if ours else 0.902, "unit": "%" if ours else "1"},
            {"name": "memory", "value": 4 if ours else 8},
        ]
    )
    evidence = lab.evidence("memory", "lower")
    assert evidence.plan is not None
    assert [(o.difference, o.looks_percent) for o in evidence.plan.other_metrics] == [(None, False)]


def _since(lab: Lab) -> list[tuple[str, str, str]]:
    return [(run.run, run.why, run.said) for run in lab.plans.view(lab.pid).evidence_since]


def _recorded(lab: Lab, **changes: Any) -> list[str]:
    lab.lock(**changes)
    runs = lab.all()
    lab.points.record_evidence(lab.pid, lab.request())
    assert _since(lab) == []
    lab.clock.set(IMPORT + HOUR)
    return runs


def test_what_the_user_says_about_runs_after_the_recording_is_named(lab: Lab) -> None:
    runs = _recorded(lab)
    ours, theirs = runs[:3], runs[3:6]
    dense = {"kind": "baseline", "name": "Dense transformer"}
    lab.say(runs={theirs[0]: dense})  # what it was already
    spare = lab.run("method", 4, {"acc": 0.1})
    lab.say(runs={spare: {"kind": "none"}})  # not used
    assert _since(lab) == []
    lab.say(runs={ours[1]: {"kind": "none", "why": "wrong learning rate"}, theirs[2]: {"kind": "none"}})
    assert _since(lab) == [(ours[1], "set_aside", "wrong learning rate"), (theirs[2], "set_aside", "")]
    lab.say(runs={ours[1]: {"kind": "method"}, theirs[2]: {"kind": "method"}})
    assert _since(lab) == [(theirs[2], "other_item", "")]
    lab.say(runs={theirs[2]: dense})
    assert _since(lab) == []
    evidence = lab.points.get(lab.pid).experiment_evidence
    assert evidence is not None and evidence.valid and evidence.passes  # the record itself stays as it was


def test_another_dataset_or_baseline_after_the_recording_is_named_too(lab: Lab) -> None:
    two, both = [{"name": "CIFAR-100"}, {"name": "SVHN"}], [{"name": "Dense transformer"}, {"name": "Linear attention"}]
    runs = _recorded(lab, datasets=two, baselines=both)
    dense = {"kind": "baseline", "name": "Dense transformer"}
    lab.say(runs={runs[3]: {**dense, "datasets": ["SVHN"]}, runs[4]: {"kind": "baseline", "name": "Linear attention"}})
    assert _since(lab) == [(runs[3], "other_data", ""), (runs[4], "other_item", "")]
    lab.say(runs={runs[3]: None, runs[4]: None})
    assert _since(lab) == []


def test_another_value_for_the_metric_after_the_recording_is_named_too(lab: Lab) -> None:
    lab.lock(metrics=[metric("accuracy")])
    runs = lab.all(lambda seed, ours: {"acc": 0.9 + ours / 50 + seed / 1000, "top1": 0.8})
    lab.say(values={"accuracy": [{"name": "acc"}]})
    lab.points.record_evidence(lab.pid, lab.request())
    lab.clock.set(IMPORT + HOUR)
    lab.say(values={"accuracy": [{"name": "acc", "dataset": "CIFAR-100"}]})  # no other value
    assert _since(lab) == []
    lab.say(values={"accuracy": [{"name": "top1"}]})
    assert _since(lab) == [(run, "other_value", "") for run in runs]


def test_a_later_version_or_what_was_known_at_the_recording_is_not_something_said_since(lab: Lab) -> None:
    lab.lock(datasets=[{"name": "CIFAR-100"}, {"name": "SVHN"}])
    runs = lab.all()
    lab.say(runs={runs[1]: {"kind": "none", "why": "broken"}})
    lab.points.record_evidence(lab.pid, lab.request(method=runs[:3]))  # the user takes it all the same, and is told
    assert _since(lab) == []
    lab.lock(IMPORT + HOUR, baselines=[{"name": "Linear attention"}], datasets=[{"name": "SVHN"}])
    assert _since(lab) == []


def test_a_baseline_with_a_new_name_is_not_another_one(lab: Lab) -> None:
    runs = _recorded(lab)
    lab.lock(IMPORT + HOUR, baselines=[{"name": "Dense model"}])
    lab.say(runs={rid: {"kind": "baseline", "name": "Dense model"} for rid in runs[3:6]})
    assert _since(lab) == []


def test_a_record_from_before_the_plan_says_nothing_about_it(lab: Lab) -> None:
    runs = lab.all()
    asked = EvidenceRequest(metric="acc", better="higher", method=runs[:3], baseline=runs[3:6], rigor=YES)
    lab.points.record_evidence(lab.pid, asked)
    evidence = lab.points.get(lab.pid).experiment_evidence
    assert evidence is not None and evidence.plan is None
    lab.lock(IMPORT + HOUR)
    lab.say(runs={runs[0]: {"kind": "none", "why": "too early"}})
    assert _since(lab) == []


@pytest.mark.parametrize("locale", LOCALES)
def test_the_sheet_says_where_each_answer_comes_from(lab: Lab, locale: str) -> None:
    lab.lock(metrics=[metric("accuracy"), metric("memory", "lower")])
    ids = lab.all(lambda seed, ours: [{"name": "acc", "value": 0.9 + ours / 50 + seed / 1000, "split": "test"}])
    lab.say(values={"accuracy": [{"name": "acc", "split": "test"}]})
    lab.points.record_evidence(lab.pid, lab.request("acc", method=ids[:2], rigor_notes={RigorItem.NO_LEAKAGE: "a | b"}))
    evidence = lab.points.get(lab.pid).experiment_evidence
    assert evidence is not None and evidence.plan is not None
    text = render_views(lab.points.get(lab.pid), locale)["evidence.md"]
    lines = text.splitlines()
    block = lines[lines.index(f"## {t('plans.evidence.title', locale)}") + 1 :]
    assert all(f"- {line}" in block for line in plan_lines(evidence.plan, locale))
    assert sum(answer_text(evidence, PRE, locale) in line for line in block) == 2
    marks = [line for line in lines if line.startswith("- [x]")]
    source = [t(f"plans.evidence.by_{who}", locale) for who in ("plan", "user", "user", "user", "plan")]
    assert len(marks) == 5 and all(who in line for who, line in zip(source, marks, strict=True))
    assert "a \\| b" in marks[2]
    for raw in ("plans.", "points.", "None", "{"):
        assert not any(raw in line for line in (*block, *marks))
    for part in ("acc", "test", "accuracy", "memory", "R0003"):
        assert any(part in line for line in block)


@pytest.mark.parametrize("locale", LOCALES)
def test_every_code_has_its_words(lab: Lab, locale: str) -> None:
    lab.lock()
    lab.all()
    evidence = lab.evidence()
    assert evidence.plan is not None
    reasons = (
        "planned_before_runs metric_not_in_plan other_version locked_after_runs runs_not_in_plan no_run_used"
        " other_hypothesis name_open split_open direction_differs start_unknown"
    ).split()
    whys = (
        "not_said set_aside before_plan other_item other_dataset dataset_not_said no_start start_impossible close"
        " no_zone date_only zone_not_noted clock_back imported_before started_before dataset_open other_data other_value"
    ).split()
    runs = [{"run": f"R{n:04d}", "why": why} for n, why in enumerate([*whys, ""], 1)]
    for reason in reasons:
        for source in ("plan", "user"):
            answer = {"answer": "no", "reason": reason, "runs": runs, "version": 3, "source": source}
            plan = {**evidence.plan.model_dump(), "answers": {PRE: answer}}
            text = answer_text(ExperimentEvidence.model_validate({**evidence.model_dump(), "plan": plan}), PRE, locale)
            assert text and "plans." not in text and "{" not in text
            if "R0001" in text:
                assert all(t(f"plans.why.{why}", locale) in text for why in whys)
    assert answer_text(evidence, RigorItem.FAIR_BASELINE, locale) == ""


def test_an_unreadable_result_file_does_not_hide_the_plan(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    lab.lock()
    lab.all()
    assert lab.plans.view(lab.pid).results_unreadable is False

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("input/output error")

    monkeypatch.setattr("orange_core.experiments.service.read_ledger", broken)
    with caplog.at_level(logging.WARNING):
        view = lab.plans.view(lab.pid)
    assert view.results_unreadable is True and view.comparison is None
    assert view.current is not None and view.current.version == 1
    assert "input/output error" in caplog.text
    with pytest.raises(LedgerUnreadable):
        lab.say(values={"acc": [{"name": "acc"}]})
    lab.say(values={"acc": "not_measured"})  # needs no result to look at
    lab.say(values={"acc": None})


def test_without_a_locked_plan_there_is_nothing_to_compare(lab: Lab) -> None:
    lab.run("method", 1, {"acc": 0.9})
    view = lab.plans.view(lab.pid)
    assert view.comparison is None and view.results_unreadable is False
