"""Metric curves of a run: formats, series keys, step/index, caps, safety (read-only)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from orange_core.experiments import ExperimentService, ImportLimits, RunNotFound, read_curves
from orange_core.workspace import Workspace

from .test_run_import import make_source


@pytest.fixture
def svc(workspace: Workspace) -> ExperimentService:
    return ExperimentService(workspace)


def _read(path: Path, **kwargs) -> dict:
    return read_curves(path, run_dir=path.parent, file_rel=f"runs/R0001/{path.name}", **kwargs)


def _write(tmp_path: Path, lines: list) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "metrics.jsonl"
    path.write_text(
        "".join(json.dumps(x) + "\n" if not isinstance(x, str) else x + "\n" for x in lines), "utf-8"
    )
    return path


def test_long_and_wide_forms_split_seed_and_default_seed(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        [
            {"name": "bleu", "value": 30.0, "split": "test", "seed": 7, "unit": "BLEU", "step": 10},
            {"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "unit": "BLEU", "step": 20},
            {"name": "bleu", "value": 29.0, "split": "dev", "step": 20},
            {"step": 10, "loss": 1.2, "acc": 0.4},
            {"step": 20, "loss": 0.8, "acc": 0.6},
        ],
    )
    out = _read(path, default_seed=7)
    assert out["metrics"] == ["bleu", "loss", "acc"]  # first-seen order
    by = {(s["name"], s["split"], s["seed"]): s for s in out["series"]}
    assert by[("bleu", "test", 7)]["points"] == [[10, 30.0], [20, 31.5]]
    assert by[("bleu", "test", 7)]["unit"] == "BLEU" and by[("bleu", "test", 7)]["x"] == "step"
    # the dev line has no seed of its own: the run's single seed
    assert by[("bleu", "dev", 7)]["points"] == [[20, 29.0]]
    assert by[("loss", None, 7)]["points"] == [[10, 1.2], [20, 0.8]]
    assert out["lines"] == 5 and out["skipped"] == 0 and not out["truncated"]
    assert out["source"]["file"] == "runs/R0001/metrics.jsonl" and len(out["source"]["sha256"]) == 64


def test_index_when_a_point_has_no_step_and_unsorted_steps(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        [
            {"name": "a", "value": 1.0, "step": 30},
            {"name": "a", "value": 2.0},  # no step: the whole series falls back to index
            {"name": "a", "value": 3.0, "step": 10},
            {"name": "b", "value": 9.0, "step": 30},
            {"name": "b", "value": 8.0, "step": 10},
            {"name": "b", "value": 7.0, "step": 20},
        ],
    )
    out = _read(path)
    by = {s["name"]: s for s in out["series"]}
    assert by["a"]["x"] == "index" and by["a"]["points"] == [[1, 1.0], [2, 2.0], [3, 3.0]]
    assert by["b"]["x"] == "step" and by["b"]["points"] == [[10, 8.0], [20, 7.0], [30, 9.0]]


def test_non_finite_and_malformed_lines_are_skipped(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        [
            {"name": "ok", "value": 1.0},
            {"name": "nan", "value": float("nan")},
            {"name": "flag", "value": True},
            "not json",
            "[1, 2]",
            "",
            {"step": 5},  # only reserved columns
        ],
    )
    out = _read(path)
    assert [s["name"] for s in out["series"]] == ["ok"]
    assert out["lines"] == 6 and out["skipped"] == 5  # the empty line is not a line


def test_metric_filter(tmp_path: Path) -> None:
    path = _write(tmp_path, [{"step": 1, "loss": 1.0, "acc": 0.5}, {"step": 2, "loss": 0.5, "acc": 0.7}])
    out = _read(path, metrics=["acc"])
    assert out["metrics"] == ["acc"] and [s["name"] for s in out["series"]] == ["acc"]
    assert _read(path, metrics=["nope"])["series"] == []


def test_downsampling_keeps_first_last_and_the_spike(tmp_path: Path) -> None:
    lines = [{"name": "loss", "value": 1.0 + (i % 7) / 100, "step": i} for i in range(5000)]
    lines[2500]["value"] = 99.0  # a spike that must survive
    path = _write(tmp_path, lines)
    out = _read(path)
    [series] = out["series"]
    assert series["count"] == 5000 and series["downsampled"]
    assert len(series["points"]) <= 2000
    ys = [y for _x, y in series["points"]]
    assert 99.0 in ys and ys[0] == 1.0 and ys[-1] == lines[-1]["value"]
    xs = [x for x, _y in series["points"]]
    assert xs == sorted(xs) and xs[0] == 0 and xs[-1] == 4999


def test_small_series_is_not_downsampled(tmp_path: Path) -> None:
    path = _write(tmp_path, [{"name": "x", "value": float(i), "step": i} for i in range(2000)])
    [series] = _read(path)["series"]
    assert series["count"] == 2000 and not series["downsampled"] and len(series["points"]) == 2000


def test_series_cap_and_line_and_byte_caps(tmp_path: Path) -> None:
    wide = {f"m{i}": float(i) for i in range(150)}
    path = _write(tmp_path, [wide])
    out = _read(path)
    assert len(out["series"]) == 100 and out["truncated"]
    assert out["metrics"] == [f"m{i}" for i in range(100)]
    # the line cap
    many = _write(tmp_path / "sub", [{"name": "x", "value": float(i)} for i in range(50)])
    out = _read(many, limits=ImportLimits(max_metric_lines=10))
    assert out["truncated"] and out["series"][0]["count"] == 10
    # the byte cap: reading stops inside the file (the cut line counts as skipped)
    out = _read(many, limits=ImportLimits(max_meta_file_bytes=120))
    assert out["truncated"] and out["series"][0]["count"] < 50


def test_missing_file_is_not_an_error(tmp_path: Path) -> None:
    out = _read(tmp_path / "metrics.jsonl")
    assert out == {"source": None, "metrics": [], "series": [], "truncated": False, "skipped": 0, "lines": 0}


def test_symlink_or_special_file_planted_after_import_is_absent(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path
) -> None:
    out = svc.import_run(make_source(tmp_path / "src"), title="Curves")
    run_dir = workspace.root / out.run.dir
    metrics = run_dir / "metrics.jsonl"
    secret = tmp_path / "outside.jsonl"
    secret.write_text('{"name": "secret", "value": 1.0}\n', "utf-8")
    before = len(workspace.events.read_all())
    metrics.unlink()
    os.symlink(secret, metrics)
    curves = svc.curves(out.run.id)
    assert curves["series"] == [] and curves["source"] is None and curves["run"] == out.run.id
    assert secret.read_text("utf-8") == '{"name": "secret", "value": 1.0}\n'  # never read through the link
    # a FIFO is not a regular file either
    metrics.unlink()
    os.mkfifo(metrics)
    assert svc.curves(out.run.id)["series"] == []
    assert len(workspace.events.read_all()) == before  # a read-only view appends nothing


def test_service_curves_of_an_imported_run(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path
) -> None:
    src = make_source(
        tmp_path / "src",
        run={"seed": 7, "exit_code": 0},
        metrics=[
            {"name": "bleu", "value": 30.0, "split": "test", "step": 10},
            {"name": "bleu", "value": 31.5, "split": "test", "step": 20},
        ],
    )
    out = svc.import_run(src, title="MT")
    curves = svc.curves(out.run.id)
    assert curves["run"] == out.run.id
    [series] = curves["series"]
    assert (series["name"], series["split"], series["seed"]) == (
        "bleu",
        "test",
        7,
    )  # default seed from run.json
    assert series["points"] == [[10, 30.0], [20, 31.5]]
    # the sha256 is the ledger's hash of the imported copy
    entry = svc.ledger(run_id=out.run.id)[0]
    assert curves["source"] == {"file": entry.source.file, "sha256": entry.source.sha256}
    # a void run can still be viewed
    svc.mark_run(out.run.id, "void", reason="bug")
    assert svc.curves(out.run.id)["series"]
    # the metric filter and an unknown run
    assert svc.curves(out.run.id, ["nope"])["series"] == []
    with pytest.raises(RunNotFound):
        svc.curves("R0099")
