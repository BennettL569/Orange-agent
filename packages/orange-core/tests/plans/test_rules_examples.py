"""Every example of the design (section 3.6): real folders, real imports, the real ledger and evidence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from orange_core.points.service import PointService

from .lab import HOUR, IMPORT, LOCK, PRE, START, SWAP, Lab, metric

ACC, F1 = [metric("acc")], [metric("f1")]


def both(seed: int, ours: bool) -> Any:
    return {"acc": (0.93 if ours else 0.90) + seed / 1000, "f1": (0.8 if ours else 0.7) + seed / 1000}


def cheaper(seed: int, ours: bool) -> Any:
    return {"acc": (0.927 if ours else 0.930) + seed / 1000, "peak memory": (4 if ours else 8) + seed / 100}


def loss(seed: int, ours: bool) -> Any:
    return {"loss": (0.3 if ours else 0.4) - seed / 1000}


def per_dataset(seed: int, ours: bool) -> Any:
    return {"cifar100/acc": (0.93 if ours else 0.9) + seed / 1000, "svhn/acc": (0.9 if ours else 0.8) + seed / 1000}


def splits(seed: int, ours: bool) -> Any:
    return [{"name": "acc", "value": (0.93 if ours else 0.9) + seed / 1000, "split": s} for s in ("val", "test")]


def local(hours: int) -> str:
    return (LOCK + hours * HOUR).strftime("%Y-%m-%dT%H:%M:%S")


Case = Callable[[Lab], Any]


def planned(*args: Any, values: Any = None, lock: dict[str, Any] | None = None, **run: Any) -> Case:
    """Lock, bring every result, then look at evidence with ``args``."""

    def case(lab: Lab) -> Any:
        lab.lock(**(lock or {}))
        lab.all(**({"values": values} if values else {}), **run)
        return lab.evidence(*args) if args else None

    return case


def b(lab: Lab) -> None:
    lab.lock()
    lab.run("method", 1, {"acc": 0.93})


def d2(lab: Lab) -> Any:
    planned(lock={"metrics": [metric("accuracy")]})(lab)
    lab.say(values={"accuracy": [{"name": "acc"}]})
    return lab.evidence()


def e(lab: Lab) -> Any:
    planned(values=loss, lock={"metrics": [metric("accuracy")]})(lab)
    lab.say(values={"accuracy": "not_measured"})
    return lab.evidence("loss", "lower")


def swapped(name: str, at: Any) -> Case:
    def case(lab: Lab) -> Any:
        lab.lock()
        if at < START:
            lab.lock(at, metrics=F1)
        lab.all(both)
        if at > START:
            lab.lock(at, metrics=F1)
        return lab.evidence(name)

    return case


def late(count: bool) -> Case:
    def case(lab: Lab) -> Any:
        ids = lab.all(imported=LOCK - HOUR, start=LOCK - 5 * HOUR)
        lab.lock(count_earlier_runs=count)
        return lab.evidence(method=ids[:3], baseline=ids[3:6], ablation=ids[6:])

    return case


def pilot(lab: Lab) -> Any:
    first = lab.run("method", 9, {"acc": 0.95}, start=LOCK - 48 * HOUR, imported=LOCK - HOUR)
    lab.lock(count_earlier_runs=True)
    ids = lab.all()
    assert first == "R0001"
    return lab.evidence(method=ids[:3])


def local_with_z(lab: Lab) -> Any:
    """Started and imported on one afternoon in UTC+8; the script wrote the local time with a Z."""
    lab.lock()
    lab.all(start=LOCK + 10 * HOUR, imported=LOCK + 4 * HOUR)
    return lab.evidence()


def void_and_again(lab: Lab) -> Any:
    rid = lab.run("method", 1, {"acc": 0.93}, start=None, imported=LOCK - 2 * HOUR)
    lab.experiments.mark_run(rid, "void", reason="wrong title")
    lab.lock()
    lab.bring(lab.folders[rid])


def no_randomness(lab: Lab) -> Any:
    lab.lock(seeds="none", ablations=[])
    lab.run("method", None, {"acc": 0.93})
    lab.run("Dense transformer", None, {"acc": 0.90})
    return lab.evidence()


TWO = {"datasets": [{"name": "CIFAR-100"}, {"name": "SVHN"}], "ablations": []}


def said_once(lab: Lab) -> Any:
    planned(values=per_dataset, lock=TWO, dataset=None)(lab)
    of = {"cifar100/acc": "CIFAR-100", "svhn/acc": "SVHN"}
    lab.say(values={"acc": [{"name": name, "dataset": dataset} for name, dataset in of.items()]})
    return lab.evidence("cifar100/acc")


def said_test(split: str) -> Case:
    def case(lab: Lab) -> Any:
        planned(values=splits)(lab)
        lab.say(values={"acc": [{"name": "acc", "split": "test"}]})
        return lab.evidence("acc", "higher", split)

    return case


def other_card(lab: Lab) -> Any:
    planned()(lab)
    PointService(lab.ws).update_fields(lab.pid, {"hypothesis": "H2"})
    return lab.evidence()


def grown(lab: Lab) -> Any:
    planned()(lab)
    more = [{"name": "Dense transformer"}, {"name": "Linear attention"}]
    lab.lock(IMPORT + HOUR, seeds=5, baselines=more, hypothesis="H1, in other words")
    return lab.evidence()


def one_unsaid(lab: Lab) -> Any:
    planned()(lab)
    lab.run(None, 4, {"acc": 0.9}, dataset=None)
    return lab.evidence()


MEM = {"metrics": [metric("acc"), metric("peak memory", "lower")]}
OK, NO, OPEN = ("yes", "yes"), ("no", "no"), ("cannot_tell", "cannot_tell")
#: case, results in, deviations, questions, state of the times, E, answers, reason
CASES: dict[str, tuple[Case, str, list[str], list[str], str | None, int | None, Any, str]] = {
    "A as planned": (planned("acc"), "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "B first week": (b, "1/7", [], [], "fit", None, None, ""),
    "C cheaper": (planned("peak memory", "lower", values=cheaper, lock=MEM), "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "C2 as good": (planned("acc", values=cheaper, lock=MEM), "7/7", [], [], "fit", 0, OK, "planned_before_runs"),
    "D name open": (planned("acc", lock={"metrics": [metric("accuracy")]}), "7/7", [], ["name_open"], "fit", 4, OPEN, "name_open"),
    "D2 name said": (d2, "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "E not measured": (e, "7/7", ["not_measured"], [], "fit", 4, NO, "metric_not_in_plan"),
    "F other metric": (planned("f1", values=both), "7/7", [], [], "fit", 4, NO, "metric_not_in_plan"),
    "G swapped after": (swapped("f1", IMPORT + HOUR), "7/7", ["changed_after_start"], [], "fit", 4, NO, "metric_not_in_plan"),
    "G2 the first metric": (swapped("acc", IMPORT + HOUR), "7/7", ["changed_after_start"], [], "fit", 4, OK, "planned_before_runs"),
    "G3 swapped before": (swapped("f1", LOCK + 8 * HOUR), "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "G4 the dropped metric": (swapped("acc", LOCK + 8 * HOUR), "7/7", [], [], "fit", 4, NO, "other_version"),
    "H locked after the runs": (late(True), "7/7", ["started_before_lock"], [], "no_fit", 4, ("no", "cannot_tell"), "locked_after_runs"),
    "H2 left out": (late(False), "0/7", [], [], None, 4, OPEN, "runs_not_in_plan"),
    "I pilot": (pilot, "7/7", ["started_before_lock"], [], "no_fit", 4, OK, "planned_before_runs"),
    "J other dataset": (planned("acc", dataset="ImageNet"), "0/7", ["other_dataset"], [], None, 4, OPEN, "runs_not_in_plan"),
    "K no zone, 3 h": (planned("acc", start=local(3)), "7/7", [], [], "cannot_tell", 4, OPEN, "start_unknown"),
    "K2 no zone, 40 h": (planned("acc", start=local(40)), "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "L false Z": (local_with_z, "7/7", [], [], "cannot_tell", 4, OPEN, "start_unknown"),
    "L2 no start time": (planned("acc", start=None), "7/7", [], [], "cannot_tell", 4, OPEN, "start_unknown"),
    "M void, again": (void_and_again, "1/7", ["started_before_lock"], [], "no_fit", None, None, ""),
    "N no randomness": (no_randomness, "2/2", [], [], "fit", 2, OK, "planned_before_runs"),
    "O two in one run": (planned(lock=TWO, dataset="CIFAR-100、SVHN"), "12/12", [], ["run_not_said"], "fit", None, None, ""),
    "P nothing said": (planned(values=per_dataset, lock=TWO, dataset=None), "0/12", [], ["run_not_said", "dataset_not_said", "name_open"], None, None, None, ""),
    "P2 said once": (said_once, "12/12", [], ["run_not_said"], "fit", 3, OK, "planned_before_runs"),
    "Q splits": (planned("acc", "higher", "test", values=splits), "7/7", [], ["split_open"], "fit", 4, OPEN, "split_open"),
    "Q2 said test": (said_test("test"), "7/7", [], [], "fit", 4, OK, "planned_before_runs"),
    "Q3 test, used val": (said_test("val"), "7/7", [], [], "fit", 4, OPEN, "split_open"),
    "R other hypothesis": (other_card, "7/7", [], [], "fit", 4, OPEN, "other_hypothesis"),
    "S direction": (planned("acc", lock={"metrics": [metric("acc", "lower")]}), "7/7", [], [], "fit", 4, OPEN, "direction_differs"),
    "T grown": (grown, "7/16", ["changed_after_start"], [], "fit", 4, OK, "planned_before_runs"),
    "U one says nothing": (one_unsaid, "7/7", [], ["run_not_said"], "fit", 4, OK, "planned_before_runs"),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
def test_examples_of_the_design(lab: Lab, name: str) -> None:
    case, results, deviations, questions, times, e_score, answers, reason = CASES[name]
    evidence, page = case(lab), lab.page()
    assert f"{page.got}/{page.wanted}" == results
    assert [d.kind for d in page.deviations] == deviations
    assert [q.kind for q in page.questions] == questions
    assert (page.time.state if page.time else None) == times
    assert bool(page.to_run) == (page.got < page.wanted)
    if evidence is not None:
        assert evidence.e_score == e_score
        found = evidence.plan.answers
        assert (found[PRE].answer, found[SWAP].answer) == answers
        assert found[PRE].reason == found[SWAP].reason == reason
        # the user said yes to everything: that counts only where the plan cannot tell
        assert [evidence.rigor[item] for item in (PRE, SWAP)] == [word != "no" for word in answers]
        assert [found[item].source for item in (PRE, SWAP)] == ["user" if word == "cannot_tell" else "plan" for word in answers]
    else:
        assert e_score is None


def test_details_of_the_examples(lab: Lab) -> None:
    """One lab with a pilot, a run on another dataset and a later version: who is named where."""
    lab.run("method", 9, {"acc": 0.95}, start=LOCK - timedelta(days=2), imported=LOCK - HOUR)
    lab.lock(count_earlier_runs=True)
    lab.all()
    lab.run("Dense transformer", 4, {"acc": 0.9}, dataset="ImageNet, SVHN")
    lab.lock(IMPORT + HOUR, seeds=5, steps="only a note")
    page = lab.page()
    other, early, changed = page.deviations
    assert (other.runs, other.datasets, other.counted) == (["R0009"], ["ImageNet", "SVHN"], False)
    assert early.runs == ["R0001"]
    assert (changed.version, changed.changed, changed.reason) == (2, ["seeds"], "a reason")
    assert changed.runs == [f"R000{n}" for n in range(1, 9)]
    assert page.time is not None and page.time.first_run == "R0001" and page.time.locked_at == LOCK
    assert [(i.kind, i.name, i.dataset, i.got, i.wanted) for i in page.to_run] == [
        ("method", "", "CIFAR-100", 4, 5),
        ("baseline", "Dense transformer", "CIFAR-100", 3, 5),
    ]
