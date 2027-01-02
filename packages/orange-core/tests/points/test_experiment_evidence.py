"""Selecting runs and values for experiment evidence (design §2, tests 9–11 of §11).

Real imports through :class:`ExperimentService` (helper in the style of ``test_run_import.py``);
``collect_evidence`` must refuse or exclude runs exactly as designed and write nothing.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock, utcnow
from orange_core.errors import ConflictError, ReadOnlyWorkspace
from orange_core.events import Actor, NewEvent
from orange_core.experiments import ExperimentService
from orange_core.experiments.ledger import append_entries
from orange_core.experiments.model import LedgerEntry, LedgerSource
from orange_core.plans import PlanService
from orange_core.points.evidence import EvidenceRefused
from orange_core.points.experiment_evidence import EvidenceRequest, collect_evidence
from orange_core.points.model import ExperimentEvidence, ResearchPoint
from orange_core.points.service import (
    EvidenceMetricUnknown,
    EvidenceRunsRefused,
    EvidenceSplitAmbiguous,
    PointService,
)
from orange_core.points.states import PointStatus
from orange_core.shared_types import Conclusion, RigorItem
from orange_core.workspace import Workspace
from pydantic import ValidationError


def acc_line(value: float, seed: int | None = None, **extra: Any) -> dict[str, Any]:
    line: dict[str, Any] = {"name": "acc", "value": value}
    if seed is not None:
        line["seed"] = seed
    line.update(extra)
    return line


def make_source(root: Path, metrics: list[dict[str, Any]], run: dict[str, Any] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if run is not None:
        (root / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (root / "metrics.jsonl").write_text("".join(json.dumps(m) + "\n" for m in metrics), encoding="utf-8")
    (root / "stdout.log").write_text(f"run {root.name}\n", encoding="utf-8")
    return root


def do_import(
    svc: ExperimentService,
    tmp_path: Path,
    name: str,
    *,
    metrics: list[dict[str, Any]],
    final: dict[str, float] | list[dict[str, Any]] | None = None,
    point_id: str | None = "P0001",
    run: dict[str, Any] | None = None,
    experiment_id: str | None = None,
    allow_duplicate: bool = False,
) -> str:
    src = make_source(tmp_path / name, metrics, run=run)
    if final is not None:
        (src / "metrics.json").write_text(json.dumps(final), encoding="utf-8")
    outcome = svc.import_run(
        src, point_id=point_id, experiment_id=experiment_id, allow_duplicate=allow_duplicate
    )
    return outcome.run.id


def good_run(svc: ExperimentService, tmp_path: Path, name: str, value: float, seed: int, **kw: Any) -> str:
    return do_import(svc, tmp_path, name, metrics=[acc_line(value, seed)], run={"exit_code": 0}, **kw)


def request(**over: Any) -> EvidenceRequest:
    base: dict[str, Any] = {"metric": "acc", "better": "higher", "method": ["R0001"], "baseline": ["R0002"]}
    base.update(over)
    return EvidenceRequest(**base)


def reasons_of(evidence: ExperimentEvidence) -> dict[str, str | None]:
    return {run.run_id: run.reason for run in evidence.runs}


@pytest.fixture
def points(workspace: Workspace) -> PointService:
    return PointService(workspace)


@pytest.fixture
def point(points: PointService) -> ResearchPoint:
    return points.add_user_point("does sparse attention beat the baseline?", hypothesis="H")


@pytest.fixture
def svc(workspace: Workspace) -> ExperimentService:
    return ExperimentService(workspace)


# --- 9. refusals --------------------------------------------------------------------------------


def test_refused_not_found(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R9999", "garbage"], baseline=["R0001"]))
    assert exc.value.code == "point.evidence_runs_refused"
    assert exc.value.details["point_id"] == point.id
    assert exc.value.details["runs"] == [
        {"run": "R9999", "reason": "not_found"},
        {"run": "garbage", "reason": "not_found"},
    ]


def test_refused_other_point(
    svc: ExperimentService, points: PointService, point: ResearchPoint, tmp_path: Path
) -> None:
    other = points.add_user_point("another idea")
    good_run(svc, tmp_path, "other", 0.9, 1, point_id=other.id)
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0002"]))
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "other_point"}]


def test_refused_no_point(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "orphan", 0.9, 1, point_id=None)
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0002"]))
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "no_point"}]


def test_refused_void(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "method", 0.9, 1)
    good_run(svc, tmp_path, "base", 0.5, 1)
    svc.mark_run("R0001", "void", reason="bad data")
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request())
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "void"}]


def test_refused_two_arms(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "method", 0.9, 1)
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0001"]))
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "two_arms"}]


def test_refused_same_files_reports_both_runs(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    src = make_source(tmp_path / "shared", [acc_line(0.9, 1)], run={"exit_code": 0})
    first = svc.import_run(src, point_id=point.id).run.id
    second = svc.import_run(src, point_id=point.id, allow_duplicate=True).run.id
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=[first], baseline=[second]))
    assert exc.value.details["runs"] == [
        {"run": first, "reason": "same_files"},
        {"run": second, "reason": "same_files"},
    ]


def test_refused_unit_mismatch_minority_and_tie(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    do_import(svc, tmp_path, "m1", metrics=[acc_line(0.9, 1, unit="%")], run={"exit_code": 0})
    do_import(svc, tmp_path, "m2", metrics=[acc_line(0.91, 1, unit="%")], run={"exit_code": 0})
    do_import(
        svc,
        tmp_path,
        "b1",
        metrics=[acc_line(0.5, 1, unit="fraction")],
        run={"exit_code": 0},
    )
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001", "R0002"], baseline=["R0003"]))
    assert exc.value.details["runs"] == [{"run": "R0003", "reason": "unit_mismatch"}]
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0003"]))
    assert exc.value.details["runs"] == [
        {"run": "R0001", "reason": "unit_mismatch"},
        {"run": "R0003", "reason": "unit_mismatch"},
    ]


def test_refused_all_bad_runs_at_once_and_nothing_written(
    svc: ExperimentService, points: PointService, point: ResearchPoint, tmp_path: Path, workspace: Workspace
) -> None:
    other = points.add_user_point("another idea")
    good_run(svc, tmp_path, "void", 0.9, 1)
    svc.mark_run("R0001", "void", reason="bad data")
    good_run(svc, tmp_path, "other", 0.9, 1, point_id=other.id)
    seq = workspace.events.last_seq
    ledger = svc.ledger_path.read_bytes()
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R9999", "R0001"], baseline=["R0002"]))
    assert exc.value.details["runs"] == [
        {"run": "R9999", "reason": "not_found"},
        {"run": "R0001", "reason": "void"},
        {"run": "R0002", "reason": "other_point"},
    ]
    assert workspace.events.last_seq == seq
    assert svc.ledger_path.read_bytes() == ledger


def test_refused_runs_take_precedence_over_metric_and_split(
    svc: ExperimentService, points: PointService, point: ResearchPoint, tmp_path: Path
) -> None:
    # all runs non-existent: reported as not_found, not as an unknown metric
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R9998"], baseline=["R9999"]))
    assert exc.value.details["runs"] == [
        {"run": "R9998", "reason": "not_found"},
        {"run": "R9999", "reason": "not_found"},
    ]
    # a refused run together with an unknown metric: the refusal wins
    other = points.add_user_point("another idea")
    good_run(svc, tmp_path, "other", 0.9, 1, point_id=other.id)
    do_import(svc, tmp_path, "base", metrics=[{"name": "loss", "value": 0.5}], run={"exit_code": 0})
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(metric="acc", method=["R0001"], baseline=["R0002"]))
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "other_point"}]
    # a refused run together with an ambiguous split: the refusal wins
    do_import(
        svc,
        tmp_path,
        "multi",
        metrics=[acc_line(0.5, 1, split="test"), acc_line(0.4, 2, split="dev")],
        run={"exit_code": 0},
    )
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0003"]))
    assert exc.value.details["runs"] == [{"run": "R0001", "reason": "other_point"}]


def test_unit_mismatch_reported_with_other_refusals(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    do_import(svc, tmp_path, "m1", metrics=[acc_line(0.9, 1, unit="%")], run={"exit_code": 0})
    do_import(svc, tmp_path, "m2", metrics=[acc_line(0.91, 1, unit="%")], run={"exit_code": 0})
    do_import(svc, tmp_path, "b1", metrics=[acc_line(0.5, 1, unit="fraction")], run={"exit_code": 0})
    with pytest.raises(EvidenceRunsRefused) as exc:
        collect_evidence(
            svc.ws, point, request(method=["R0001", "R0002"], baseline=["R0003", "R9999"])
        )
    assert exc.value.details["runs"] == [
        {"run": "R9999", "reason": "not_found"},
        {"run": "R0003", "reason": "unit_mismatch"},
    ]


def test_request_validation(point: ResearchPoint) -> None:
    with pytest.raises(ValidationError):
        request(method=[])
    with pytest.raises(ValidationError):
        request(baseline=[])
    with pytest.raises(ValidationError):
        request(rigor={"bogus": True})
    with pytest.raises(ValidationError):
        request(method=[f"R{i:04d}" for i in range(1, 202)])
    with pytest.raises(ValidationError):
        request(rigor_notes={"no_leakage": "x" * 501})
    with pytest.raises(ValidationError):
        EvidenceRequest(metric="acc", better="higher", method=["R0001"], baseline=["R0002"], extra=1)


# --- 10. exclusions -----------------------------------------------------------------------------


def test_exclusions_listed_and_not_counted(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path, workspace: Workspace
) -> None:
    good_run(svc, tmp_path, "good", 0.9, 1)
    do_import(svc, tmp_path, "failed", metrics=[acc_line(0.8, 1)], run={"exit_code": 1})
    do_import(svc, tmp_path, "nometric", metrics=[{"name": "loss", "value": 0.5}], run={"exit_code": 0})
    src = make_source(tmp_path / "good", [acc_line(0.9, 1)], run={"exit_code": 0})
    svc.import_run(src, point_id=point.id, allow_duplicate=True)  # R0004: same files as R0001
    do_import(svc, tmp_path, "unknown", metrics=[acc_line(0.7, 1)])  # no run.json: status unknown
    good_run(svc, tmp_path, "base", 0.5, 1)
    seq = workspace.events.last_seq
    evidence = collect_evidence(
        svc.ws,
        point,
        request(method=["R0001", "R0002", "R0003", "R0004", "R0005"], baseline=["R0006"]),
    )
    assert workspace.events.last_seq == seq
    assert reasons_of(evidence) == {
        "R0001": None,
        "R0002": "not_succeeded",
        "R0003": "metric_missing",
        "R0004": "duplicate_files",
        "R0005": "not_succeeded",
        "R0006": None,
    }
    assert evidence.used_run_ids == ["R0001", "R0006"]
    assert {v.run_id for v in evidence.values} == {"R0001", "R0006"}
    assert evidence.method.seeds == [1] and evidence.method.n == 1
    assert evidence.e_score == 2 and evidence.reason == "too_few_seeds"
    assert evidence.difference == pytest.approx(0.4)


def test_not_finite_excludes_the_whole_run(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    good_run(svc, tmp_path, "m1", 0.9, 1)
    rid = good_run(svc, tmp_path, "m2", 0.8, 2)
    good_run(svc, tmp_path, "base", 0.5, 1)
    run = svc.get_run(rid)
    append_entries(
        svc.ledger_path,
        [
            LedgerEntry(
                id="led_manual_nan",
                run_id=rid,
                experiment_id=run.experiment_id,
                point_id=run.point_id,
                import_id=run.import_id,
                name="acc",
                value=float("nan"),
                seed=2,
                source=LedgerSource(file=f"{run.dir}/metrics.jsonl", sha256="c" * 64),
                imported_at=utcnow(),
            )
        ],
    )
    evidence = collect_evidence(svc.ws, point, request(method=["R0001", "R0002"], baseline=["R0003"]))
    assert reasons_of(evidence)["R0002"] == "not_finite"
    assert evidence.used_run_ids == ["R0001", "R0003"]


def test_ablation_exclusion_does_not_raise_e(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    for i, (m, b) in enumerate([(0.9, 0.5), (0.95, 0.55), (1.0, 0.6)], start=1):
        good_run(svc, tmp_path, f"m{i}", m, i)
        good_run(svc, tmp_path, f"b{i}", b, i)
    do_import(svc, tmp_path, "abl-bad", metrics=[acc_line(0.7, 1)], run={"exit_code": 1})
    good_run(svc, tmp_path, "abl-ok", 0.7, 1)
    without = collect_evidence(
        svc.ws, point, request(method=["R0001", "R0003", "R0005"], baseline=["R0002", "R0004", "R0006"], ablation=["R0007"])
    )
    assert without.e_score == 3 and reasons_of(without)["R0007"] == "not_succeeded"
    with_used = collect_evidence(
        svc.ws,
        point,
        request(
            method=["R0001", "R0003", "R0005"],
            baseline=["R0002", "R0004", "R0006"],
            ablation=["R0007", "R0008"],
        ),
    )
    assert with_used.e_score == 4 and with_used.reason == "stable_checked"


def test_duplicate_id_in_one_arm_counts_once(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    good_run(svc, tmp_path, "m1", 0.9, 1)
    good_run(svc, tmp_path, "base", 0.5, 1)
    evidence = collect_evidence(svc.ws, point, request(method=["R0001", "R0001", "r1"], baseline=["R0002"]))
    assert [run.run_id for run in evidence.runs] == ["R0001", "R0002"]
    assert len(evidence.values) == 2


def test_seedless_final_value_uses_the_only_logged_seed(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path,
) -> None:
    run = {"exit_code": 0}
    seeds = [1, 2, 3]

    def arm(name: str, logged: float, final: int) -> list[str]:
        return [
            do_import(
                svc, tmp_path, f"{name}{seed}", run=run, metrics=[acc_line(logged, seed)],
                final={"acc": (final + seed) / 1000},
            )
            for seed in seeds
        ]

    req = request(
        method=arm("method", 0.4, 900), baseline=arm("base", 0.8, 860)
    )
    ev = collect_evidence(svc.ws, point, req)
    assert (ev.e_score, ev.reason) == (3, "stable")
    assert ev.method.seeds == ev.baseline.seeds == seeds
    assert ev.method.n == ev.baseline.n == len(seeds)
    assert ev.method.mean == pytest.approx(0.902)
    assert ev.baseline.mean == pytest.approx(0.862)
    finals = {e.id for e in svc.ledger() if Path(e.source.file).name == "metrics.json"}
    assert {v.entry_id for v in ev.values} == finals
    assert [v.seed for v in ev.values] == seeds * 2


def test_multi_seed_run_ignores_final_mean(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    do_import(
        svc, tmp_path, "method", run={"exit_code": 0}, final={"acc": 0.9},
        metrics=[acc_line(0.85, 1), acc_line(0.89, 2), acc_line(0.96, 3)],
    )
    good_run(svc, tmp_path, "base", 0.5, 1)
    ev = collect_evidence(svc.ws, point, request())
    assert ev.method.n == 3
    assert {v.seed: v.value for v in ev.values if v.run_id == "R0001"} == {1: 0.85, 2: 0.89, 3: 0.96}


def test_per_seed_finals_win_and_keep_other_known_seeds(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    do_import(
        svc, tmp_path, "method", run={"exit_code": 0},
        metrics=[acc_line(0.4, 1), acc_line(0.5, 2), acc_line(0.8, 3), acc_line(0.6)],
        final=[acc_line(0.9, 1), acc_line(0.91, 2)],
    )
    good_run(svc, tmp_path, "base", 0.5, 1)
    ev = collect_evidence(svc.ws, point, request())
    assert {v.seed: v.value for v in ev.values if v.run_id == "R0001"} == {1: 0.9, 2: 0.91, 3: 0.8}


def test_seed_fallback_from_the_run(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    do_import(
        svc,
        tmp_path,
        "m1",
        metrics=[acc_line(0.9)],
        run={"exit_code": 0, "seeds": {"torch": 7}},
    )
    run = svc.get_run("R0001")
    append_entries(
        svc.ledger_path,
        [
            LedgerEntry(
                id="led_manual_seedless",
                run_id="R0001",
                experiment_id=run.experiment_id,
                point_id=run.point_id,
                import_id=run.import_id,
                name="acc",
                value=0.95,
                seed=None,
                source=LedgerSource(file=f"{run.dir}/metrics.jsonl", sha256="c" * 64),
                imported_at=utcnow(),
            )
        ],
    )
    do_import(
        svc,
        tmp_path,
        "base",
        metrics=[acc_line(0.5)],
        run={"exit_code": 0, "seeds": {"torch": 1, "numpy": 2}},
    )
    evidence = collect_evidence(svc.ws, point, request())
    assert [v.seed for v in evidence.values if v.run_id == "R0001"] == [7, 7]
    assert [v.seed for v in evidence.values if v.run_id == "R0002"] == [None]
    assert evidence.method.seeds == [7] and evidence.baseline.seeds == []
    assert "seed_unknown" in evidence.notes


# --- 11. split, metric, mixed experiments -------------------------------------------------------


def test_split_ambiguous(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    do_import(
        svc,
        tmp_path,
        "m1",
        metrics=[acc_line(0.9, 1, split="test"), acc_line(0.8, 2, split="dev")],
        run={"exit_code": 0},
    )
    do_import(svc, tmp_path, "base", metrics=[acc_line(0.5, 1, split="test")], run={"exit_code": 0})
    with pytest.raises(EvidenceSplitAmbiguous) as exc:
        collect_evidence(svc.ws, point, request())
    assert exc.value.code == "point.evidence_split_ambiguous"
    assert exc.value.details == {"metric": "acc", "splits": ["dev", "test"]}
    chosen = collect_evidence(svc.ws, point, request(split="test"))
    assert chosen.split == "test"


def test_split_none_counts_as_a_split(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    do_import(
        svc,
        tmp_path,
        "m1",
        metrics=[acc_line(0.9, 1), acc_line(0.8, 2, split="test")],
        run={"exit_code": 0},
    )
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceSplitAmbiguous) as exc:
        collect_evidence(svc.ws, point, request())
    assert exc.value.details["splits"] == ["", "test"]


def test_metric_unknown(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "m1", 0.9, 1)
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceMetricUnknown) as exc:
        collect_evidence(svc.ws, point, request(metric="accc"))
    assert exc.value.code == "point.evidence_metric_unknown"
    assert exc.value.details == {"metric": "accc", "available": ["acc"]}
    with pytest.raises(EvidenceMetricUnknown):
        collect_evidence(svc.ws, point, request(split="nope"))


def test_metric_unknown_available_at_most_50(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    do_import(
        svc,
        tmp_path,
        "many",
        metrics=[{"name": f"m{i:02d}", "value": 0.1} for i in range(60)],
        run={"exit_code": 0},
    )
    good_run(svc, tmp_path, "base", 0.5, 1)
    with pytest.raises(EvidenceMetricUnknown) as exc:
        collect_evidence(svc.ws, point, request(metric="missing", method=["R0001"], baseline=["R0002"]))
    available = exc.value.details["available"]
    assert len(available) == 50 and available == sorted(available)
    assert available[0] == "acc" and "m48" in available and "m49" not in available


def test_unit_missing_note_uses_only_compared_values(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    method = do_import(
        svc, tmp_path, "method", run={"exit_code": 0},
        metrics=[acc_line(80 + i, i, unit="%") for i in range(3)],
    )
    baseline = do_import(
        svc, tmp_path, "base", run={"exit_code": 0},
        metrics=[acc_line(0.85 + i / 100, i) for i in range(3)],
    )
    mixed = collect_evidence(svc.ws, point, request(method=[method], baseline=[baseline]))
    assert mixed.e_score == 3 and mixed.unit == "%"
    assert {"unit_missing", "fraction_and_percent"} <= set(mixed.notes)
    # The unseeded summary, excluded run and ablation do not contribute compared values.
    stated = do_import(
        svc, tmp_path, "stated", run={"exit_code": 0}, final={"acc": 86},
        metrics=[acc_line(85 + i, i, unit="%") for i in range(3)],
    )
    failed = do_import(svc, tmp_path, "failed", run={"exit_code": 1}, metrics=[acc_line(0.8)])
    same = collect_evidence(
        svc.ws, point, request(method=[method, failed], baseline=[stated], ablation=[baseline])
    )
    assert not {"unit_missing", "fraction_and_percent"} & set(same.notes)


def test_mixed_experiments_note(svc: ExperimentService, point: ResearchPoint, tmp_path: Path) -> None:
    good_run(svc, tmp_path, "m1", 0.9, 1)
    good_run(svc, tmp_path, "b1", 0.5, 1, experiment_id="E0001")
    good_run(svc, tmp_path, "b2", 0.5, 1)
    same = collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0002"]))
    assert "mixed_experiments" not in same.notes
    mixed = collect_evidence(svc.ws, point, request(method=["R0001"], baseline=["R0003"]))
    assert "mixed_experiments" in mixed.notes


# --- 12–15. recording: status rule, recorder, preview, revision (design §5) ---------------------

NF_SCORES = {"N": {"value": 3}, "F": {"value": 3}}
ALL_RIGOR = {item: True for item in RigorItem}
FAILED_REVIEWS = [
    {"model": "openai:gpt", "family": "openai", "passed": False},
    {"model": "anthropic:claude", "family": "anthropic", "passed": False},
]


def make_point(
    workspace: Workspace, pid: str, status: str, *, scores: dict | None = None, rubric: str = "rubric-1", **extra: Any
) -> ResearchPoint:
    card: dict[str, Any] = {"origin": "user", "status": status, "title": "T", "slug": "t"}
    if scores is not None:
        card["scores"] = scores
        card["rubric_version"] = rubric
    card.update(extra)
    workspace.commit(
        NewEvent(type="point.created", actor=Actor.user(), subject=pid, data={"display_id": pid, "point": card})
    )
    return workspace.state.points.get(pid)


def import_arm(svc: ExperimentService, tmp_path: Path, point_id: str, prefix: str, values: list[float]) -> list[str]:
    tag = uuid.uuid4().hex[:8]
    return [
        good_run(svc, tmp_path, f"{prefix}{i}-{tag}", v, i, point_id=point_id)
        for i, v in enumerate(values, start=1)
    ]


def stable_request(
    svc: ExperimentService, tmp_path: Path, point_id: str, *, refuting: bool = False, rigor: dict | None = None
) -> EvidenceRequest:
    method = [0.5, 0.55, 0.6] if refuting else [0.9, 0.95, 1.0]
    baseline = [0.9, 0.95, 1.0] if refuting else [0.5, 0.55, 0.6]
    mids = import_arm(svc, tmp_path, point_id, "m", method)
    bids = import_arm(svc, tmp_path, point_id, "b", baseline)
    return request(method=mids, baseline=bids, rigor=ALL_RIGOR if rigor is None else rigor)


def weak_request(svc: ExperimentService, tmp_path: Path, point_id: str) -> EvidenceRequest:
    mids = import_arm(svc, tmp_path, point_id, "m", [0.9, 0.95])
    bids = import_arm(svc, tmp_path, point_id, "b", [0.5, 0.55])
    return request(method=mids, baseline=bids, rigor=ALL_RIGOR)


@pytest.mark.parametrize("status", ["verifying", "draft", "archived"])
def test_record_refused_in_these_statuses(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, status: str
) -> None:
    point = make_point(workspace, "P0001", status, scores=NF_SCORES)
    req = stable_request(svc, tmp_path, point.id)
    with pytest.raises(EvidenceRefused) as exc:
        points.record_evidence(point.id, req)
    assert exc.value.http_status == 409
    assert exc.value.details["reason"] == status
    with pytest.raises(EvidenceRefused):
        points.preview_evidence(point.id, req)
    assert points.get(point.id).experiment_evidence is None


@pytest.mark.parametrize(
    "status", ["candidate", "unverified", "queued", "selected", "in_progress", "completed"]
)
def test_record_leaves_pre_verification_and_active_statuses(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, status: str
) -> None:
    extra = {"stage": "planning"} if status == "in_progress" else {}
    point = make_point(workspace, "P0001", status, scores=NF_SCORES, **extra)
    req = stable_request(svc, tmp_path, point.id)
    preview = points.preview_evidence(point.id, req)
    assert preview.status_from == preview.status_to == PointStatus(status)
    after = points.record_evidence(point.id, req)
    assert after.status is PointStatus(status)
    assert after.experiment_evidence is not None and after.experiment_evidence.e_score == 3


def test_record_unchanged_when_n_or_f_missing_or_legacy(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    missing = make_point(workspace, "P0001", "verified", scores={"N": {"value": 3}})
    assert points.record_evidence(missing.id, stable_request(svc, tmp_path, missing.id)).status is PointStatus.VERIFIED
    legacy = make_point(workspace, "P0002", "verified", scores=NF_SCORES, rubric="rubric-0")
    assert points.record_evidence(legacy.id, stable_request(svc, tmp_path, legacy.id)).status is PointStatus.VERIFIED


@pytest.mark.parametrize("status", ["inconclusive", "below_bar"])
def test_record_inconclusive_and_below_bar_follow_the_classification(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, status: str
) -> None:
    passing = make_point(workspace, "P0001", status, scores=NF_SCORES)
    assert points.record_evidence(passing.id, stable_request(svc, tmp_path, passing.id)).status is PointStatus.VERIFIED
    refuting = make_point(workspace, "P0002", status, scores=NF_SCORES)
    assert points.record_evidence(refuting.id, stable_request(svc, tmp_path, refuting.id, refuting=True)).status is PointStatus.REJECTED
    weak = make_point(workspace, "P0003", status, scores=NF_SCORES)
    assert points.record_evidence(weak.id, weak_request(svc, tmp_path, weak.id)).status is PointStatus(status)


def test_record_rejected_cases(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    # better evidence replaces a refutation: rejected -> verified
    p = make_point(workspace, "P0001", "rejected", scores=NF_SCORES)
    points.record_evidence(p.id, stable_request(svc, tmp_path, p.id, refuting=True))
    assert points.get(p.id).status is PointStatus.REJECTED
    assert points.get(p.id).experiment_evidence.e_score == 0
    assert points.record_evidence(p.id, stable_request(svc, tmp_path, p.id)).status is PointStatus.VERIFIED
    # weak evidence after E=0: rejected -> inconclusive
    q = make_point(workspace, "P0002", "rejected", scores=NF_SCORES)
    points.record_evidence(q.id, stable_request(svc, tmp_path, q.id, refuting=True))
    assert points.record_evidence(q.id, weak_request(svc, tmp_path, q.id)).status is PointStatus.INCONCLUSIVE
    # weak evidence with no previous E=0: stays rejected
    r = make_point(workspace, "P0003", "rejected", scores=NF_SCORES)
    assert points.record_evidence(r.id, weak_request(svc, tmp_path, r.id)).status is PointStatus.REJECTED


def test_weak_evidence_after_refutation_keeps_reasoning_rejection(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    p = make_point(
        workspace, "P0001", "rejected", scores=NF_SCORES,
        evidence_type="reasoning", reasoning_reviews=FAILED_REVIEWS,
    )
    refuted = points.record_evidence(p.id, stable_request(svc, tmp_path, p.id, refuting=True))
    assert refuted.status is PointStatus.REJECTED and refuted.experiment_evidence.e_score == 0
    weak = points.record_evidence(p.id, weak_request(svc, tmp_path, p.id))
    assert weak.experiment_evidence.e_score == 2
    assert weak.status is PointStatus.REJECTED
    assert points.record_evidence(p.id, stable_request(svc, tmp_path, p.id)).status is PointStatus.VERIFIED


def test_voided_refutation_distinguishes_failed_reviews_from_inconclusive_reasoning(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    for pid, status, reviews in [("P0001", "inconclusive", []), ("P0002", "rejected", FAILED_REVIEWS)]:
        make_point(
            workspace, pid, status, scores=NF_SCORES, evidence_type="reasoning", reasoning_reviews=reviews
        )
        req = stable_request(svc, tmp_path, pid, refuting=True)
        rejected = points.record_evidence(pid, req)
        assert rejected.status is PointStatus.REJECTED
        assert rejected.conclusion.reason_key == "points.reason.evidence_refuted"
        svc.mark_run(req.method[0], "void", reason="bad data")
    points.refresh_conclusions()
    p = points.get("P0001")
    assert p.status is PointStatus.REJECTED
    assert p.conclusion.value is Conclusion.NOT_RECOMMENDED
    assert p.conclusion.reason_key == "points.reason.evidence_void"
    assert p.conclusion.args == {"runs": "R0001"}
    assert p.conclusion.next_step_key == "points.next_step.record_evidence"
    assert points.get("P0002").conclusion.reason_key == "points.reason.reasoning_refuted"


def test_record_verified_cases(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    # passing evidence keeps verified
    p = make_point(workspace, "P0001", "verified", scores=NF_SCORES)
    assert points.record_evidence(p.id, stable_request(svc, tmp_path, p.id)).status is PointStatus.VERIFIED
    # refuting evidence downgrades a verified point with no reasoning verification
    q = make_point(workspace, "P0002", "verified", scores=NF_SCORES)
    assert points.record_evidence(q.id, stable_request(svc, tmp_path, q.id, refuting=True)).status is PointStatus.REJECTED
    # a reasoning-verified point is never downgraded
    reviews = [
        {"model": "openai:gpt", "family": "openai", "passed": True},
        {"model": "anthropic:claude", "family": "anthropic", "passed": True},
    ]
    r = make_point(
        workspace, "P0003", "verified", scores=NF_SCORES, evidence_type="reasoning", reasoning_reviews=reviews
    )
    after = points.record_evidence(r.id, stable_request(svc, tmp_path, r.id, refuting=True))
    assert after.status is PointStatus.VERIFIED
    # never downgraded, but the refuting experiment is not recommended (design §7, test 12)
    assert after.conclusion.value is Conclusion.NOT_RECOMMENDED
    assert after.conclusion.reason_key == "points.reason.experiment_refutes"


def test_recorder_and_time_from_event_and_second_replaces(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    point = make_point(workspace, "P0001", "verified", scores=NF_SCORES)
    ts = datetime(2026, 12, 1, 12, tzinfo=UTC)
    with frozen_clock(ts):
        points.record_evidence(point.id, stable_request(svc, tmp_path, point.id), actor=Actor.user("web"))
    ev = points.get(point.id).experiment_evidence
    assert ev.recorded_by == Actor.user("web")
    assert ev.recorded_at == ts
    first_seq = ev.recorded_seq
    assert first_seq > 0
    points.record_evidence(point.id, stable_request(svc, tmp_path, point.id), actor=Actor.user("cli"))
    ev2 = points.get(point.id).experiment_evidence
    assert ev2.recorded_by == Actor.user("cli")
    assert ev2.recorded_seq > first_seq
    assert ev2.void_runs == [] and ev2.valid


def test_preview_writes_nothing_and_works_read_only(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    point = make_point(workspace, "P0001", "inconclusive", scores=NF_SCORES)
    req = stable_request(svc, tmp_path, point.id)
    seq = workspace.events.last_seq
    preview = points.preview_evidence(point.id, req)
    assert workspace.events.last_seq == seq
    assert preview.status_from is PointStatus.INCONCLUSIVE
    assert preview.status_to is PointStatus.VERIFIED
    assert preview.evidence.e_score == 3 and preview.conclusion is not None
    workspace.read_only = True
    try:
        assert points.preview_evidence(point.id, req).status_to is PointStatus.VERIFIED
        with pytest.raises(ReadOnlyWorkspace):
            points.record_evidence(point.id, req)
    finally:
        workspace.read_only = False
    assert workspace.events.last_seq == seq
    assert points.get(point.id).experiment_evidence is None


def test_stale_revision_raises_conflict(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    point = make_point(workspace, "P0001", "verified", scores=NF_SCORES)
    req = stable_request(svc, tmp_path, point.id)
    with pytest.raises(ConflictError):
        points.record_evidence(point.id, req, expected_revision=999)
    assert points.get(point.id).experiment_evidence is None


def test_seeded_final_preserves_the_losing_logged_seed(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path
) -> None:
    both = do_import(
        svc, tmp_path, "first", metrics=[acc_line(0.8, 1), acc_line(0.1, 2)],
        final=[acc_line(0.9, 1)], run={"status": "succeeded"},
    )
    method = [both, good_run(svc, tmp_path, "m3", 0.92, 3), good_run(svc, tmp_path, "m4", 0.93, 4)]
    baseline = import_arm(svc, tmp_path, point.id, "b", [0.5, 0.51, 0.52, 0.53])
    ev = collect_evidence(svc.ws, point, request(method=method, baseline=baseline))
    assert (ev.e_score, ev.reason) == (2, "not_stable")
    assert {v.seed: v.value for v in ev.values if v.run_id == both} == {1: 0.9, 2: 0.1}
    assert ev.paired and ev.seeds == 4


@pytest.mark.parametrize("logged", [[1], [1, 2]])
def test_single_run_seed_conflicts_with_the_log(
    svc: ExperimentService, point: ResearchPoint, tmp_path: Path, logged: list[int]
) -> None:
    do_import(
        svc, tmp_path, "m", metrics=[acc_line(0.84, seed) for seed in logged],
        final={"acc": 0.9}, run={"exit_code": 0, "seed": 0},
    )
    good_run(svc, tmp_path, "b", 0.5, 1)
    ev = collect_evidence(svc.ws, point, request())
    assert reasons_of(ev)["R0001"] == "seeds_ambiguous"
    assert ev.method.n == 0 and ev.used_run_ids == ["R0002"]


FULL = {d: {"value": 4, "evidence": ["paper"]} for d in "NSFVC"}
MEETS = {"target_id": "tier/ccf-a-ai-ml-conf", "level": "meets", "profile_version": "1"}


@pytest.mark.parametrize("void", [False, True])
def test_failed_reviews_do_not_become_reasoning_verification(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, void: bool
) -> None:
    p = make_point(workspace, "P0001", "rejected", scores=FULL, reasoning_reviews=FAILED_REVIEWS)
    req = stable_request(svc, tmp_path, p.id)
    assert points.record_evidence(p.id, req).status is PointStatus.VERIFIED
    if void:
        svc.mark_run(req.method[0], "void", reason="wrong data")
        after = points.get(p.id)
        assert after.status is PointStatus.VERIFIED
    else:
        after = points.record_evidence(p.id, weak_request(svc, tmp_path, p.id))
        assert after.status is PointStatus.REJECTED
        assert after.conclusion.reason_key == "points.reason.reasoning_refuted"
    assert after.evidence_type is None


@pytest.mark.parametrize("field", ["hypothesis", "method"])
def test_evidence_is_bound_to_the_claim(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, field: str
) -> None:
    p = make_point(workspace, "P0001", "inconclusive", scores=FULL, hypothesis="Voting improves accuracy")
    req = stable_request(svc, tmp_path, p.id)
    points.record_evidence(p.id, req)
    same = points.update_fields(p.id, {"hypothesis": " Voting  improves\naccuracy ", "method": "Vote"})
    assert same.experiment_evidence.valid
    points.record_venue_verdicts(p.id, [MEETS])
    after = points.update_fields(p.id, {field: "A different claim"})
    assert not after.experiment_evidence.valid and after.experiment_evidence.card_changed
    assert "E" not in after.scores and not after.rigor and after.evidence_type is None
    assert "evidence_card_changed" in after.flags.stale_reasons
    assert after.outdated_verdicts == [MEETS["target_id"]]
    assert after.conclusion.reason_key == "points.reason.evidence_card_changed"
    again = points.record_evidence(p.id, req)
    assert again.experiment_evidence.valid and "evidence_card_changed" not in again.flags.stale_reasons


def test_replacing_evidence_retires_old_verdicts_per_target(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    p = make_point(workspace, "P0001", "inconclusive", scores=FULL)
    req = stable_request(svc, tmp_path, p.id)
    ablation = good_run(svc, tmp_path, "check", 0.7, 1)
    first = points.record_evidence(p.id, req.model_copy(update={"ablation": [ablation]}))
    assert first.experiment_evidence.e_score == 4
    other = {**MEETS, "target_id": "tier/ccf-b-ai-ml-conf"}
    assert points.record_venue_verdicts(p.id, [MEETS, other]).conclusion.value is Conclusion.RECOMMEND
    after = points.record_evidence(p.id, req)
    assert after.conclusion.value is Conclusion.DOABLE_WITH_GAPS
    assert after.conclusion.reason_key == "points.reason.verdict_outdated"
    assert points.summary(after).best_target is None
    fresh = points.record_venue_verdicts(p.id, [other])
    assert fresh.outdated_verdicts == [MEETS["target_id"]]
    assert points.summary(fresh).best_target == other["target_id"]
    assert fresh.conclusion.args["target"] == other["target_id"]
    svc.mark_run(req.method[0], "void", reason="bad data")
    assert points.summary(points.get(p.id)).best_target is None


@pytest.mark.parametrize("change", ["void", "edit"])
def test_invalid_evidence_in_writing_pack(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path, change: str
) -> None:
    from orange_core.papers.pack import build_writing_pack

    p = make_point(workspace, "P0001", "inconclusive", scores=FULL, hypothesis="Improves accuracy")
    req = stable_request(svc, tmp_path, p.id)
    recorded = points.record_evidence(p.id, req).experiment_evidence
    points.record_venue_verdicts(p.id, [MEETS])
    if change == "void":
        svc.mark_run(req.method[0], "void", reason="bad data")
    else:
        points.update_fields(p.id, {"hypothesis": "Reduces accuracy"})
    points.refresh_conclusions()
    pack = build_writing_pack(workspace, [p.id])
    card = json.loads(pack.files[f"points/{p.id}/card.json"])
    assert card["experiment_evidence"] == {
        "valid": False, "void_runs": req.method[:1] if change == "void" else [],
        "card_changed": change == "edit", "recorded_at": recorded.model_dump(mode="json")["recorded_at"],
    }
    assert card["outdated_verdicts"] == [MEETS["target_id"]]


def test_direct_void_persists_conclusion(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.workspace import open_workspace

    p = make_point(workspace, "P0001", "inconclusive", scores=FULL)
    req = stable_request(svc, tmp_path, p.id)
    assert points.record_evidence(p.id, req).conclusion.value is Conclusion.RECOMMEND
    svc.mark_run(req.method[0], "void", reason="bad data")
    with open_workspace(workspace.root, register=False) as reopened:
        assert PointService(reopened).get(p.id).conclusion.reason_key == "points.reason.evidence_void"
    assert points.get(p.id).conclusion == points.conclusion_for(points.get(p.id))


def test_old_assessment_cannot_overwrite_new_evidence(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.explore import pipelines
    from orange_core.explore.testing import make_demo_services
    from orange_core.workspace import open_workspace

    p = make_point(workspace, "P0001", "inconclusive", scores=FULL, hypothesis="H")
    req = stable_request(svc, tmp_path, p.id)
    with open_workspace(workspace.root, register=False) as old:
        s = make_demo_services(old)
        stamp = pipelines._evidence_stamp(s.points.get(p.id))
        points.record_evidence(p.id, req)
        points.record_venue_verdicts(p.id, [MEETS])
        result = pipelines._record_assessed(s, p.id, {**MEETS, "level": "borderline"}, "old", stamp)
        assert result == {"recorded": False, "reason": "evidence_changed"}
        assert s.points.get(p.id).venue_fit[0].level == "meets"
        stamp = pipelines._evidence_stamp(s.points.get(p.id))
        points.update_fields(p.id, {"hypothesis": "Different"})
        assert pipelines._record_assessed(s, p.id, MEETS, "edited", stamp)["reason"] == "evidence_changed"


PANEL_SCORES = {
    d: {
        "value": 4, "evidence": ["paper"],
        "judges": [{"model": f"{name}:m", "family": name, "value": 4} for name in ("a", "b", "c")],
    }
    for d in "NSFVC"
}


def test_old_rescore_does_not_resurrect_void_e(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.explore import pipelines
    from orange_core.explore.testing import make_demo_services
    from orange_core.workspace import open_workspace

    p = make_point(workspace, "P0001", "verified", scores=FULL, rubric="old")
    req = stable_request(svc, tmp_path, p.id)
    points.record_evidence(p.id, req)
    with open_workspace(workspace.root, register=False) as old:
        s = make_demo_services(old)
        assert s.points.get(p.id).scores["E"].value == 3
        svc.mark_run(req.method[0], "void", reason="bad data")
        points.transition(p.id, "recheck")
        points.transition(p.id, "start_verify")
        points.finish_verification(p.id, "verified", evidence_type="reasoning", upgrade_experiment="Test")
        assert points.get(p.id).experiment_evidence is None
        pipelines._record_rescore(s, p.id, PANEL_SCORES, "old-score")
        assert "E" not in s.points.get(p.id).scores


def test_all_excluded_e_cites_the_named_runs_and_can_be_rescored(
    svc: ExperimentService, points: PointService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.explore import pipelines
    from orange_core.explore.testing import make_demo_services

    p = make_point(workspace, "P0001", "verified", scores=FULL, rubric="old")
    for name, value in [("m", 0.9), ("b", 0.5)]:
        do_import(svc, tmp_path, name, metrics=[acc_line(value, 1)], run={"exit_code": 1})
    after = points.record_evidence(p.id, request(rigor=ALL_RIGOR))
    assert after.experiment_evidence.reason == "no_usable_run"
    assert after.scores["E"].evidence == ["R0001", "R0002"]
    pipelines._record_rescore(make_demo_services(workspace), p.id, PANEL_SCORES, "rescore")
    assert points.get(p.id).scores["E"].value == 1
    assert "E" not in list(workspace.events.iter_events(0))[-1].data["scores"]


# ----------------------------------------------------------------------------- second review


@pytest.mark.parametrize(
    ("target", "scores", "expected"),
    [
        ("tier/ccf-a-ai-ml-conf", {"N": 2, "S": 2, "F": 5, "V": 5, "C": 5}, Conclusion.DOABLE_WITH_GAPS),
        ("tier/ccf-c-ai-ml-conf", {"N": 2, "S": 2, "F": 4, "V": 4, "C": 4}, Conclusion.RECOMMEND),
    ],
)
def test_a_void_run_leaves_unrelated_conclusions_alone(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path, target: str, scores: dict[str, int], expected: Any
) -> None:
    """The two targets weigh the scores differently; with the standard weights both conclusions flip."""
    from orange_core.config import VenueTarget
    from orange_core.venues.loader import VenueRegistry

    config = workspace.config.model_copy(deep=True)
    config.venues.targets = [VenueTarget(id=target, priority="primary")]
    workspace.save_config(config)
    points = PointService(workspace)
    version = VenueRegistry.for_workspace(workspace).get(target).profile_version
    other = make_point(
        workspace, "P0001", "verified", evidence_type="reasoning",
        scores={
            d: {"value": v, "evidence": ["x"], "judges": [{"model": f"{f}:m", "family": f, "value": v} for f in "abc"]}
            for d, v in scores.items()
        },
        reasoning_reviews=[{"model": f"{f}:m", "family": f, "passed": True} for f in ("openai", "anthropic")],
    )  # fmt: skip
    points.record_venue_verdicts(other.id, [{"target_id": target, "level": "meets", "profile_version": version}])
    points.refresh_conclusions()
    before = points.get(other.id)
    assert before.conclusion.value is expected
    unrelated = points.add_user_point("another point")
    used = make_point(workspace, "P0009", "inconclusive", scores=NF_SCORES, hypothesis="H")
    points.record_evidence(used.id, request := stable_request(svc, tmp_path, used.id))

    svc.mark_run(good_run(svc, tmp_path, "loose", 0.5, 1, point_id=unrelated.id), "void", reason="bad")
    svc.mark_run(request.method[0], "void", reason="bad")

    after = points.get(other.id)
    assert (after.revision, after.conclusion) == (before.revision, before.conclusion)
    assert points.get(used.id).conclusion.reason_key == "points.reason.evidence_void"
    # a recomputation of every point by a service made without weights gives the same answer
    assert PointService(workspace).refresh_conclusions() == []


def test_runs_older_than_the_plan_are_not_preregistered(
    svc: ExperimentService, point: ResearchPoint, workspace: Workspace, tmp_path: Path
) -> None:
    """The user says yes to everything, but the plan was locked after the runs."""
    ids = [
        do_import(
            svc,
            tmp_path,
            f"{arm}{seed}",
            metrics=[acc_line(base + seed / 1000, seed)],
            run={"exit_code": 0, "labels": {"plan": arm}},
            point_id=point.id,
        )
        for arm, base in (("method", 0.9), ("dense", 0.8))
        for seed in (1, 2, 3)
    ]
    request_ = EvidenceRequest(
        metric="acc", better="higher", method=ids[:3], baseline=ids[3:], rigor=dict.fromkeys(RigorItem, True)
    )
    assert collect_evidence(workspace, point, request_).passes
    plan = {
        "hypothesis": "H",
        "metrics": [{"name": "acc", "better": "higher"}],
        "baselines": [{"name": "dense"}],
        "datasets": [{"name": "CIFAR-100"}],
        "seeds": 3,
        "success": "better",
        "stop": "40 hours",
    }
    PlanService(workspace).lock(point.id, plan=plan, draft_seq=0, plan_seq=0, count_earlier_runs=True)
    evidence = collect_evidence(workspace, point, request_)
    assert evidence.e_score == 3 and not evidence.passes
    assert evidence.rigor[RigorItem.PREREGISTERED_METRIC] is False


def test_a_preview_carries_the_revision_it_was_computed_from(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.points import experiment_evidence

    points = PointService(workspace)
    pid = points.add_user_point("a point", hypothesis="Old hypothesis").id
    req = stable_request(svc, tmp_path, pid)
    revision = points.get(pid).revision
    real = experiment_evidence.collect_evidence

    def with_an_edit(*args: Any) -> Any:
        out = real(*args)
        points.edit(pid, {"hypothesis": "Opposite hypothesis"}, expected_revision=revision)
        return out

    monkeypatch.setattr(experiment_evidence, "collect_evidence", with_an_edit)
    preview = points.preview_evidence(pid, req)
    monkeypatch.undo()
    assert preview.revision == revision
    with pytest.raises(ConflictError):
        points.record_evidence(pid, req, expected_revision=preview.revision)


def test_the_card_of_invalid_evidence_without_a_date(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.papers.pack import PointNotes, _point_card_json

    points = PointService(workspace)
    pid = points.add_user_point("a point", hypothesis="H").id
    point = points.record_evidence(pid, stable_request(svc, tmp_path, pid))
    assert point.experiment_evidence is not None
    point.experiment_evidence.card_changed = True
    point.experiment_evidence.recorded_at = None
    card = _point_card_json(point, PointNotes(), True, "en")
    assert card["experiment_evidence"] == {
        "valid": False, "void_runs": [], "card_changed": True, "recorded_at": None,
    }  # fmt: skip
