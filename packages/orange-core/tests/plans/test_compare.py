"""What counts as a result of the plan, what is a question, and what is only different."""

from __future__ import annotations

from typing import Any

import pytest

from .lab import HOUR, IMPORT, LOCK, START, Lab, metric

TWO = [{"name": "CIFAR-100"}, {"name": "SVHN"}]
DENSE = "Dense transformer"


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


def test_two_names_for_one_metric_in_one_run_are_not_averaged(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"acc": 0.9, "top1": 0.5})
    lab.run("method", 2, {"top1": 0.7})
    lab.say(values={"acc": [{"name": "acc"}, {"name": "top1"}]})
    (table,) = lab.page().numbers
    assert (table.rows[0].mean, table.rows[0].n) == (0.7, 1)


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


def test_any_split_is_an_answer_but_no_number(lab: Lab) -> None:
    """The user said that every split of ``acc`` is meant. One number for two splits would be invented."""
    lab.lock()
    for plan in ("method", DENSE):
        lab.run(plan, 1, [{"name": "acc", "value": 0.9, "split": split} for split in ("val", "test")])
    lab.say(values={"acc": [{"name": "acc"}]})
    page = lab.page()
    assert page.questions == []
    assert [(pair.metric, pair.split) for pair in page.pairs] == [("acc", "val"), ("acc", "test")]
    assert page.numbers[0].rows[0].mean is None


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
