"""Writing and locking an experiment plan (``orange_core.plans.service``)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.datasets import DatasetService
from orange_core.errors import ConflictError
from orange_core.experiments import ExperimentService
from orange_core.i18n import t
from orange_core.plans import (
    PlanIncomplete,
    PlanInvalid,
    PlanMetricUnknown,
    PlanNotLocked,
    PlanPointArchived,
    PlanReasonRequired,
    PlanRunUnknown,
    PlanService,
    PlanUnchanged,
    PlanVersionNotFound,
    missing,
    norm,
    parse_plan,
)
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.points.service import PointNotFound, PointService
from orange_core.workspace import Workspace

from .example_plan import PLAN, TITLE, add_point, bring_run, lock, plan


@pytest.fixture
def svc(workspace: Workspace) -> PlanService:
    return PlanService(workspace)


@pytest.fixture
def pid(workspace: Workspace) -> str:
    return add_point(workspace)


def _problems(raw: Any) -> dict[str, str]:
    with pytest.raises(PlanInvalid) as caught:
        parse_plan(raw)
    return {e["field"]: e["code"] for e in caught.value.details["errors"]}


# --- what a plan may say --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"colour": "red"}, {"colour": "unknown_field"}),
        ({"baselines": [{"name": "A", "unit": "x"}]}, {"baselines.0.unit": "unknown_field"}),
        ({"datasets": [{"name": 2024}]}, {"datasets.0.name": "not_text"}),
        ({"baselines": [{"name": True}]}, {"baselines.0.name": "not_text"}),
        ({"baselines": ["Dense"]}, {"baselines.0": "not_mapping"}),
        ({"baselines": [{"name": "half of a pair \ud83d"}]}, {"baselines.0.name": "invalid"}),
        ({"metrics": [{"name": "acc", "better": "up"}]}, {"metrics.0.better": "better"}),
        ({"seeds": 0}, {"seeds": "seeds"}),
        ({"seeds": True}, {"seeds": "seeds"}),
        ({"seeds": "three"}, {"seeds": "seeds"}),
        ({"hypothesis": "x" * 4001}, {"hypothesis": "too_long"}),
        ({"metrics": [{"name": f"m{i}"} for i in range(11)]}, {"metrics": "too_many"}),
        ({"baselines": [{"name": "Our Method"}]}, {"baselines.0.name": "reserved"}),
        ({"ablations": [{"name": "本文方法"}]}, {"ablations.0.name": "reserved"}),
        ({"ablations": [{"name": "dense-TRANSFORMER"}]}, {"ablations.0.name": "duplicate"}),
        ({"metrics": [{"name": "F 1"}, {"name": "f_1"}]}, {"metrics.1.name": "duplicate"}),
        ({"datasets": [{"name": "angle 5"}, {"name": "angle -5"}, {"name": "Angle −5"}]}, {"datasets.2.name": "duplicate"}),
    ],
    ids=lambda value: ascii(value)[:60],
)
def test_entries_that_cannot_be_used_are_named(changes: dict[str, Any], expected: dict[str, str]) -> None:
    assert _problems(plan(**changes)) == expected


@pytest.mark.parametrize(
    "names",
    [
        ("CIFAR-100", "cifar 100", "CIFAR_100", "cifar100", "CIFAR - 100", "CIFAR–100", "ＣＩＦＡＲ－１００"),
        ("angle of attack -5", "Angle of Attack  -5", "angle of attack −5"),
        ("T = -10 C", "T=-10C", "T = - 10 C"),
        ("mesh 1-10", "Mesh 1 - 10", "mesh 1_10"),
        ("lr 1e-4", "LR 1E-4", "lr 1e−4"),
        ("攻角 -5°", "攻角-5°"),
        ("稀疏-注意力", "稀疏 注意力"),
        ("x²", "x2"),
    ],
    ids=lambda names: ascii(names[0]),
)
def test_spellings_of_one_name(names: tuple[str, ...]) -> None:
    assert len({norm(name) for name in names}) == 1


@pytest.mark.parametrize(
    "names",
    [
        ("angle of attack -5", "angle of attack 5", "angle of attack +5"),
        ("攻角 -5°", "攻角 5°"),
        ("攻角-5°", "攻角5°"),
        ("T = -10 C", "T = 10 C"),
        ("(-5)", "(5)"),
        ("lr 1e-4", "lr 1e4"),
        ("mesh 1-10", "mesh 11-0", "mesh 110", "mesh 1 -10"),
        ("CIFAR-10", "CIFAR-1 0"),
        ("OH-", "OH"),
        ("C", "C++"),
    ],
    ids=lambda names: ascii(names[0]),
)
def test_names_that_are_not_the_same(names: tuple[str, ...]) -> None:
    assert len({norm(name) for name in names}) == len(names)
    assert parse_plan({"datasets": [{"name": name} for name in names]})


def test_a_dash_is_no_name() -> None:
    assert missing(parse_plan(plan(baselines=[{"name": "-"}], ablations=[{"name": "—"}]))) == [
        "baselines.0.name", "ablations.0.name",
    ]  # fmt: skip


def test_every_problem_and_field_has_a_text() -> None:
    for locale in ("en", "zh-CN"):
        for code in ("unknown_field", "not_text", "too_long", "too_many", "not_mapping", "seeds", "better"):
            assert t(f"plans.problem.{code}", locale, limit=3) != f"plans.problem.{code}"
        for code in ("duplicate", "reserved", "invalid", "not_planned", "not_in_results", "split_not_in_results"):
            assert t(f"plans.problem.{code}", locale) != f"plans.problem.{code}"
        for field in (*PLAN, "card_hypothesis", "method", "budget", "limits", "reason", "name", "note", "better"):
            assert t(f"plans.field.{field}", locale) != f"plans.field.{field}"


# --- what the card says already ---------------------------------------------------------------------
def test_an_empty_card_fills_in_only_the_seeds(svc: PlanService, pid: str) -> None:
    view = svc.view(pid)
    assert view.draft is None and view.current is None and view.versions == []
    assert view.prefill == parse_plan({"seeds": 3}) and view.prefill_from == view.prefill_cut == []
    assert view.missing == ["hypothesis", "metrics", "baselines", "datasets", "success", "stop"]


def test_a_full_card_is_copied_and_metric_and_baseline_stay_open(
    svc: PlanService, workspace: Workspace, pid: str
) -> None:
    long_text = "A corpus that somebody described in far too many words " * 4
    PointService(workspace).update_fields(
        pid,
        {
            "hypothesis": "Sparse is as good.",
            "method": "Top-k keys.",
            "validation": {
                "mve_plan": "Train on one dataset.",
                "upgrade_experiment": "Train on all.",
                "success_threshold": "Within 0.5 points.",
                "kill_criteria": "More than 2 points below.",
            },
            "resources": {
                "compute": "1 GPU",
                "est_cost_cny": 200,
                "datasets": ["CIFAR-100", "cifar 100", long_text],
            },
        },
    )
    view = svc.view(pid)
    filled = view.prefill
    assert filled is not None and filled.metrics == [] and filled.baselines == []
    assert filled.hypothesis == "Sparse is as good." and filled.steps == "Train on one dataset."
    assert filled.success == "Within 0.5 points." and filled.stop == "More than 2 points below."
    assert [d.name for d in filled.datasets] == ["CIFAR-100", ""]
    assert filled.datasets[1].note == long_text.strip()
    assert filled.budget.startswith("1 GPU\n") and "200" in filled.budget
    assert set(view.prefill_from) == {"hypothesis", "datasets", "success", "stop", "steps", "budget"}
    assert view.missing == ["metrics", "baselines", "datasets.1.name"]
    assert view.card.hypothesis == "Sparse is as good." and view.card.method == "Top-k keys."
    assert view.card.upgrade_experiment == "Train on all." and view.prefill_cut == []
    # nothing of it was written: reading is no draft
    assert svc.get(pid).draft_seq == 0


def test_what_does_not_fit_from_the_card_is_named(svc: PlanService, workspace: Workspace, pid: str) -> None:
    card = {
        "hypothesis": "h" * 4000,
        "validation": {"upgrade_experiment": "u" * 8001, "success_threshold": "s" * 2001},
        "resources": {"compute": "c" * 1200, "est_cost_cny": 300, "datasets": [f"Data {i}" for i in range(25)]},
    }
    PointService(workspace).update_fields(pid, card)
    view = svc.view(pid)
    assert view.prefill is not None and view.prefill.steps == "u" * 8000
    assert set(view.prefill_cut) == {"steps", "success", "budget", "datasets"}
    assert "\nabout 300 CNY" in view.prefill.budget or "\n约 300 元" in view.prefill.budget
    PointService(workspace).update_fields(pid, {"resources": {"datasets": ["d" * 501]}})
    assert "datasets" in svc.view(pid).prefill_cut


def test_names_used_elsewhere_are_suggested(svc: PlanService, workspace: Workspace, pid: str) -> None:
    lock(workspace, pid)
    other = add_point(workspace, "Another idea")
    suggest = svc.view(other).suggest
    assert {(m.name, m.better) for m in suggest.metrics} == {("peak memory", "lower"), ("accuracy", "higher")}
    assert suggest.baselines == ["Dense transformer"]
    assert svc.view(pid).suggest.baselines == []


def test_suggestions_come_from_results_evidence_and_datasets(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    runs = [bring_run(workspace, tmp_path / name, pid) for name in ("method", "baseline")]
    lock(workspace, pid, plan(metrics=[{"name": "loss", "better": "higher"}]))
    lock(workspace, pid, plan(metrics=[{"name": "Loss", "better": "lower"}]), reason="the wrong way round")
    data = workspace.root / "data" / "raw" / "wing"
    data.mkdir(parents=True)
    (data / "a.csv").write_text("1\n", encoding="utf-8")
    DatasetService(workspace).register("data/raw/wing", {"name": "Wing tunnel 2026"})

    def directions() -> dict[str, str | None]:
        return {m.name: m.better for m in svc.view(pid).suggest.metrics}

    assert directions() == {"loss": "lower", "acc": None}  # the last direction; results say nothing about it
    assert svc.view(pid).suggest.datasets == ["Wing tunnel 2026"]
    arms = EvidenceRequest(metric="acc", better="higher", method=runs[:1], baseline=runs[1:])
    PointService(workspace).record_evidence(pid, arms)
    assert directions() == {"loss": "lower", "acc": "higher"}


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_a_ledger_that_cannot_be_read_does_not_hide_the_plan(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    bring_run(workspace, tmp_path / "a", pid)
    lock(workspace, pid)
    ledger = ExperimentService(workspace).ledger_path
    ledger.chmod(0)
    try:
        view = svc.view(pid)
    finally:
        ledger.chmod(0o644)
    assert view.current is not None and [m.name for m in view.suggest.metrics] == ["peak memory", "accuracy"]


# --- the draft ----------------------------------------------------------------------------------------
def test_an_incomplete_draft_is_saved_and_cannot_be_locked(
    svc: PlanService, workspace: Workspace, pid: str
) -> None:
    revision = PointService(workspace).get(pid).revision
    saved = svc.save_draft(pid, {"metrics": [{"name": "accuracy"}], "baselines": [{"note": "the old one"}]}, draft_seq=0)
    assert saved.draft is not None and saved.draft_seq > 0
    assert PointService(workspace).get(pid).revision == revision
    with pytest.raises(PlanIncomplete) as caught:
        svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0)
    assert caught.value.details["missing"] == [
        "hypothesis", "metrics.0.better", "baselines.0.name", "datasets", "seeds", "success", "stop",
    ]  # fmt: skip
    assert svc.view(pid).missing == caught.value.details["missing"]
    assert svc.get(pid) == saved


def test_two_windows_edit_the_draft(svc: PlanService, workspace: Workspace, pid: str) -> None:
    first = svc.save_draft(pid, plan(seeds=4), draft_seq=0)
    with pytest.raises(ConflictError):
        svc.save_draft(pid, plan(seeds=5), draft_seq=0)
    last = workspace.events.read_all()[-1].seq
    assert svc.save_draft(pid, plan(seeds=4), draft_seq=0) == first  # the same text: no conflict, nothing new
    assert workspace.events.read_all()[-1].seq == last
    assert svc.save_draft(pid, None, draft_seq=first.draft_seq).draft is None


def test_a_draft_that_says_what_is_locked_is_none(svc: PlanService, workspace: Workspace, pid: str) -> None:
    locked = lock(workspace, pid)
    assert svc.save_draft(pid, PLAN, draft_seq=locked.draft_seq) == locked
    # going back to the locked text removes the draft: it could not be locked
    draft = svc.save_draft(pid, plan(seeds=8), draft_seq=locked.draft_seq)
    assert draft.draft is not None
    assert svc.save_draft(pid, PLAN, draft_seq=draft.draft_seq).draft is None


def test_a_window_from_before_the_lock_cannot_save_another_draft(
    svc: PlanService, workspace: Workspace, pid: str
) -> None:
    saved = svc.save_draft(pid, PLAN, draft_seq=0)
    locked = svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0)
    assert svc.save_draft(pid, PLAN, draft_seq=saved.draft_seq) == locked  # a late save of the locked text
    with pytest.raises(ConflictError):
        svc.save_draft(pid, plan(seeds=4), draft_seq=saved.draft_seq)
    assert svc.save_draft(pid, plan(seeds=4), draft_seq=locked.draft_seq).draft is not None


# --- locking -----------------------------------------------------------------------------------------------
def test_locking_fixes_date_text_and_experiment(svc: PlanService, workspace: Workspace, pid: str) -> None:
    moment = datetime(2027, 1, 1, 9, 12, 39, 250_000, tzinfo=UTC)
    saved = svc.save_draft(pid, PLAN, draft_seq=0)
    with frozen_clock(moment):
        locked = svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0)
    version = locked.locked
    assert version is not None and version.version == 1 and locked.draft is None
    # a run that started within this second is not taken for one after the lock
    assert version.locked_at == datetime(2027, 1, 1, 9, 12, 40, tzinfo=UTC)
    experiment = workspace.state.experiments.experiments[version.experiment_id]
    assert experiment.title == TITLE and experiment.point_id == pid and experiment.dir == version.dir
    view = svc.view(pid)
    assert view.current is not None and view.current.plan == parse_plan(PLAN) and view.missing == []
    assert view.current.path == f"{version.dir}/contract.yaml" and view.current.sha256 == version.sha256


def test_a_change_needs_a_reason_and_a_difference(svc: PlanService, workspace: Workspace, pid: str) -> None:
    first = lock(workspace, pid)
    with pytest.raises(PlanUnchanged):
        lock(workspace, pid, plan(metrics=PLAN["metrics"][::-1]), reason="order")
    with pytest.raises(PlanReasonRequired):
        lock(workspace, pid, plan(seeds=5), reason="  ")
    with pytest.raises(PlanInvalid):
        lock(workspace, pid, plan(seeds=5), reason="x" * 1001)
    assert svc.get(pid) == first
    lock(workspace, pid, plan(seeds=5, limits="One dataset only."), reason="a reviewer asked")
    view = svc.view(pid)
    assert [(v.version, v.reason, v.changed) for v in view.versions] == [
        (1, "", []),
        (2, "a reviewer asked", ["seeds", "limits"]),
    ]
    assert view.current is not None and view.current.version == 2 and view.current.plan.seeds == 5
    old = svc.view(pid, version=1).current
    assert old is not None and old.plan.seeds == 3 and old.path.endswith("/contract-v1.yaml")
    assert svc.get(pid).versions[1].dir == first.versions[0].dir
    with pytest.raises(PlanVersionNotFound):
        svc.view(pid, version=3)


def test_a_changed_card_is_reported_and_can_be_locked(svc: PlanService, workspace: Workspace, pid: str) -> None:
    PointService(workspace).update_fields(pid, {"hypothesis": "As good.", "method": "Top-k keys."})
    lock(workspace, pid)
    assert svc.view(pid).claim_differs is False
    PointService(workspace).update_fields(pid, {"method": "Now with a learned k."})
    assert svc.view(pid).claim_differs is True
    lock(workspace, pid, PLAN, reason="the method changed")
    view = svc.view(pid)
    assert view.claim_differs is False and view.versions[1].changed == ["method"]
    PointService(workspace).update_fields(pid, {"hypothesis": "Two points worse."})
    assert svc.view(pid).claim_differs is True
    # the plan's own hypothesis is the same in both files; what changed is the text of the card beside it
    lock(workspace, pid, PLAN, reason="the card changed")
    view = svc.view(pid)
    assert view.claim_differs is False and view.versions[2].changed == ["card_hypothesis"]
    # card and plan now say the same: one change, not two
    lock(workspace, pid, plan(hypothesis="Two points worse."), reason="taken from the card")
    assert svc.view(pid).versions[3].changed == ["hypothesis"]


def test_completing_the_card_is_no_other_claim(svc: PlanService, workspace: Workspace, pid: str) -> None:
    cards = PointService(workspace)
    lock(workspace, pid)
    cards.update_fields(pid, {"hypothesis": PLAN["hypothesis"]})
    assert svc.view(pid).claim_differs is False
    with pytest.raises(PlanUnchanged):
        lock(workspace, pid, reason="the card is complete now")
    cards.update_fields(pid, {"method": "Top-k keys."})
    assert svc.view(pid).claim_differs is False
    # but the plan had a hypothesis, so another one on the card is another one
    cards.update_fields(pid, {"hypothesis": "Sparse is worse."})
    assert svc.view(pid).claim_differs is True
    # a card that is corrected to what the plan says is none
    lock(workspace, pid, reason="the card changed")
    cards.update_fields(pid, {"hypothesis": PLAN["hypothesis"]})
    assert svc.view(pid).claim_differs is False


def test_a_clock_that_was_set_back_is_reported(svc: PlanService, workspace: Workspace, pid: str) -> None:
    for version, day in ((1, 10), (2, 5), (3, 6), (4, 11)):
        with frozen_clock(datetime(2027, 1, day, tzinfo=UTC)):
            lock(workspace, pid, plan(seeds=version), reason="more seeds")
    assert [v.clock_back for v in svc.view(pid).versions] == [False, True, True, False]


def test_a_repeated_request_locks_once(svc: PlanService, workspace: Workspace, pid: str) -> None:
    saved = svc.save_draft(pid, PLAN, draft_seq=0)
    first = svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0)
    last = workspace.events.read_all()[-1].seq
    assert svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0) == first
    assert svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0, plan=PLAN) == first
    for other in ({"plan": plan(seeds=5)}, {"reason": "other"}, {"count_earlier_runs": True}):
        with pytest.raises(ConflictError):
            svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=0, **other)
    assert workspace.events.read_all()[-1].seq == last
    assert len(workspace.state.experiments.experiments) == 1


def test_locking_needs_both_numbers(svc: PlanService, workspace: Workspace, pid: str) -> None:
    saved = svc.save_draft(pid, PLAN, draft_seq=0)
    with pytest.raises(ConflictError):
        svc.lock(pid, draft_seq=0, plan_seq=0)
    with pytest.raises(ConflictError):
        svc.lock(pid, draft_seq=saved.draft_seq, plan_seq=99)
    assert svc.get(pid).versions == ()


def test_answering_a_question_does_not_disturb_the_draft(
    svc: PlanService, workspace: Workspace, pid: str
) -> None:
    locked = lock(workspace, pid)
    draft = svc.save_draft(pid, plan(seeds=5), draft_seq=locked.draft_seq)
    assert draft.plan_seq == locked.plan_seq
    answered = svc.match(pid, plan_seq=locked.plan_seq, values={"accuracy": "not_measured"})
    assert answered.plan_seq > locked.plan_seq and answered.draft_seq == draft.draft_seq
    svc.save_draft(pid, plan(seeds=6), draft_seq=draft.draft_seq)


# --- which experiment ------------------------------------------------------------------------------------
def test_the_only_experiment_of_the_point_is_used(workspace: Workspace, pid: str, tmp_path: Path) -> None:
    bring_run(workspace, tmp_path / "a", pid, title="Sweep")
    version = lock(workspace, pid).locked
    assert version is not None and version.experiment_id == "E0001" and version.dir == "experiments/E0001-sweep"


def test_with_two_experiments_a_new_one_is_made(workspace: Workspace, pid: str, tmp_path: Path) -> None:
    bring_run(workspace, tmp_path / "a", pid, title="Sweep")
    bring_run(workspace, tmp_path / "b", pid, title="Second sweep")
    version = lock(workspace, pid).locked
    assert version is not None and version.experiment_id == "E0003"


@pytest.mark.parametrize("name", ["contract.yaml", "contract-v1.yaml"])
def test_an_experiment_with_a_contract_of_its_own_is_left_alone(
    workspace: Workspace, pid: str, tmp_path: Path, name: str
) -> None:
    bring_run(workspace, tmp_path / "a", pid, title="Sweep")
    mine = workspace.root / "experiments" / "E0001-sweep" / name
    mine.write_text("mine: true\n", encoding="utf-8")
    version = lock(workspace, pid).locked
    assert version is not None and version.experiment_id == "E0002"


# --- runs that are there already ----------------------------------------------------------------------------
def test_earlier_runs_are_left_out_unless_the_user_counts_them(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    first = bring_run(workspace, tmp_path / "a", pid, title="Sweep")
    void = bring_run(workspace, tmp_path / "b", None, experiment_id="E0001")  # its experiment says whose it is
    bring_run(workspace, tmp_path / "c", None, title="Of no point")
    assert svc.view(pid).earlier_runs == [first, void]
    ExperimentService(workspace).mark_run(void, "void", reason="wrong data")
    assert svc.view(pid).earlier_runs == [first]
    commits: list[list[str]] = []
    workspace.subscribe(lambda events: commits.append([e.type for e in events]))
    locked = lock(workspace, pid)
    assert {k: (v.kind, v.why) for k, v in locked.runs.items()} == {first: ("none", "before_plan")}
    # one commit: a crash in between would count the earlier runs
    assert commits == [["plan.locked", "plan.matched"]]
    assert svc.view(pid).earlier_runs == []

    # a later version leaves nothing out by itself
    later = bring_run(workspace, tmp_path / "d", pid, experiment_id="E0001")
    assert later not in lock(workspace, pid, plan(seeds=5), reason="more seeds").runs


def test_earlier_runs_can_be_counted(workspace: Workspace, pid: str, tmp_path: Path) -> None:
    bring_run(workspace, tmp_path / "a", pid)
    assert lock(workspace, pid, count_earlier_runs=True).runs == {}


# --- what the user says ---------------------------------------------------------------------------------------
def test_answers_are_stored_as_the_plan_spells_them(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    locked = lock(workspace, pid)
    rid = bring_run(workspace, tmp_path / "a", pid, experiment_id="E0001")
    said = svc.match(
        pid,
        plan_seq=locked.plan_seq,
        runs={"r1": {"kind": "baseline", "name": "dense-transformer", "datasets": ["cifar 100"]}},
        values={"Accuracy": [{"name": "acc"}]},
    )
    assert rid == "R0001"
    assert said.runs[rid].name == "Dense transformer" and said.runs[rid].datasets == ["CIFAR-100"]
    values = said.said_values("ACCURACY")
    assert values is not None and values.values[0].name == "acc" and "accuracy" in said.values
    assert len(said.versions) == 1

    last = workspace.events.read_all()[-1].seq
    assert svc.match(pid, plan_seq=said.plan_seq, values={"accuracy": [{"name": "acc"}]}) == said
    repeated = {"runs": {rid: {"kind": "baseline", "name": "Dense transformer", "datasets": ["CIFAR-100"]}}}
    repeated["values"] = {"accuracy": [{"name": "acc"}]}
    assert svc.match(pid, plan_seq=locked.plan_seq, **repeated) == said  # the lost answer of the first request
    assert workspace.events.read_all()[-1].seq == last
    with pytest.raises(ConflictError):
        svc.match(pid, plan_seq=locked.plan_seq, runs={rid: {"kind": "method"}})

    forgotten = svc.match(pid, plan_seq=said.plan_seq, runs={rid: None}, values={"accuracy": None})
    assert forgotten.runs == {} and forgotten.values == {}


def test_answers_that_fit_nothing_are_refused(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    with pytest.raises(PlanNotLocked):
        svc.match(pid, plan_seq=0, values={"accuracy": "not_measured"})
    rid = bring_run(workspace, tmp_path / "a", pid)
    other = bring_run(workspace, tmp_path / "b", add_point(workspace, "Another idea"))
    seq = lock(workspace, pid).plan_seq

    def code(**said: Any) -> tuple[str, str]:
        with pytest.raises(PlanInvalid) as caught:
            svc.match(pid, plan_seq=seq, **said)
        error = caught.value.details["errors"][0]
        return error["field"], error["code"]

    for unknown in (other, "R0099"):
        with pytest.raises(PlanRunUnknown) as caught:
            svc.match(pid, plan_seq=seq, runs={unknown: {"kind": "method"}})
        assert caught.value.details["runs"] == [unknown]
    with pytest.raises(PlanMetricUnknown):
        svc.match(pid, plan_seq=seq, values={"F1": "not_measured"})
    assert code(runs={rid: {"kind": "baseline", "name": "ResNet"}}) == (f"runs.{rid}.name", "not_planned")
    assert code(runs={rid: {"kind": "method", "datasets": ["MNIST"]}}) == (f"runs.{rid}.datasets", "not_planned")
    assert code(runs={rid: {"kind": "method", "at": "2020-01-01"}}) == (f"runs.{rid}.at", "unknown_field")
    assert code(values={"accuracy": [{"name": "f1"}]}) == ("values.accuracy.0.name", "not_in_results")
    wrong_split = {"name": "acc", "split": "tset"}
    assert code(values={"accuracy": [wrong_split]}) == ("values.accuracy.0.split", "split_not_in_results")
    assert code(values={"accuracy": []}) == ("values.accuracy", "invalid")
    assert svc.get(pid).plan_seq == seq


def test_what_was_said_may_be_sent_again_when_its_run_is_void(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    """An answer for one dataset is sent with those for the others, which may be about a run that is void by now."""
    lock(workspace, pid, plan(datasets=[{"name": "toy"}, {"name": "SVHN"}]))
    rid = bring_run(workspace, tmp_path / "a", pid)
    old = {"name": "acc", "split": None, "dataset": "toy"}
    seq = svc.match(pid, plan_seq=svc.get(pid).plan_seq, values={"accuracy": [old]}).plan_seq
    ExperimentService(workspace).mark_run(rid, "void", reason="wrong")
    for other in ({**old, "dataset": "SVHN"}, {**old, "name": "top1"}):  # new, and in no result
        with pytest.raises(PlanInvalid):
            svc.match(pid, plan_seq=seq, values={"accuracy": [old, other]})
    with pytest.raises(PlanInvalid):
        svc.match(pid, plan_seq=seq, values={"peak memory": [old]})
    bring_run(workspace, tmp_path / "b", pid)
    said = svc.match(pid, plan_seq=seq, values={"accuracy": [old, {**old, "dataset": "SVHN"}]})
    assert (kept := said.said_values("accuracy")) is not None and len(kept.values) == 2


@pytest.mark.parametrize("now", [None, "not_measured", [{"name": "acc", "split": None, "dataset": "CIFAR-100"}]])
def test_an_answer_can_be_changed_after_the_plan_spells_the_name_in_another_way(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path, now: Any
) -> None:
    locked = lock(workspace, pid)
    rid = bring_run(workspace, tmp_path / "a", pid, experiment_id="E0001")
    baseline = {"kind": "baseline", "name": "Dense transformer"}
    first = [{"name": "acc"}]
    svc.match(pid, plan_seq=locked.plan_seq, runs={rid: baseline}, values={"accuracy": first})
    respelled = plan(metrics=[{"name": "Accuracy", "better": "higher"}], baselines=[{"name": "dense-transformer"}])
    seq = lock(workspace, pid, respelled, reason="spelling").plan_seq
    assert svc.match(pid, plan_seq=seq, values={"Accuracy": first}).plan_seq == seq  # that is what was said
    said = svc.match(pid, plan_seq=seq, values={"Accuracy": now})
    assert {name: v.model_dump(mode="json")["values"] for name, v in said.values.items()} == ({"Accuracy": now} if now else {})
    assert svc.match(pid, plan_seq=said.plan_seq, runs={rid: None}).runs == {}


def test_the_metric_of_an_earlier_version_can_still_be_explained(
    svc: PlanService, workspace: Workspace, pid: str, tmp_path: Path
) -> None:
    lock(workspace, pid)
    bring_run(workspace, tmp_path / "a", pid, experiment_id="E0001")
    locked = lock(workspace, pid, plan(metrics=[{"name": "F1", "better": "higher"}]), reason="classes are uneven")
    said = svc.match(pid, plan_seq=locked.plan_seq, values={"accuracy": [{"name": "acc"}]})
    assert said.said_values("accuracy") is not None and said.said_values("F1") is None


def test_the_verdict_is_the_users_and_keeps_its_version(svc: PlanService, workspace: Workspace, pid: str) -> None:
    with pytest.raises(PlanNotLocked):
        svc.judge(pid, "reached")
    lock(workspace, pid)
    with frozen_clock(datetime(2027, 2, 1, tzinfo=UTC) + timedelta(hours=1)):
        said = svc.judge(pid, "not_reached", note=" 0.6 points below ")
    assert said.verdict is not None
    assert (said.verdict.version, said.verdict.verdict, said.verdict.note) == (1, "not_reached", "0.6 points below")
    last = workspace.events.read_all()[-1].seq
    svc.judge(pid, "not_reached", note="0.6 points below")
    assert workspace.events.read_all()[-1].seq == last
    lock(workspace, pid, plan(seeds=5), reason="more seeds")
    assert svc.view(pid).verdict == said.verdict
    again = svc.judge(pid, "not_reached", note="0.6 points below").verdict
    assert again is not None and again.version == 2  # the same words about another version are a new verdict
    assert svc.judge(pid, None).verdict is None
    last = workspace.events.read_all()[-1].seq
    for field, arguments in (("verdict", {"verdict": "maybe"}), ("note", {"verdict": "reached", "note": "x" * 2001})):
        with pytest.raises(PlanInvalid) as caught:
            svc.judge(pid, **arguments)
        assert [e["field"] for e in caught.value.details["errors"]] == [field]
    assert workspace.events.read_all()[-1].seq == last


def test_an_archived_point_keeps_its_plan_and_takes_no_changes(
    svc: PlanService, workspace: Workspace, pid: str
) -> None:
    locked = lock(workspace, pid)
    assert svc.view(pid).archived is False
    PointService(workspace).archive(pid)
    assert svc.view(pid).archived and svc.view(pid).current is not None and svc.export(pid)[1]
    for write in (
        lambda: svc.save_draft(pid, plan(seeds=5), draft_seq=locked.draft_seq),
        lambda: lock(workspace, pid, plan(seeds=5), reason="x"),
        lambda: svc.match(pid, plan_seq=locked.plan_seq, values={"accuracy": "not_measured"}),
        lambda: svc.judge(pid, "reached"),
    ):
        with pytest.raises(PlanPointArchived):
            write()
    with pytest.raises(PointNotFound):
        svc.view("P0099")
