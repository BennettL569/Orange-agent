"""Evidence of a point with a locked plan: whose answer counts, what is shown, and what was previewed gets recorded."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest
from orange_core.errors import ConflictError
from orange_core.i18n import t
from orange_core.points.model import ExperimentEvidence
from orange_core.points.plan_text import answer_text, plan_lines
from orange_core.points.views import render_views
from orange_core.shared_types import RigorItem

from .lab import HOUR, LOCK, PRE, START, SWAP, YES, Lab, metric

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
    assert _answers(lab.evidence(rigor=rigor)) == [("yes", "planned_before_runs", "plan", True)] * 2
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
        "planned_before_runs metric_not_in_plan locked_after_runs runs_not_in_plan no_run_used other_hypothesis"
        " name_open split_open direction_differs start_unknown"
    ).split()
    whys = (
        "not_said set_aside other_item other_dataset dataset_not_said no_start start_impossible close no_zone"
        " clock_back imported_before started_before"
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

    monkeypatch.setattr("orange_core.experiments.service.ExperimentService.ledger", broken)
    with caplog.at_level(logging.WARNING):
        view = lab.plans.view(lab.pid)
    assert view.results_unreadable is True and view.comparison is None
    assert view.current is not None and view.current.version == 1
    assert "input/output error" in caplog.text


def test_without_a_locked_plan_there_is_nothing_to_compare(lab: Lab) -> None:
    lab.run("method", 1, {"acc": 0.9})
    view = lab.plans.view(lab.pid)
    assert view.comparison is None and view.results_unreadable is False
