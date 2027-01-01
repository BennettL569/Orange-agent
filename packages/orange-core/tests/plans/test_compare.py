"""What counts as a result of the plan, what is a question, and what is only different."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.i18n import t
from orange_core.plans.model import mentions
from orange_core.points.evidence import fraction_and_percent
from orange_core.points.model import ExperimentEvidence
from orange_core.points.plan_text import plan_lines, split_text, value_text
from orange_core.points.views import render_views

from .lab import HOUR, IMPORT, LOCK, PRE, START, Lab, acc, metric

ACCURACY = {"metrics": [metric("accuracy")]}

TWO = [{"name": "CIFAR-100"}, {"name": "SVHN"}]
DENSE = "Dense transformer"


def _asked(lab: Lab) -> list[tuple[str, str | None, list[str], list[str]]]:
    """The questions about values: kind, metric, what to choose from, for which datasets."""
    return [(q.kind, q.metric, [v.name for v in q.values], q.datasets) for q in lab.page().questions if q.metric]


def _reasons(evidence: ExperimentEvidence) -> set[tuple[str, str]]:
    assert evidence.plan is not None
    return {(answer.answer, answer.reason) for answer in evidence.plan.answers.values()}


def _runs(lab: Lab) -> dict[str, tuple[str | None, str, list[str], str]]:
    return {run.run: (run.kind, run.name, run.datasets, run.source) for run in lab.page().runs}


def test_runs_that_cannot_be_evidence_are_no_results_either(lab: Lab) -> None:
    lab.lock()
    void, failed, unknown, good = (
        lab.run("method", seed, {"acc": 0.9}, **options)
        for seed, options in ((1, {}), (2, {"exit_code": 1}), (3, {"exit_code": None}), (4, {}))
    )
    lab.experiments.mark_run(void, "void", reason="wrong")
    copy = lab.experiments.import_run(lab.folders[good], point_id=lab.pid, title="t", allow_duplicate=True).run.id
    page = lab.page()
    assert {aside.run: aside.reason for aside in page.not_counted} == {
        void: "void",
        failed: "not_succeeded",
        unknown: "not_succeeded",
        copy: "duplicate_files",
    }
    assert page.got == 1 and page.items[0].runs == [good]
    elsewhere = lab.run("method", 5, {"acc": 0.9}, dataset="ImageNet")
    both = lab.run("method", 5, {"acc": 0.9}, dataset="ImageNet, CIFAR-100")
    unsaid = lab.run(None, 6, {"acc": 0.9}, dataset="ImageNet")
    assert {run.run: run.not_counted for run in lab.page().runs} == {
        **{aside.run: aside.reason for aside in page.not_counted},
        good: None,
        elsewhere: "other_dataset",
        both: None,  # its results on the planned dataset count
        unsaid: None,  # a question, no answer
    }
    assert page.questions == page.deviations == []


def test_the_word_of_the_user_comes_before_the_label(lab: Lab) -> None:
    lab.lock(datasets=TWO)
    rid = lab.run("method", 1, {"acc": 0.9}, dataset="CIFAR-100")
    assert _runs(lab)[rid] == ("method", "", ["CIFAR-100"], "label")
    lab.say(runs={rid: {"kind": "baseline", "name": "dense-TRANSFORMER", "datasets": ["svhn"]}})
    assert _runs(lab)[rid] == ("baseline", DENSE, ["SVHN"], "user")
    lab.say(runs={rid: None})
    assert _runs(lab)[rid] == ("method", "", ["CIFAR-100"], "label")


def test_a_renamed_entry_is_asked_again_and_never_read_from_the_label(lab: Lab) -> None:
    """The user corrected a wrong label. When the name leaves the plan, the wrong label must not come back."""
    lab.lock(datasets=TWO)
    rid = lab.run("method", 1, {"acc": 0.9}, dataset="CIFAR-100")
    lab.say(runs={rid: {"kind": "baseline", "name": DENSE, "datasets": ["SVHN"]}})
    lab.lock(IMPORT + HOUR, baselines=[{"name": "Dense (official)"}])
    assert _runs(lab)[rid] == (None, "", ["SVHN"], "none")
    assert [(q.kind, q.runs) for q in lab.page().questions] == [("run_not_said", [rid])]
    lab.say(runs={rid: {"kind": "method", "datasets": ["SVHN"]}})
    lab.lock(IMPORT + 2 * HOUR, datasets=[{"name": "CIFAR-100"}, {"name": "SVHN cropped"}])
    assert _runs(lab)[rid] == ("method", "", [], "user")
    assert [(q.kind, q.runs) for q in lab.page().questions] == [("dataset_not_said", [rid])]
    assert lab.page().got == 0


def test_datasets_of_a_run(lab: Lab) -> None:
    lab.lock(datasets=[{"name": "Re=100, coarse"}, {"name": "SVHN"}])
    whole = lab.run("method", 1, {"acc": 0.9}, dataset="re=100, coarse")
    both = lab.run("method", 2, {"acc": 0.9}, dataset="Re=100, coarse; SVHN")
    partly = lab.run("method", 3, {"acc": 0.9}, dataset="SVHN; ImageNet")
    nothing = lab.run("method", 4, {"acc": 0.9}, dataset=None)
    runs = _runs(lab)
    assert runs[whole][2] == ["Re=100, coarse"]
    assert runs[both][2] == ["SVHN"]  # a name that holds a separator is found only when it stands alone
    assert runs[partly][2] == ["SVHN"] and runs[nothing][2] == []
    page = lab.page()
    assert [(d.kind, d.runs, d.datasets, d.counted) for d in page.deviations] == [
        ("other_dataset", [both], ["Re=100", "coarse"], True),
        ("other_dataset", [partly], ["ImageNet"], True),
    ]
    assert [(q.kind, q.runs) for q in page.questions] == [("dataset_not_said", [nothing])]


def test_an_only_dataset_needs_no_word_and_an_ablation_needs_none_at_all(lab: Lab) -> None:
    lab.lock()
    rid = lab.run("method", 1, {"acc": 0.9}, dataset=None)
    assert _runs(lab)[rid][2] == ["CIFAR-100"] and lab.page().got == 1
    lab.lock(IMPORT + HOUR, datasets=TWO)
    ablation = lab.run("without the gate", 1, {"other": 0.9}, dataset=None, imported=IMPORT + 2 * HOUR)
    page = lab.page()
    assert [item.runs for item in page.items if item.kind == "ablation"] == [[ablation]]
    assert [(q.kind, q.runs) for q in page.questions] == [("dataset_not_said", [rid])]


def test_progress_counts_seeds_once_and_at_most_what_was_asked_for(lab: Lab) -> None:
    lab.lock()
    for seed in (1, 1, 2, None, None):
        lab.run("method", seed, {"acc": 0.9})
    lines = [{"name": "acc", "value": 0.8, "seed": seed} for seed in (1, 2)]
    lab.run(DENSE, None, lines)
    ours, theirs, _ = lab.page().items
    assert (ours.got, ours.wanted, ours.without_seed, len(ours.runs)) == (3, 3, 2, 5)
    assert (theirs.got, theirs.without_seed) == (2, 0)  # both seeds in one file
    more = [(item.kind, item.got, item.wanted) for item in lab.page().to_run]
    assert more == [("baseline", 2, 3), ("ablation", 0, 1)]


def test_two_runs_without_a_seed_are_two_results(lab: Lab) -> None:
    lab.lock()
    lab.run("method", None, {"acc": 0.9})
    lab.run("method", None, {"acc": 0.91})
    assert lab.page().items[0].got == 2


def test_notes_may_change_and_so_may_everything_before_the_first_run(lab: Lab) -> None:
    lab.lock()
    lab.lock(LOCK + HOUR, success="much better", seeds=1)
    lab.run("method", 1, {"acc": 0.9})
    lab.lock(IMPORT + HOUR, steps="other words", budget="more", limits="one dataset only")
    assert lab.page().deviations == []
    lab.lock(IMPORT + 2 * HOUR, success="better", steps="again")
    (changed,) = lab.page().deviations
    assert (changed.kind, changed.version, changed.changed) == ("changed_after_start", 4, ["success"])


def test_a_metric_that_some_runs_lack(lab: Lab) -> None:
    lab.lock(metrics=[metric("acc"), metric("memory", "lower")])
    lab.run("method", 1, {"acc": 0.9, "memory": 4})
    lack = lab.run(DENSE, 1, {"acc": 0.8})
    lab.run("without the gate", 1, {"other": 1})  # an ablation need not measure everything
    lab.run(None, 1, {"other": 2})
    (missing,) = lab.page().deviations
    assert (missing.kind, missing.metric, missing.runs) == ("metric_absent", "memory", [lack])
    assert [q.kind for q in lab.page().questions] == ["run_not_said"]


def test_a_set_aside_run_is_named_with_its_reason_and_is_no_deviation(lab: Lab) -> None:
    lab.lock()
    rid = lab.run("method", 1, {"acc": 0.9}, dataset="ImageNet")
    lab.say(runs={rid: {"kind": "none", "why": "the GPU failed"}})
    page = lab.page()
    assert page.deviations == page.questions == []
    assert [(a.run, a.reason, a.why, a.started) for a in page.set_aside] == [(rid, "set_aside", "the GPU failed", "after")]


def test_a_value_that_is_there_counts_more_than_not_measured(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"loss": 0.9})
    lab.say(values={"acc": "not_measured"})
    assert [d.kind for d in lab.page().deviations] == ["not_measured"]
    lab.run("method", 2, {"acc": 0.9})
    assert [(d.kind, d.runs) for d in lab.page().deviations] == [("metric_absent", ["R0001"])]


def test_an_explained_name_is_taken_as_explained(lab: Lab) -> None:
    """``acc`` on SVHN was explained, so ``acc`` is no longer read as the metric for everything."""
    lab.lock(datasets=TWO)
    rid = lab.run("method", 1, {"acc": 0.9, "acc c100": 0.8}, dataset="CIFAR-100, SVHN")
    numbers = {table.dataset: table.rows[0].mean for table in lab.page().numbers}
    assert numbers == {"CIFAR-100": None, "SVHN": None}  # one value for two datasets: nobody can say which
    lab.say(values={"acc": [{"name": "acc", "dataset": "SVHN"}, {"name": "acc c100", "dataset": "CIFAR-100"}]})
    numbers = {table.dataset: table.rows[0].mean for table in lab.page().numbers}
    assert numbers == {"CIFAR-100": 0.8, "SVHN": 0.9} and _runs(lab)[rid][2] == ["CIFAR-100", "SVHN"]


def test_two_names_for_one_metric(lab: Lab) -> None:
    """Runs may use different names. Two in one run are two values for one number, so it stays a question."""
    lab.lock()
    lab.run("method", 1, {"acc": 0.9})
    lab.run("method", 2, {"top1": 0.7})
    lab.say(values={"acc": [{"name": "acc"}, {"name": "top1"}]})
    page = lab.page()
    assert page.questions == [] and page.numbers[0].rows[0].mean == pytest.approx(0.8)
    lab.run("method", 3, {"acc": 0.9, "top1": 0.5})
    page = lab.page()
    assert _asked(lab) == [("name_open", "acc", ["acc", "top1"], ["CIFAR-100"])]
    assert (page.numbers[0].rows[0].mean, page.numbers[0].rows[0].n) == (None, 0)


def test_numbers_wait_for_the_answer_which_value_is_meant(lab: Lab) -> None:
    lab.lock()

    def values(seed: int, ours: bool) -> Any:
        return [{"name": "acc", "value": 0.9 + ours / 100 + seed / 1000, "split": split} for split in ("val", "test")]

    lab.all(values)
    page = lab.page()
    assert [(q.kind, [(v.name, v.split) for v in q.values]) for q in page.questions] == [
        ("split_open", [("acc", "test"), ("acc", "val")])
    ]
    assert page.pairs == [] and all(row.mean is None for table in page.numbers for row in table.rows)
    lab.say(values={"acc": [{"name": "acc", "split": "test"}]})
    page = lab.page()
    (pair,) = page.pairs
    assert (pair.metric, pair.split, pair.better, pair.planned_baseline) == ("acc", "test", "higher", DENSE)
    (table,) = page.numbers
    assert [row.n for row in table.rows] == [3, 3]
    assert table.rows[1].difference == pytest.approx(0.01)


def test_the_method_on_one_split_and_the_baseline_on_another_give_no_number(lab: Lab) -> None:
    lab.lock()
    for plan, split in (("method", "val"), (DENSE, "test")):
        lab.run(plan, 1, [{"name": "acc", "value": 0.9, "split": split}])
    page = lab.page()
    assert [q.kind for q in page.questions] == ["split_open"] and page.pairs == []
    assert all(row.mean is None for row in page.numbers[0].rows)


def test_an_answer_without_a_split_leaves_the_question_which_split(lab: Lab) -> None:
    """One number for two splits would be invented, and an empty table must say why it is empty."""
    lab.lock(metrics=[metric("accuracy")])
    for plan in ("method", DENSE):
        lab.run(plan, 1, [{"name": "acc", "value": 0.9, "split": split} for split in ("val", "test")])
    lab.say(values={"accuracy": [{"name": "acc"}]})
    page = lab.page()
    assert [(q.kind, [(v.name, v.split) for v in q.values]) for q in page.questions] == [
        ("split_open", [("acc", "test"), ("acc", "val")])
    ]
    assert page.pairs == [] and page.numbers[0].rows[0].mean is None
    assert _reasons(lab.evidence("acc", split="val")) == {("cannot_tell", "split_open")}
    lab.say(values={"accuracy": [{"name": "acc", "split": "test"}]})
    page = lab.page()
    assert page.questions == [] and page.numbers[0].rows[0].n == 1


def test_a_run_whose_value_is_not_a_number_is_not_offered(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"acc": float("nan")})
    good = lab.run("method", 2, {"acc": 0.9})
    lab.run(DENSE, 1, {"acc": 0.8})
    (pair,) = lab.page().pairs
    assert pair.method == [good]


def test_ready_evidence_uses_runs_after_the_lock_while_there_are_any(lab: Lab) -> None:
    early = [
        lab.run(plan, 9, {"acc": 0.9}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR) for plan in ("method", DENSE)
    ]
    lab.lock(count_earlier_runs=True)
    (pair,) = lab.page().pairs
    assert (pair.method, pair.baseline, pair.ablation) == ([early[0]], [early[1]], [])
    ids = lab.all()
    (pair,) = lab.page().pairs
    assert (pair.method, pair.baseline, pair.ablation) == (ids[:3], ids[3:6], ids[6:])
    assert lab.evidence(**pair.model_dump(include={"metric", "better", "split", "method", "baseline", "ablation"})).passes


def test_evidence_looks_at_the_role_of_each_run(lab: Lab) -> None:
    lab.lock()
    ids = lab.all()
    evidence = lab.evidence(method=[*ids[:3], ids[6]], ablation=[])
    assert evidence.plan is not None
    for answer in evidence.plan.answers.values():
        assert (answer.answer, answer.reason) == ("cannot_tell", "runs_not_in_plan")
        assert [(run.run, run.why) for run in answer.runs] == [(ids[6], "other_item")]


def test_evidence_without_a_usable_run_is_left_to_the_user(lab: Lab) -> None:
    lab.lock()
    lab.all(exit_code=1)
    ids = [f"R{n:04d}" for n in range(1, 7)]
    evidence = lab.evidence(method=ids[:3], baseline=ids[3:])
    assert evidence.plan is not None and evidence.method.mean is None
    assert {(a.answer, a.reason, a.source) for a in evidence.plan.answers.values()} == {
        ("cannot_tell", "no_run_used", "user")
    }


def test_every_version_at_a_start_must_have_the_same_claim(lab: Lab) -> None:
    """The card of today fits version 2; the first runs started under version 1 with another claim."""
    lab.points.update_fields(lab.pid, {"hypothesis": "H0"})
    lab.lock(hypothesis="H0")
    lab.run("method", 1, {"acc": 0.9}, start=START, imported=START + HOUR)
    lab.points.update_fields(lab.pid, {"hypothesis": "H1"})
    lab.lock(START + 2 * HOUR, hypothesis="H1")
    lab.run(DENSE, 1, {"acc": 0.8}, start=START + 3 * HOUR)
    evidence = lab.evidence()
    assert evidence.plan is not None
    assert {answer.reason for answer in evidence.plan.answers.values()} == {"other_hypothesis"}


def test_the_first_version_before_the_runs_is_named(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"acc": 0.9}, start=START, imported=START + HOUR)
    lab.lock(START + 2 * HOUR, seeds=5)
    lab.run(DENSE, 1, {"acc": 0.8}, start=START + 3 * HOUR)
    evidence = lab.evidence()
    assert evidence.plan is not None and {a.version for a in evidence.plan.answers.values()} == {1}
    assert evidence.plan.version == 2


def test_other_metrics_are_those_planned_for_the_runs_used(lab: Lab) -> None:
    """Dropping a metric after the runs does not make it disappear."""
    lab.lock(metrics=[metric("acc"), metric("f1")])
    lab.all(lambda seed, ours: {"acc": 0.9 + ours / 50 + seed / 1000, "f1": 0.8 - ours / 50 + seed / 1000})
    lab.lock(IMPORT + HOUR, metrics=[metric("acc")])
    evidence = lab.evidence()
    assert evidence.plan is not None
    assert [(o.metric, o.difference) for o in evidence.plan.other_metrics] == [("f1", pytest.approx(-0.02))]


def test_left_out_names_only_what_could_have_been_used(lab: Lab) -> None:
    lab.run(None, 8, {"acc": 0.9}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR)
    lab.lock(datasets=TWO, count_earlier_runs=True)
    here = [lab.run(plan, 1, {"acc": 0.9}, dataset="CIFAR-100") for plan in ("method", DENSE)]
    lab.run("method", 2, {"acc": 0.9}, dataset="SVHN")
    second = lab.run("method", 2, {"acc": 0.8}, dataset="CIFAR-100")
    evidence = lab.evidence(method=here[:1], baseline=here[1:])
    assert evidence.plan is not None
    assert [(run.run, run.reason) for run in evidence.plan.left_out] == [(second, "not_selected")]
    assert evidence.plan.compared.datasets == ["CIFAR-100"]


def keras(seed: int, ours: bool) -> Any:
    """``accuracy`` is the value on the training data."""
    return {"accuracy": 0.999, "val_accuracy": (0.93 if ours else 0.9) + seed / 1000, "loss": 0.1}


def per_dataset(seed: int, ours: bool) -> Any:
    return {"cifar100/acc": (0.93 if ours else 0.9) + seed / 1000, "svhn/acc": (0.9 if ours else 0.8) + seed / 1000}


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        ("val_accuracy", "accuracy", True),
        ("svhn/acc", "ACC", True),
        ("Accuracy@1", "accuracy", True),
        ("train/peak_memory_gb", "peak memory", True),
        ("验证集acc", "acc", True),
        ("验证集准确率", "准确率", True),
        ("top1准确率", "准确率", True),
        ("cifar100/acc", "CIFAR-100", True),
        ("CIFAR_100_acc", "CIFAR-100", True),
        ("acc_cifar 100", "cifar100", True),
        ("数据集A准确率", "数据集 A", True),
        ("cifar100/acc", "CIFAR-10", False),
        ("cifar10/acc", "CIFAR-100", False),
        ("v21", "v2 1", False),
        ("vaccine", "acc", False),
        ("f10", "f1", False),
        ("accuracy", "val accuracy", False),
        ("accuracy", "%", False),
    ],
)
def test_a_name_that_mentions_another_one(text: str, name: str, expected: bool) -> None:
    assert mentions(text, name) is expected


def test_a_value_that_mentions_the_metric_is_asked_about_and_never_failed(lab: Lab) -> None:
    lab.lock(**ACCURACY)
    lab.all(keras)
    assert _asked(lab) == [("name_open", "accuracy", ["accuracy", "val_accuracy"], ["CIFAR-100"])]
    page = lab.page()
    assert page.pairs == [] and all(row.mean is None for row in page.numbers[0].rows)
    for name in ("val_accuracy", "accuracy"):
        evidence = lab.evidence(name)
        assert _reasons(evidence) == {("cannot_tell", "name_open")}
        assert evidence.plan is not None and evidence.plan.other_metrics == []  # it may be this very value
    assert lab.evidence("val_accuracy").passes  # as without a plan
    loss = lab.evidence("loss", "lower")
    assert _reasons(loss) == {("no", "metric_not_in_plan")}
    assert loss.plan is not None
    assert [(m.metric, m.method_mean) for m in loss.plan.other_metrics] == [("accuracy", None)]


def test_the_answer_replaces_the_name(lab: Lab) -> None:
    lab.lock(**ACCURACY)
    lab.all(keras)
    lab.say(values={"accuracy": [{"name": "val_accuracy"}]})
    page = lab.page()
    assert page.questions == page.deviations == []
    assert [(row.mean, row.n) for row in page.numbers[0].rows] == [(pytest.approx(0.932), 3), (pytest.approx(0.902), 3)]
    assert [pair.metric for pair in page.pairs] == ["val_accuracy"]
    assert _reasons(lab.evidence("val_accuracy")) == {("yes", "planned_before_runs")}
    training = lab.evidence("accuracy")
    assert _reasons(training) == {("no", "metric_not_in_plan")}
    assert training.plan is not None and [said.name for said in training.plan.said] == ["val_accuracy"]
    lab.say(values={"accuracy": [{"name": "accuracy"}]})
    assert lab.page().questions == [] and lab.page().numbers[0].rows[0].mean == pytest.approx(0.999)


def test_a_planned_metric_is_no_other_candidate(lab: Lab) -> None:
    lab.lock(metrics=[metric("accuracy"), metric("val accuracy")])
    lab.all(keras)
    assert _asked(lab) == []
    assert _reasons(lab.evidence("val_accuracy")) == {("yes", "planned_before_runs")}


def test_values_that_all_belong_to_another_metric_are_not_called_no_values(lab: Lab) -> None:
    lab.lock(metrics=[metric("accuracy"), metric("f1")])
    lab.run("method", 1, {"f1": 0.9})
    assert [(q.metric, q.values, q.taken) for q in lab.page().questions] == [("accuracy", [], True)]
    empty = lab.run("method", 2, {})
    lab.say(runs={"R0001": {"kind": "none"}})
    assert {(q.metric, q.taken) for q in lab.page().questions} == {("accuracy", False), ("f1", False)}
    lab.say(runs={empty: {"kind": "none"}})
    assert lab.page().questions == []


@pytest.mark.parametrize("datasets", [("CIFAR-100", "CIFAR-100, SVHN"), ("CIFAR-100, SVHN", "CIFAR-100")])
def test_the_values_offered_do_not_depend_on_the_order_of_the_runs(lab: Lab, datasets: tuple[str, str]) -> None:
    """In the run on both datasets ``acc`` is a value on SVHN, so it may be the accuracy on CIFAR-100. In the other one it
    is the planned ``acc``."""
    lab.lock(metrics=[metric("accuracy"), metric("acc")], datasets=TWO)
    for dataset, plan in zip(datasets, ("method", DENSE), strict=True):
        lab.run(plan, 1, {"acc": 0.9}, dataset=dataset)
    lab.say(values={"acc": [{"name": "acc", "dataset": "SVHN"}]})
    assert _asked(lab) == [("name_open", "accuracy", ["acc"], ["CIFAR-100", "SVHN"])]


def test_a_question_about_a_run_names_its_folder_and_its_unknown_label(lab: Lab) -> None:
    lab.lock(datasets=TWO)
    lab.run("dense", 1, {"acc": 0.9})
    lab.run("method", 1, {"acc": 0.9}, dataset=None)
    asked = {q.kind: [(s.run, s.folder, s.label) for s in q.sources] for q in lab.page().questions}
    assert asked == {
        "run_not_said": [("R0001", "result-1", "dense")],
        "dataset_not_said": [("R0002", "result-2", "")],
    }
    assert {run.id: run.folder for run in lab.experiments.list_runs()} == {"R0001": "result-1", "R0002": "result-2"}


def test_another_candidate_beside_a_name_with_several_splits(lab: Lab) -> None:
    lab.lock()

    def values(seed: int, ours: bool) -> Any:
        return [{"name": name, "value": 0.9 + seed / 1000, "split": s} for name, s in (("acc", "a"), ("acc", "b"), ("val_acc", "a"))]

    lab.all(values)
    assert _asked(lab) == [("name_open", "acc", ["acc", "acc", "val_acc"], ["CIFAR-100"])]
    assert _reasons(lab.evidence("val_acc")) == {("cannot_tell", "name_open")}


def test_later_runs_may_use_the_planned_name(lab: Lab) -> None:
    """The user explained ``acc`` and then corrected the script."""
    lab.lock(**ACCURACY)
    lab.run("method", 1, {"acc": 0.8})
    lab.say(values={"accuracy": [{"name": "acc"}]})
    lab.run("method", 2, {"accuracy": 0.9})
    page = lab.page()
    assert page.questions == page.deviations == []
    assert (page.numbers[0].rows[0].mean, page.numbers[0].rows[0].n) == (pytest.approx(0.85), 2)


def test_a_name_that_the_user_corrected_does_not_come_back(lab: Lab) -> None:
    """Where ``val_accuracy`` is missing, the training value must not take its place."""
    lab.lock(**ACCURACY)
    lab.run("method", 1, keras(1, True))
    lab.say(values={"accuracy": [{"name": "val_accuracy"}]})
    lack = lab.run("method", 2, {"accuracy": 0.999})
    page = lab.page()
    assert (page.numbers[0].rows[0].mean, page.numbers[0].rows[0].n) == (pytest.approx(0.931), 1)
    assert [(d.kind, d.runs) for d in page.deviations] == [("metric_absent", [lack])]


def test_an_answer_for_one_dataset_leaves_the_question_for_the_other(lab: Lab) -> None:
    lab.lock(datasets=TWO, **ACCURACY)
    lab.all(per_dataset, dataset="CIFAR-100, SVHN")
    both = ["cifar100/acc", "svhn/acc"]
    assert _asked(lab) == [("name_open", "accuracy", both, ["CIFAR-100", "SVHN"])]
    cifar = {"name": "cifar100/acc", "dataset": "CIFAR-100"}
    lab.say(values={"accuracy": [cifar]})
    assert _asked(lab) == [("name_open", "accuracy", ["svhn/acc"], ["SVHN"])]
    numbers = {table.dataset: [row.mean is None for row in table.rows] for table in lab.page().numbers}
    assert numbers == {"CIFAR-100": [False, False], "SVHN": [True, True]}
    assert _reasons(lab.evidence("svhn/acc")) == {("cannot_tell", "name_open")}
    assert _reasons(lab.evidence("cifar100/acc")) == {("yes", "planned_before_runs")}
    lab.say(values={"accuracy": [cifar, {"name": "svhn/acc", "dataset": "SVHN"}]})
    assert _asked(lab) == []
    evidence = lab.evidence("svhn/acc")
    assert _reasons(evidence) == {("yes", "planned_before_runs")}
    assert evidence.plan is not None and evidence.plan.compared.datasets == ["SVHN"]


def test_a_value_explained_for_another_dataset_is_not_this_one(lab: Lab) -> None:
    lab.lock(datasets=TWO, **ACCURACY)
    lab.run("method", 1, {"acc": 0.9}, dataset="SVHN")
    lab.say(values={"accuracy": [{"name": "acc", "dataset": "SVHN"}]})
    lab.run("method", 2, {"acc": 0.8}, dataset="CIFAR-100")
    assert _asked(lab) == [("name_open", "accuracy", ["acc"], ["CIFAR-100"])]
    here = {"method": ["R0002"], "baseline": ["R0001"]}
    evidence = lab.evidence("acc", **here)
    assert evidence.plan is not None  # R0001 is the method, so it cannot be a baseline
    assert _reasons(evidence) == {("cannot_tell", "runs_not_in_plan")}
    lab.run(DENSE, 2, {"acc": 0.7}, dataset="CIFAR-100")
    assert _reasons(lab.evidence("acc", method=["R0002"], baseline=["R0003"])) == {("cannot_tell", "name_open")}


def test_values_can_say_the_dataset_of_runs_that_do_not(lab: Lab) -> None:
    """One answer settles both, so both are asked at once."""
    lab.lock(datasets=TWO, ablations=[], **ACCURACY)
    for plan in ("method", DENSE):
        for seed in (1, 2, 3):
            lab.run(plan, seed, per_dataset(seed, plan == "method"), dataset=None)
    assert [q.kind for q in lab.page().questions] == ["dataset_not_said", "name_open"]
    both = ["cifar100/acc", "svhn/acc"]
    assert _asked(lab) == [("name_open", "accuracy", both, ["CIFAR-100", "SVHN"])]
    lab.say(values={"accuracy": [{"name": n, "dataset": d["name"]} for n, d in zip(both, TWO, strict=True)]})
    page = lab.page()
    assert (page.got, page.wanted, page.questions) == (12, 12, [])
    lab.run("method", 4, {"top1": 0.9}, dataset=None)  # where other runs answer it, the metric is not asked again
    assert [q.kind for q in lab.page().questions] == ["dataset_not_said"]


def test_a_run_without_a_dataset_opens_no_question_that_other_runs_have_answered(lab: Lab) -> None:
    """The numbers are there, so only the dataset is asked; once it is known, so is the second value."""
    lab.lock(datasets=TWO, **ACCURACY)
    for dataset in ("CIFAR-100", "SVHN"):
        lab.run("method", 1, {"accuracy": 0.9}, dataset=dataset)
    late = lab.run("method", 2, {"accuracy": 0.99, "val_accuracy": 0.9}, dataset=None)
    page = lab.page()
    assert [q.kind for q in page.questions] == ["dataset_not_said"]
    assert [table.rows[0].mean for table in page.numbers] == [0.9, 0.9]
    lab.say(runs={late: {"kind": "method", "datasets": ["SVHN"]}})
    assert _asked(lab) == [("name_open", "accuracy", ["accuracy", "val_accuracy"], ["SVHN"])]


def test_a_value_name_without_the_dataset_never_places_a_run(lab: Lab) -> None:
    """``acc`` was explained for the runs on CIFAR-100. A week later runs on SVHN come in, and they hold ``acc`` too."""
    lab.lock(datasets=TWO, ablations=[], **ACCURACY)
    first = _six(lab, dataset=None)
    lab.say(runs={r: {"kind": "method"} | {"datasets": ["CIFAR-100"]} for r in first[:3]})
    lab.say(runs={r: {"kind": "baseline", "name": DENSE, "datasets": ["CIFAR-100"]} for r in first[3:]})
    lab.say(values={"accuracy": [{"name": "acc", "dataset": "CIFAR-100"}]})
    before = lab.page()
    assert before.got == 6 and before.questions == []
    later = _six(lab, lambda seed, ours: {"acc": acc(seed, ours)["acc"] - 0.3}, dataset=None, imported=IMPORT + 168 * HOUR)
    page = lab.page()
    assert page.got == 6 and [(q.kind, q.runs) for q in page.questions if not q.metric] == [("dataset_not_said", later)]
    assert [row.mean for row in page.numbers[0].rows] == [row.mean for row in before.numbers[0].rows]
    assert all(run not in later for pair in page.pairs for run in (*pair.method, *pair.baseline))
    assert _reasons(lab.evidence()) == OPEN  # all twelve, chosen by hand


def test_a_run_with_a_value_of_a_further_dataset_is_asked_about(lab: Lab) -> None:
    """The name of one explained value carries its dataset, that of the other does not."""
    lab.lock(datasets=TWO, ablations=[], **ACCURACY)
    lab.run("method", 1, {"cifar100/acc": 0.9, "second": 0.8}, dataset=None)
    words = [{"name": "cifar100/acc", "dataset": "CIFAR-100"}]
    lab.say(values={"accuracy": words})
    assert [q.kind for q in lab.page().questions if not q.metric] == []
    lab.say(values={"accuracy": [*words, {"name": "second", "dataset": "SVHN"}]})
    assert [q.kind for q in lab.page().questions if not q.metric] == ["dataset_not_said"]


def test_the_name_of_one_value_says_nothing_about_the_others_of_its_run(lab: Lab) -> None:
    """Both datasets in one run, and a joint ``memory``. Only the first value is explained so far."""
    lab.lock(datasets=TWO, ablations=[], metrics=[metric("accuracy"), metric("memory", "lower")])

    def values(seed: int, ours: bool) -> Any:
        return {**per_dataset(seed, ours), "memory": (4 if ours else 8) + seed / 100}

    runs = _six(lab, values, dataset=None)
    cifar = {"name": "cifar100/acc", "dataset": "CIFAR-100"}
    lab.say(values={"accuracy": [cifar]})
    assert _asked(lab) == [("name_open", "accuracy", ["svhn/acc"], ["SVHN"])]
    numbers = {(t.metric, t.dataset): (t.open, t.rows[0].n) for t in lab.page().numbers}
    assert numbers["accuracy", "CIFAR-100"] == (None, 3)
    assert numbers["memory", "CIFAR-100"] == ("dataset_open", 0)
    assert [(p.planned_metric, p.dataset) for p in lab.page().pairs] == [("accuracy", "CIFAR-100")]
    joint = lab.evidence("memory", "lower")
    assert joint.plan is not None and {r.why for r in joint.plan.answers[PRE].runs} == {"dataset_open"}
    assert (joint.plan.compared.datasets, joint.plan.compared.dataset_open) == ([], runs)
    lab.say(values={"accuracy": [cifar, {"name": "svhn/acc", "dataset": "SVHN"}]})
    assert _asked(lab) == [] and lab.page().got == 12


@pytest.mark.parametrize("label", ["CIFAR-100; SVHN", None])
def test_only_what_both_sides_have_is_compared(lab: Lab, label: str | None) -> None:
    lab.lock(datasets=TWO, ablations=[])
    if label is None:  # the method on one dataset, the baseline on the other
        runs = [lab.run("method", s, acc(s, True), dataset="CIFAR-100") for s in (1, 2, 3)]
        runs += [lab.run(DENSE, s, acc(s, False), dataset="SVHN") for s in (1, 2, 3)]
    else:  # nobody has said which one the value is from
        runs = _six(lab, lambda seed, ours: {"svhn/acc": acc(seed, ours)["acc"]}, dataset=label)
    evidence = lab.evidence("acc" if label is None else "svhn/acc")
    assert evidence.plan is not None
    did = evidence.plan.compared
    assert did.datasets == [] and did.datasets_planned == 2
    assert (did.one_side, did.dataset_open) == ((["CIFAR-100", "SVHN"], []) if label is None else ([], runs))
    text = " ".join(plan_lines(evidence.plan, "en"))
    assert ("on 0 of 2 planned datasets" in text and "Nothing is compared on CIFAR-100, SVHN" in text) is (label is None)
    assert ("Orange cannot tell on which datasets" in text) is (label is not None)


def test_a_dataset_of_one_side_only_is_named_beside_what_was_compared(lab: Lab) -> None:
    lab.lock(datasets=TWO, ablations=[])
    _six(lab, dataset="CIFAR-100")
    for seed in (4, 5, 6):
        lab.run("method", seed, acc(seed, True), dataset="SVHN")
    evidence = lab.evidence()
    assert evidence.plan is not None
    assert (evidence.plan.compared.datasets, evidence.plan.compared.one_side) == (["CIFAR-100"], ["SVHN"])


def test_no_side_is_called_missing_while_the_data_of_a_run_are_open(lab: Lab) -> None:
    lab.lock(datasets=TWO, ablations=[])
    for seed in (1, 2, 3):
        lab.run("method", seed, acc(seed, True), dataset="CIFAR-100")
        lab.run(DENSE, seed, acc(seed, False), dataset="CIFAR-100; SVHN")  # the value may well be from CIFAR-100
    evidence = lab.evidence()
    assert evidence.plan is not None
    did = evidence.plan.compared
    assert (did.datasets, did.one_side, did.dataset_open) == ([], [], ["R0002", "R0004", "R0006"])


@pytest.mark.parametrize("label", ["CIFAR-100", "CIFAR-100; SVHN"])
def test_an_ablation_without_a_dataset_is_looked_at_where_the_evidence_is(lab: Lab, label: str) -> None:
    """Nobody has to name the dataset of an ablation. What its value is on a dataset that the evidence says nothing
    about is no open question of this evidence."""
    lab.lock(datasets=TWO, **ACCURACY)
    _six(lab, dataset=label)
    ablation = lab.run("without the gate", 1, acc(0, True), dataset=None)
    lab.say(values={"accuracy": [{"name": "acc", "dataset": "CIFAR-100"}]})
    (pair,) = lab.page().pairs
    assert pair.ablation == [ablation]
    evidence = lab.evidence()
    assert evidence.plan is not None and ablation in [run.run_id for run in evidence.runs if run.used]
    assert (evidence.plan.answers[PRE].answer, evidence.plan.answers[PRE].reason) == ("yes", "planned_before_runs")


def test_one_value_is_not_two_planned_metrics_without_a_word(lab: Lab) -> None:
    """``loss`` is planned, and the user said that ``loss`` is the planned ``error``."""
    lab.lock(ablations=[], metrics=[metric("error", "lower"), metric("loss", "lower")])
    _six(lab, lambda seed, ours: {"loss": 0.4 if ours else 0.5})
    lab.say(values={"error": [{"name": "loss"}]})
    assert _asked(lab) == [("name_open", "loss", ["loss"], ["CIFAR-100"])]
    assert [(t.metric, t.open) for t in lab.page().numbers] == [("error", None), ("loss", "name_open")]
    lab.say(values={"loss": [{"name": "loss"}]})
    assert _asked(lab) == [] and [t.open for t in lab.page().numbers] == [None, None]


ONE = [{"name": "CIFAR-100"}]
OPEN = {("cannot_tell", "runs_not_in_plan")}


def _six(lab: Lab, values: Any = acc, **options: Any) -> list[str]:
    arms = [(plan, seed) for plan in ("method", DENSE) for seed in (1, 2, 3)]
    return [lab.run(plan, seed, values(seed, plan == "method"), **options) for plan, seed in arms]


def test_the_results_of_a_dataset_that_left_the_plan_are_not_those_of_the_one_that_remains(lab: Lab) -> None:
    """The user had said that these values are from SVHN. ``memory`` of the same runs is from SVHN too."""
    lab.lock(datasets=TWO, ablations=[], metrics=[metric("acc"), metric("memory", "lower")])

    def values(seed: int, ours: bool) -> Any:
        return {"svhn/acc": 0.9 + seed / 1000, "memory": (4 if ours else 8) + seed / 100}

    runs = _six(lab, values, dataset=None)
    lab.say(values={"acc": [{"name": "svhn/acc", "dataset": "SVHN"}]})
    assert lab.page().got == 6
    lab.lock(IMPORT + HOUR, datasets=ONE)
    page = lab.page()
    assert (page.got, page.wanted, page.questions, page.pairs) == (0, 6, [], [])
    (other,) = page.deviations
    assert (other.kind, other.runs, other.datasets, other.counted) == ("other_dataset", runs, ["SVHN"], False)
    assert all(row.mean is None for table in page.numbers for row in table.rows)
    evidence = lab.evidence("memory", "lower")
    assert _reasons(evidence) == OPEN and evidence.plan is not None and evidence.plan.compared.datasets == []


@pytest.mark.parametrize("before", [TWO, [{"name": "ImageNet"}]])
def test_a_run_that_names_no_dataset_is_asked_about_when_the_plan_had_another_one(lab: Lab, before: Any) -> None:
    lab.lock(datasets=before, ablations=[])
    runs = _six(lab, dataset=None)
    lab.lock(IMPORT + HOUR, datasets=ONE)
    page = lab.page()
    assert page.got == 0 and [(q.kind, q.runs) for q in page.questions] == [("dataset_not_said", runs)]
    assert page.numbers == [] and _reasons(lab.evidence()) == OPEN
    later = lab.run("method", 4, {"acc": 0.9}, dataset=None, start=IMPORT + 2 * HOUR, imported=IMPORT + 4 * HOUR)
    assert _runs(lab)[later][2] == ["CIFAR-100"]  # it started when this was the only one
    items = {rid: {"kind": kind, "name": name} for rid, (kind, name, *_) in _runs(lab).items()}
    lab.say(runs={rid: {**item, "datasets": ["CIFAR-100"]} for rid, item in items.items()})
    assert lab.page().got == 6 and _reasons(lab.evidence()) == {("yes", "planned_before_runs")}


@pytest.mark.parametrize(("by", "dropped"), [("label", True), ("label", False), ("user", True)])
def test_a_value_of_a_run_that_also_used_another_dataset_needs_a_word(lab: Lab, by: str, dropped: bool) -> None:
    """One value, two datasets, one of them not in the plan (or no longer): nobody knows which one it is from."""
    other = "SVHN" if dropped else "ImageNet"
    lab.lock(datasets=TWO if dropped else ONE, ablations=[])
    runs = _six(lab, dataset=f"CIFAR-100; {other}" if by == "label" else None)
    if by == "user":
        items = [{"kind": "method"}] * 3 + [{"kind": "baseline", "name": DENSE}] * 3
        lab.say(runs={r: {**i, "datasets": ["CIFAR-100", "SVHN"]} for r, i in zip(runs, items, strict=True)})
    if dropped:
        lab.lock(IMPORT + HOUR, datasets=ONE)
    page = lab.page()
    assert page.got == 6 and page.pairs == []
    (table,) = page.numbers
    assert (table.open, table.open_runs) == ("dataset_open", runs) and all(row.mean is None for row in table.rows)
    assert [(value.name, value.split) for value in table.open_values] == [("acc", None)]
    evidence = lab.evidence()
    assert _reasons(evidence) == OPEN and evidence.plan is not None and evidence.plan.compared.datasets == []
    lab.say(values={"acc": [{"name": "acc"}, {"name": "acc", "dataset": "CIFAR-100"}]})  # the first says less
    (table,) = lab.page().numbers
    assert table.open is None and table.rows[0].n == 3 and len(lab.page().pairs) == 1
    assert _reasons(lab.evidence()) == {("yes", "planned_before_runs")}


def test_a_value_given_to_two_datasets_does_not_say_where_a_run_was(lab: Lab) -> None:
    lab.lock(datasets=TWO, ablations=[])
    _six(lab, dataset=None)
    lab.say(values={"acc": [{"name": "acc", "dataset": name} for name in ("CIFAR-100", "SVHN")]})
    page = lab.page()
    assert page.got == 0 and [q.kind for q in page.questions] == ["dataset_not_said"] and page.numbers == []


def _two_splits(name: str, other: str) -> Any:
    """The method has the test split, the baseline the validation split."""

    def values(seed: int, ours: bool) -> Any:
        return [{"name": name if ours else other, "value": acc(seed, ours)["acc"], "split": "test" if ours else "val"}]

    return values


@pytest.mark.parametrize(("other", "said"), [("accuracy", None), ("Accuracy", None), ("acc", "acc")])
def test_two_splits_are_a_question_whatever_the_names(lab: Lab, other: str, said: str | None) -> None:
    lab.lock(ablations=[], **ACCURACY)
    _six(lab, _two_splits("accuracy", other))
    if said:  # the word of the user names no split
        lab.say(values={"accuracy": [{"name": said}]})
    page = lab.page()
    both = sorted([(other, "val"), ("accuracy", "test")])
    assert [(q.kind, [(v.name, v.split) for v in q.values]) for q in page.questions] == [("split_open", both)]
    assert page.pairs == [] and page.numbers[0].open == "split_open"
    evidence = lab.evidence("accuracy", split="test")
    assert evidence.e_score == 1 and {r.reason for r in evidence.runs if r.arm == "baseline"} == {"metric_missing"}


@pytest.mark.parametrize("other", ["accuracy", "Accuracy"])
def test_the_split_that_the_user_named_counts_for_every_spelling(lab: Lab, other: str) -> None:
    lab.lock(ablations=[], **ACCURACY)
    runs = _six(lab, _two_splits("accuracy", other))
    lab.say(values={"accuracy": [{"name": "accuracy", "split": "test"}]})
    page = lab.page()
    assert page.questions == [] and page.pairs == []
    assert [(d.kind, d.runs, d.datasets) for d in page.deviations] == [("metric_absent", runs[3:], ["CIFAR-100"])]
    assert lab.evidence("accuracy", split="test").e_score == 1
    # no "no" either: it is the planned metric, on the split that was not meant
    assert _reasons(lab.evidence(other, split="val", baseline=runs[3:])) == {("cannot_tell", "name_open")}


def test_the_named_split_is_found_in_a_run_that_has_both_and_writes_the_name_in_another_way(lab: Lab) -> None:
    lab.lock(ablations=[], **ACCURACY)
    for plan, name in (("method", "accuracy"), (DENSE, "Accuracy")):
        lab.run(plan, 1, [{"name": name, "value": 0.9, "split": split} for split in ("val", "test")])
    assert [q.kind for q in lab.page().questions] == ["split_open"]
    lab.say(values={"accuracy": [{"name": "accuracy", "split": "test"}]})
    page = lab.page()
    assert page.questions == [] and [row.n for row in page.numbers[0].rows] == [1, 1]
    (pair,) = page.pairs
    assert pair.split == "test" and {value.name: value.split for value in pair.renamed.values()} == {"Accuracy": "test"}


def test_two_splits_that_the_user_named_one_by_one_are_one_value(lab: Lab) -> None:
    """One script writes ``val``, the other ``validation``. In one run they stay two values."""
    lab.lock(ablations=[])
    for plan, split in (("method", "val"), (DENSE, "validation")):
        lab.run(plan, 1, [{"name": "acc", "value": 0.9, "split": split}])
    lab.say(values={"acc": [{"name": "acc", "split": split} for split in ("val", "validation")]})
    page = lab.page()
    assert page.questions == [] and [row.n for row in page.numbers[0].rows] == [1, 1]
    lab.run("method", 2, [{"name": "acc", "value": 0.9, "split": split} for split in ("val", "validation")])
    assert [q.kind for q in lab.page().questions] == ["split_open"]


@pytest.mark.parametrize("split", ["val", None])
def test_evidence_names_the_split_of_each_run_that_has_another_one(lab: Lab, split: str | None) -> None:
    lab.lock(ablations=[], **ACCURACY)

    def values(seed: int, ours: bool) -> Any:
        return [{"name": "accuracy", "value": acc(seed, ours)["acc"], "split": "test" if ours else split}]

    runs = _six(lab, values)
    lab.say(values={"accuracy": [{"name": "accuracy", "split": "test"}, {"name": "accuracy", "split": split}]})
    (pair,) = lab.page().pairs
    evidence = lab.evidence(pair.metric, split=pair.split)
    assert (pair.split, evidence.split, evidence.e_score) == ("test", "test", 3)
    assert _reasons(evidence) == {("yes", "planned_before_runs")}
    assert {r.run_id: (r.metric, r.split) for r in evidence.runs if r.metric} == dict.fromkeys(runs[3:], ("accuracy", split))
    assert "other_split" in evidence.notes
    named = {value_text(evidence, run, "en") for run in evidence.runs}
    assert named == {"", f"accuracy ({split or 'no data split named'})"}
    assert split_text(evidence, "en") == "test (not in every run)"
    lab.points.record_evidence(lab.pid, lab.request(pair.metric, split=pair.split))
    for locale in ("en", "zh-CN"):
        text = render_views(lab.points.get(lab.pid), locale)["evidence.md"]
        assert t("points.evidence.note.other_split", locale) in text and split_text(evidence, locale) in text
        assert text.count(t("points.evidence.other_name", locale, value=value_text(evidence, evidence.runs[-1], locale))) == 3


def test_ready_evidence_says_that_it_means_the_value_without_a_split(lab: Lab) -> None:
    """The method names no split, the baseline has two. Without a word about it, recording would ask which one."""
    lab.lock(ablations=[], **ACCURACY)

    def values(seed: int, ours: bool) -> Any:
        return [{"name": "accuracy", "value": acc(seed, ours)["acc"], "split": None if ours else "val"}]

    _six(lab, values)
    lab.say(values={"accuracy": [{"name": "accuracy"}, {"name": "accuracy", "split": "val"}]})
    (pair,) = lab.page().pairs
    assert pair.split == "" and lab.evidence(pair.metric, split=pair.split).e_score == 3


def test_an_ablation_on_another_split_does_not_lift_the_evidence(lab: Lab) -> None:
    lab.lock()

    def values(seed: int, ours: bool) -> Any:
        return [{"name": "acc", "value": acc(seed, ours)["acc"], "split": "test" if seed else "val"}]

    *_, check = lab.all(values)
    evidence = lab.evidence(split="test")
    assert evidence.e_score == 3 and [r.reason for r in evidence.runs if r.run_id == check] == ["metric_missing"]
    assert [pair.ablation for pair in lab.page().pairs] == [[]]


def test_an_empty_column_says_why(lab: Lab) -> None:
    """One run with another name opens the question again; the column stays, without its numbers."""
    lab.lock(ablations=[], metrics=[metric("acc"), metric("time", "lower")])
    _six(lab, lambda seed, ours: {**acc(seed, ours), "time": 2.0 + seed})
    first, second = lab.page().numbers
    assert (first.open, first.rows[0].n, first.by_name) == (second.open, second.rows[0].n, second.by_name) == (None, 3, True)
    lab.run("method", 4, {"CIFAR-100/acc": 0.95, "time": 2.0})
    assert [(t.metric, t.open, t.rows[0].n) for t in lab.page().numbers] == [("acc", "name_open", 0), ("time", None, 4)]


def test_values_with_two_units_give_no_number(lab: Lab) -> None:
    lab.lock(ablations=[])
    _six(lab, lambda seed, ours: [{"name": "acc", "value": 0.93 if ours else 90.2, "unit": "1" if ours else "%"}])
    (table,) = lab.page().numbers
    assert table.open == "unit_mismatch" and all(row.mean is None and not row.looks_percent for row in table.rows)


@pytest.mark.parametrize(("unit", "hint"), [(None, True), ("%", False)])
def test_a_fraction_beside_a_percentage_is_a_hint_only(lab: Lab, unit: str | None, hint: bool) -> None:
    lab.lock(ablations=[])
    _six(lab, lambda seed, ours: [{"name": "acc", "value": 0.93 if ours else 90.2, "unit": unit}])
    (table,) = lab.page().numbers
    assert [row.looks_percent for row in table.rows] == [False, hint]
    assert table.rows[1].difference == pytest.approx(-89.27)  # it changes no number
    assert ("fraction_and_percent" in lab.evidence().notes) is hint


@pytest.mark.parametrize(
    ("ours", "theirs", "expected"),
    [
        (0.932, 90.2, True), (90.2, 0.932, True), (0.05, 8.0, True), (1.0, 98.0, True), (-0.03, -4.1, True),
        (0.93, 0.9, False), (93.0, 90.2, False), (0.5, 12.0, False), (0.9, 900.0, False), (-0.03, 4.1, False),
        (0.0, 90.0, False), (None, 90.0, False),
    ],
)  # fmt: skip
def test_what_looks_like_a_fraction_and_a_percentage(ours: float | None, theirs: float | None, expected: bool) -> None:
    assert fraction_and_percent(ours, theirs) is expected


def test_the_splits_of_one_value_can_be_two_planned_metrics(lab: Lab) -> None:
    lab.lock(metrics=[metric("test accuracy"), metric("val accuracy")])
    lab.all(lambda seed, ours: [{"name": "acc", "value": 0.9 + seed / 1000, "split": split} for split in ("val", "test")])
    lab.say(values={f"{split} accuracy": [{"name": "acc", "split": split}] for split in ("val", "test")})
    assert lab.page().questions == []
    for split in ("val", "test"):
        assert _reasons(lab.evidence("acc", split=split)) == {("yes", "planned_before_runs")}


def test_a_metric_that_has_left_the_plan_is_still_asked_for(lab: Lab) -> None:
    """The user wrote the name of the file into version 2. Whether version 1 meant the same, only the user can say."""
    lab.lock(**ACCURACY)
    lab.all()
    lab.lock(IMPORT + HOUR, metrics=[metric("acc")])
    assert _reasons(lab.evidence()) == {("cannot_tell", "name_open")}
    assert _asked(lab) == [("name_open", "accuracy", ["acc"], ["CIFAR-100"])]
    lab.say(values={"accuracy": [{"name": "acc"}]})
    assert _asked(lab) == [] and _reasons(lab.evidence()) == {("yes", "planned_before_runs")}


def test_several_kinds_of_seed_in_one_run_are_one_result(lab: Lab) -> None:
    lab.lock()
    lab.run("method", None, {"acc": 0.9}, seeds={"python": 0, "numpy": 1, "torch": 2})
    for model in (1, 2):
        lab.run(DENSE, None, {"acc": 0.8 + model / 100}, seeds={"data": 0, "model": model})
    page = lab.page()
    assert [(item.got, item.without_seed) for item in page.items] == [(1, 1), (2, 2), (0, 0)]
    assert [row.n for row in page.numbers[0].rows] == [1, 2]
    lab.run("method", None, {"acc": 0.9}, seeds={"python": 7, "numpy": 7})
    assert (lab.page().items[0].got, lab.page().items[0].without_seed) == (2, 1)


def test_the_numbers_hold_the_spread_over_the_seeds(lab: Lab) -> None:
    lab.lock()
    lab.all()
    assert [row.std for row in lab.page().numbers[0].rows] == [pytest.approx(0.001)] * 2


def test_ready_evidence_stays_on_one_dataset(lab: Lab) -> None:
    lab.lock(datasets=TWO)
    for dataset in ("CIFAR-100", "SVHN"):
        for plan in ("method", DENSE):
            lab.run(plan, 1, {"acc": 0.9}, dataset=dataset)
    expected = [("CIFAR-100", ["R0001"], ["R0002"]), ("SVHN", ["R0003"], ["R0004"])]
    assert [(pair.dataset, pair.method, pair.baseline) for pair in lab.page().pairs] == expected
    lab.say(values={"acc": [{"name": "acc", "dataset": dataset} for dataset in ("CIFAR-100", "SVHN")]})
    assert [(pair.dataset, pair.method, pair.baseline) for pair in lab.page().pairs] == expected


def test_runs_left_out_at_the_first_lock_started_before_it(lab: Lab) -> None:
    early = lab.run("method", 1, {"acc": 0.9}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR)
    lab.lock()
    unknown = lab.run("method", 2, {"acc": 0.9}, start=None)
    lab.say(runs={unknown: {"kind": "none"}})
    assert [(a.run, a.why, a.started, a.at) for a in lab.page().set_aside] == [
        (early, "before_plan", "before", LOCK),
        (unknown, "", "unknown", IMPORT),
    ]


def test_the_runs_for_which_a_later_version_comes_too_late(lab: Lab) -> None:
    """Whatever the runs are, and however exactly their start is known; not those from before the whole plan."""
    imported = lab.run("method", 1, {"acc": 0.9}, start=LOCK - 5 * HOUR, imported=LOCK - HOUR)
    lab.lock(count_earlier_runs=True)
    started = lab.run("method", 2, {"acc": 0.9}, start=LOCK - HOUR)
    runs = [lab.run(plan, 3, {"f1": 0.9}) for plan in ("method", None, "without the gate")]
    runs.append(lab.run("method", 4, {"f1": 0.9}, start=None))
    lab.run("method", 5, {"acc": 0.9}, exit_code=1)
    aside = lab.run("method", 6, {"acc": 0.9})
    lab.say(runs={aside: {"kind": "none"}})
    assert lab.page().started == runs
    assert {imported, started} <= {run.run for run in lab.page().runs}


@pytest.mark.parametrize(
    ("start", "check"),
    [(START, "zoned"), ("2027-01-01T09:12:00", "no_zone"), ("2027-01-02", "date_only")],
)
def test_the_first_start_says_how_it_is_written(lab: Lab, start: Any, check: str) -> None:
    lab.lock()
    rid = lab.run("method", 1, {"acc": 0.9}, start=start)
    time = lab.page().time
    assert time is not None and (time.first_run, time.first_check) == (rid, check)
    runs = lab.ws.state.experiments.runs
    runs[rid] = runs[rid].model_copy(update={"start_check": None})
    assert (time := lab.page().time) is not None and time.first_check is None


def test_a_time_that_cannot_be_right_is_not_shown_as_the_first_start(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"acc": 0.9}, start=12345.6)
    page = lab.page()
    assert page.deviations == [] and page.time is not None
    assert (page.time.state, page.time.first_run, page.time.first_started_at) == ("cannot_tell", None, None)
    assert [(run.run, run.why) for run in page.time.unknown] == [("R0001", "start_impossible")]
    good = lab.run("method", 2, {"acc": 0.9})
    time = lab.page().time
    assert time is not None and (time.first_run, time.first_started_at) == (good, START)
