"""Importing runs computed elsewhere, marks, the evidence ledger and the ``experiments`` slice."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.compute import BackendRef, RunRecord
from orange_core.errors import ConflictError
from orange_core.events import Actor
from orange_core.experiments import (
    ExperimentNotFound,
    ExperimentPointMismatch,
    ExperimentPointNotFound,
    ExperimentService,
    ImportLimits,
    InvalidRunMark,
    RunImportInvalid,
    RunImportPathInvalid,
    RunImportSymlinkEscape,
    RunImportTooLarge,
    RunNotCitable,
    RunNotFound,
    RunVoidFinal,
    RunVoidReasonRequired,
    append_entries,
    read_ledger,
)
from orange_core.experiments.model import LedgerEntry, LedgerSource
from orange_core.workspace import Workspace, open_workspace

SHA = "b" * 64
LOCK_SHA = hashlib.sha256(b"lock").hexdigest()

COMPLETE_RUN = {
    "git_commit": "0123456789abcdef0123456789abcdef01234567",
    "git_dirty": False,
    "config_sha256": SHA,
    "env_lock": {"path": "env/uv.lock", "sha256": f"sha256:{SHA}"},
    "data_manifest_sha256": SHA,
    "seeds": {"torch": 1, "numpy": 1},
    "hardware": {"hostname": "gpu-box", "os": "Linux 6.8", "gpus": ["NVIDIA A100-SXM4-80GB"], "cuda": "12.4"},
    "started_at": "2026-11-27T10:00:00Z",
    "ended_at": "2026-11-27T12:30:00+00:00",
    "exit_code": 0,
    "cost": {"gpu_hours": 2.5},
    "argv": ["python", "train.py", "--rank", "8"],
    "labels": {"rank": 8},
    "my_tracker_id": "wandb-42",
}


def make_source(root: Path, *, run: dict[str, Any] | None = None, metrics: list[Any] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if run is not None:
        (root / "run.json").write_text(json.dumps(run), encoding="utf-8")
    lines = (
        metrics
        if metrics is not None
        else [{"step": 1, "loss": 1.2, "acc": 0.4}, {"step": 2, "loss": 0.8, "acc": 0.6}]
    )
    (root / "metrics.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    # the folder name in the log keeps folders distinct (identical folders are duplicates)
    (root / "stdout.log").write_text(f"run {root.name}\nepoch 1\nepoch 2\n", encoding="utf-8")
    (root / "artifacts").mkdir(exist_ok=True)
    (root / "artifacts" / "model.safetensors").write_bytes(b"\x00" * 128)
    (root / "plots").mkdir(exist_ok=True)
    (root / "plots" / "loss.png").write_bytes(b"png")
    return root


@pytest.fixture
def svc(workspace: Workspace) -> ExperimentService:
    return ExperimentService(workspace)


def test_import_complete_run(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_source(tmp_path / "from-gpu" / "run-42", run=COMPLETE_RUN)
    out = svc.import_run(
        src,
        title="LoRA rank sweep",
        backend=BackendRef(id="gpu", kind="ssh", host="gpu-box"),
        labels={"sweep": "rank"},
        actor=Actor.user("cli"),
    )
    run, exp = out.run, out.experiment
    assert out.experiment_created and exp.id == "E0001" and exp.dir == "experiments/E0001-lora-rank-sweep"
    assert run.id == "R0001" and run.experiment_id == "E0001" and run.status == "succeeded"
    assert run.provenance == "complete" and run.missing_provenance == ()
    assert run.backend_id == "gpu" and run.backend_host == "gpu-box"
    assert run.seeds == {"torch": 1, "numpy": 1} and run.labels == {"rank": "8", "sweep": "rank"}
    assert run.metrics == {"loss": 0.8, "acc": 0.6} and run.ledger_count == 2
    run_dir = workspace.root / run.dir
    assert sorted(p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*") if p.is_file()) == [
        "artifacts/model.safetensors",
        "artifacts/plots/loss.png",
        "metrics.jsonl",
        "run.json",
        "run.source.json",
        "stdout.log",
    ]
    # the imported run.json is kept byte for byte; its hash in source points at that copy
    assert (run_dir / "run.source.json").read_bytes() == (src / "run.json").read_bytes()
    record = svc.run_record(run.id)
    assert isinstance(record, RunRecord) and record.provenance_status == "complete"
    assert record.command == ["python", "train.py", "--rank", "8"]
    assert record.provenance.env_lock_sha256 == SHA and record.provenance.env_lock_path == "env/uv.lock"
    assert record.provenance.hardware and record.provenance.hardware.gpus[0].vendor == "nvidia"
    assert record.cost and record.cost.gpu_hours == 2.5
    assert record.extra == {"my_tracker_id": "wandb-42"}
    assert record.source.original_name == "run-42" and record.source.content_sha256 == run.content_sha256
    files = {f.path: f for f in record.files}
    assert set(files) == {
        "metrics.jsonl",
        "stdout.log",
        "run.source.json",
        "artifacts/model.safetensors",
        "artifacts/plots/loss.png",
    }
    assert record.source.run_json_sha256 == files["run.source.json"].sha256
    # artifacts stay out of git
    assert "experiments/*/runs/*/artifacts/" in (workspace.root / ".gitignore").read_text(encoding="utf-8")
    # the source folder is untouched
    assert (src / "run.json").exists() and (src / "artifacts" / "model.safetensors").exists()


@pytest.mark.parametrize("key", ["contract_sha256", "contract_hash"])
def test_import_keeps_a_recorded_contract_hash(svc: ExperimentService, tmp_path: Path, key: str) -> None:
    src = make_source(tmp_path / f"contract-{key}", run={**COMPLETE_RUN, key: SHA})
    out = svc.import_run(src, title="With contract")
    assert out.run.provenance == "complete" and out.run.missing_provenance == ()
    record = svc.run_record(out.run.id)
    assert record is not None and record.provenance.contract_sha256 == SHA


def test_old_events_and_records_no_longer_list_the_contract(workspace: Workspace) -> None:
    from orange_core.events import NewEvent

    from .test_run_cost import _imported_event

    stored = {"R0001": ["contract_sha256"], "R0002": ["contract_sha256", "git_commit"], "R0003": None}
    with workspace.transaction():
        workspace.commit(
            NewEvent(
                type="experiment.created",
                actor=Actor.user("cli"),
                subject="E0001",
                data={"display_id": "E0001", "title": "Old", "dir": "experiments/E0001"},
            )
        )
        for rid, missing in stored.items():
            data: dict[str, Any] = {"provenance": "partial"}
            if missing is not None:
                data["missing_provenance"] = missing
            workspace.commit(_imported_event(rid, data))
    run_jsons: dict[str, Path] = {}
    for rid, missing in stored.items():
        run_dir = workspace.root / f"experiments/E0001/runs/{rid}"
        run_dir.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {"run_id": rid, "experiment_id": "E0001", "provenance_status": "partial"}
        if missing is not None:
            record["missing_provenance"] = missing
        path = run_dir / "run.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        run_jsons[rid] = path
    events_dir = workspace.paths.events_dir
    event_bytes = {p.name: p.read_bytes() for p in events_dir.glob("*.jsonl")}
    record_bytes = {rid: path.read_bytes() for rid, path in run_jsons.items()}
    root = workspace.root
    workspace.close()
    with open_workspace(root, register=False) as again:
        svc = ExperimentService(again)
        expected = {
            "R0001": ("complete", []),
            "R0002": ("partial", ["git_commit"]),
            "R0003": ("partial", []),
        }
        for rid, (status, missing) in expected.items():
            run = svc.get_run(rid)
            assert run.provenance == status and list(run.missing_provenance) == missing
            record = svc.run_record(rid)
            assert record is not None
            assert record.provenance_status == status and record.missing_provenance == missing
        listed = {r.id: r for r in svc.list_runs()}
        assert set(listed) == set(expected)
        for rid, (status, missing) in expected.items():
            assert listed[rid].provenance == status and list(listed[rid].missing_provenance) == missing
        # nothing is rewritten: the log and the stored run.json files keep their bytes
        assert {p.name: p.read_bytes() for p in events_dir.glob("*.jsonl")} == event_bytes
        assert {rid: path.read_bytes() for rid, path in run_jsons.items()} == record_bytes
        # a package built from the corrected reads agrees with them
        from orange_core.repro import build_repro

        pkg = build_repro(again, runs=["R0002"])
        assert pkg.manifest.runs[0].missing_provenance == ["git_commit"]
        assert "contract_sha256" not in pkg.files["README.md"].decode("utf-8")


# --- environment lock at import -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "dest", "chosen"),
    [
        ({"uv.lock": b"lock"}, "artifacts/uv.lock", "uv.lock"),
        ({"env/pixi.lock": b"lock"}, "artifacts/env/pixi.lock", "env/pixi.lock"),
        ({"requirements.txt": b"numpy==1.26.4\n"}, "artifacts/requirements.txt", "requirements.txt"),
        ({"requirements.txt": b"\xef\xbb\xbfnumpy==1.26.4\n"}, "artifacts/requirements.txt", "requirements.txt"),
        ({"requirements.txt": b"numpy\n"}, None, None),
        ({"uv.lock": b"lock", "requirements.txt": b"numpy==1.26.4\n"}, "artifacts/uv.lock", "uv.lock"),
        ({"uv.lock": b"one", "pixi.lock": b"two"}, None, None),
        ({"uv.lock": b"same", "env/uv.lock": b"same"}, "artifacts/uv.lock", "uv.lock"),
        ({"environment.yml": b"channels: []\n"}, None, None),
    ],
)
def test_import_detects_a_single_environment_lock(
    svc: ExperimentService,
    tmp_path: Path,
    files: dict[str, bytes],
    dest: str | None,
    chosen: str | None,
) -> None:
    src = make_source(tmp_path / "locks", run={"exit_code": 0})
    for rel, data in files.items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    out = svc.import_run(src)
    record = svc.run_record(out.run.id)
    assert record is not None
    if dest is None:
        assert record.provenance.env_lock_path is None and record.provenance.env_lock_sha256 is None
        assert not any(w.startswith("env_lock_detected:") for w in out.warnings)
    else:
        assert chosen is not None
        assert record.provenance.env_lock_path == dest
        assert record.provenance.env_lock_sha256 == hashlib.sha256(files[chosen]).hexdigest()
        assert f"env_lock_detected:{dest}" in out.warnings


def test_lock_detected_without_run_json(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "no-json")
    (src / "uv.lock").write_bytes(b"lock")
    out = svc.import_run(src)
    assert "no_run_json" in out.warnings and "env_lock_detected:artifacts/uv.lock" in out.warnings
    record = svc.run_record(out.run.id)
    assert record is not None and record.provenance.env_lock_path == "artifacts/uv.lock"
    assert record.provenance.env_lock_sha256 == LOCK_SHA


@pytest.mark.parametrize(
    ("run", "expected_sha", "expected_path"),
    [
        ({"env_lock_sha256": SHA}, SHA, None),
        ({"env_lock_sha256": "nothex"}, None, None),
        ({"env_lock": "uv.lock"}, None, None),
        (
            {"spec": {"argv": ["python", "train.py"], "env_lock": {"path": "env/uv.lock", "sha256": SHA}}},
            None,
            None,
        ),
        ({"env_lock_path": "uv.lock"}, LOCK_SHA, "uv.lock"),
        ({"env_lock_path": "missing.lock"}, None, "missing.lock"),
        ({"env_lock_path": "deps.freeze"}, hashlib.sha256(b"freeze").hexdigest(), "deps.freeze"),
    ],
)
def test_run_json_env_lock_wins_over_detection(
    svc: ExperimentService, tmp_path: Path, run: dict[str, Any], expected_sha: str | None, expected_path: str | None
) -> None:
    src = make_source(tmp_path / "said", run=run)
    (src / "uv.lock").write_bytes(b"lock")
    (src / "deps.freeze").write_bytes(b"freeze")
    out = svc.import_run(src)
    assert not any(w.startswith("env_lock_detected:") for w in out.warnings)
    record = svc.run_record(out.run.id)
    assert record is not None
    assert record.provenance.env_lock_sha256 == expected_sha
    assert record.provenance.env_lock_path == expected_path
    if run.get("env_lock_sha256") == "nothex":
        assert "invalid_field:env_lock_sha256" in out.warnings
    if isinstance(run.get("env_lock"), str):
        assert record.extra["env_lock"] == "uv.lock"
    if "spec" in run:
        assert record.spec is not None and record.spec.env_lock is not None


def test_import_without_provenance_is_partial(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "bare")
    out = svc.import_run(src, title="Quick try")
    assert out.run.provenance == "partial" and "provenance_partial" in out.warnings
    assert "no_run_json" in out.warnings
    assert "git_commit" in out.run.missing_provenance and "exit_code" in out.run.missing_provenance
    assert out.run.status == "unknown"


def test_ledger_entries(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_source(
        tmp_path / "s",
        run={"seed": 7},
        metrics=[
            {"name": "bleu", "value": 30.1, "split": "test", "seed": 7, "unit": "BLEU", "step": 100},
            {"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "unit": "BLEU", "step": 200},
            {"name": "bleu", "value": 29.0, "split": "dev"},
            {"name": "nan", "value": float("nan")},
            {"name": "flag", "value": True},
            "not an object",
        ],
    )
    (src / "metrics.json").write_text(
        json.dumps({"metrics": {"bleu": {"value": 32.0, "split": "dev"}}}), "utf-8"
    )
    out = svc.import_run(src, title="MT")
    assert out.ledger_entries == 2
    entries = svc.ledger(run_id=out.run.id)
    by = {(e.name, e.split): e for e in entries}
    test = by[("bleu", "test")]
    assert (test.value, test.unit, test.seed, test.step) == (31.5, "BLEU", 7, 200)
    assert test.source.file == f"{out.run.dir}/metrics.jsonl" and test.source.line == 2
    assert len(test.source.sha256) == 64 and test.origin == "import" and test.import_id == out.run.import_id
    dev = by[("bleu", "dev")]
    assert dev.value == 32.0 and dev.source.file.endswith("metrics.json") and dev.source.key == "bleu"
    assert any(w.startswith("metrics_skipped:") for w in out.warnings)
    raw = (workspace.paths.results / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(raw) == 2 and all(json.loads(line)["run_id"] == out.run.id for line in raw)


def test_existing_experiment_points_and_ids(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path
) -> None:
    from orange_core.points.service import PointService

    point = PointService(workspace).add_user_point("Rank matters for LoRA")
    first = svc.import_run(make_source(tmp_path / "a"), title="Sweep", point_id=point.id.lower())
    assert first.run.point_id == point.id and first.experiment.point_id == point.id
    second = svc.import_run(make_source(tmp_path / "b"), experiment_id="e1")
    assert not second.experiment_created and second.run.id == "R0002" and second.run.point_id == point.id
    assert svc.get_experiment("E0001").run_ids == ("R0001", "R0002")
    assert [r.id for r in svc.list_runs(point_id=point.id)] == ["R0002", "R0001"]
    with pytest.raises(ExperimentNotFound):
        svc.import_run(make_source(tmp_path / "c"), experiment_id="E0099")
    with pytest.raises(ExperimentPointNotFound):
        svc.import_run(make_source(tmp_path / "d"), point_id="P0099")
    other = PointService(workspace).add_user_point("Another idea")
    with pytest.raises(ExperimentPointMismatch):
        svc.import_run(make_source(tmp_path / "e"), experiment_id="E0001", point_id=other.id)
    # a CJK title gives a directory named by the id only
    cjk = svc.import_run(make_source(tmp_path / "f"), title="低秩适配实验")
    assert cjk.experiment.dir == "experiments/E0002" and cjk.experiment.title == "低秩适配实验"


def test_marks_and_citability(svc: ExperimentService, tmp_path: Path) -> None:
    out = svc.import_run(make_source(tmp_path / "a"), title="X", mark="for_paper", mark_reason="main table")
    run = out.run
    assert run.mark.value == "for_paper" and run.mark_reason == "main table" and run.citable
    assert svc.list_runs(mark="for_paper") == [run]
    with pytest.raises(ConflictError):
        svc.mark_run(run.id, "none", expected_revision=run.revision + 5)
    run = svc.mark_run(run.id, "none", expected_revision=run.revision)
    assert run.mark.value == "none"
    with pytest.raises(RunVoidReasonRequired):
        svc.mark_run(run.id, "void")  # a reason is required
    with pytest.raises(InvalidRunMark):
        svc.mark_run(run.id, "maybe")
    run = svc.mark_run(run.id, "void", reason="data leak in the test split")
    assert not run.citable and run.mark.value == "void"
    with pytest.raises(RunVoidFinal):
        svc.mark_run(run.id, "for_paper")
    with pytest.raises(RunNotCitable):
        svc.assert_citable(run.id)
    assert svc.ledger(citable_only=True) == [] and len(svc.ledger()) == 2
    with pytest.raises(InvalidRunMark):
        svc.import_run(make_source(tmp_path / "b"), mark="void")
    with pytest.raises(RunNotFound):
        svc.mark_run("R0099", "for_paper")


def test_state_survives_a_replay(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    out = svc.import_run(make_source(tmp_path / "a"), title="Replay")
    svc.mark_run(out.run.id, "for_paper")
    root = workspace.root
    workspace.close()
    with open_workspace(root, register=False) as again:
        svc2 = ExperimentService(again)
        run = svc2.get_run("R0001")
        assert run.mark.value == "for_paper" and run.ledger_count == 2
        assert again.state.experiments.max_run_number == 1
        nxt = svc2.import_run(make_source(tmp_path / "b"), title="Next")
        assert nxt.run.id == "R0002" and nxt.experiment.id == "E0002"
        assert {r["id"] for r in again.query_entities("run")} == {"R0001", "R0002"}


# --- path safety and limits ---------------------------------------------------------------------


def test_symlink_escape_aborts(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_source(tmp_path / "evil")
    secret = tmp_path / "secret.txt"
    secret.write_text("private", encoding="utf-8")
    os.symlink(secret, src / "artifacts" / "innocent.txt")
    with pytest.raises(RunImportSymlinkEscape) as exc:
        svc.import_run(src)
    assert exc.value.details["path"] == "artifacts/innocent.txt"
    os.unlink(src / "artifacts" / "innocent.txt")
    os.symlink(tmp_path, src / "linked-dir")
    with pytest.raises(RunImportSymlinkEscape):
        svc.import_run(src)
    staging = workspace.paths.cache_dir / "staging"
    assert svc.list_runs() == [] and (not staging.exists() or not list(staging.iterdir()))


def test_inner_symlinks_and_junk_are_skipped(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path
) -> None:
    src = make_source(tmp_path / "ok")
    os.symlink(src / "stdout.log", src / "artifacts" / "latest.log")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (src / ".DS_Store").write_bytes(b"x")
    os.mkfifo(src / "pipe")
    # link loops point nowhere: skipped, not a crash
    os.symlink("loopy", src / "loopy")
    os.symlink("d2", src / "d1")
    os.symlink("d1", src / "d2")
    out = svc.import_run(src)
    assert "symlink_skipped:artifacts/latest.log" in out.warnings and "dir_skipped:.git" in out.warnings
    assert {"symlink_skipped:loopy", "symlink_skipped:d1", "symlink_skipped:d2"} <= set(out.warnings)
    assert "special_file_skipped:pipe" in out.warnings
    files = {p.name for p in (workspace.root / out.run.dir).rglob("*")}
    assert "latest.log" not in files and "HEAD" not in files and ".DS_Store" not in files


@pytest.mark.parametrize(
    ("limits", "what"),
    [
        (ImportLimits(max_files=2), "files"),
        (ImportLimits(max_total_bytes=50), "total"),
        (ImportLimits(max_file_bytes=10), "file"),
        (ImportLimits(max_meta_file_bytes=5), "file"),
        (ImportLimits(max_ledger_entries=1), "metrics"),
    ],
)
def test_limits(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path, limits: ImportLimits, what: str
) -> None:
    with pytest.raises(RunImportTooLarge) as exc:
        svc.import_run(make_source(tmp_path / "big"), limits=limits)
    assert exc.value.details["what"] == what and exc.value.http_status == 413
    assert svc.list_runs() == [] and svc.list_experiments() == []
    staging = workspace.paths.cache_dir / "staging"
    assert not staging.exists() or not list(staging.iterdir())


def test_invalid_paths(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    reasons = {}
    for raw in ("relative/path", str(tmp_path / "missing"), str(make_source(tmp_path / "f") / "stdout.log")):
        with pytest.raises(RunImportPathInvalid) as exc:
            svc.import_run(raw)
        reasons[raw] = exc.value.details["reason"]
    assert sorted(reasons.values()) == ["not_absolute", "not_directory", "not_found"]
    for inside in (workspace.root, workspace.paths.dot_orange, workspace.paths.experiments):
        with pytest.raises(RunImportPathInvalid):
            svc.import_run(inside)
    with pytest.raises(RunImportPathInvalid) as exc:
        svc.import_run(tmp_path)  # contains the workspace
    assert exc.value.details["reason"] == "contains_workspace"
    empty = tmp_path / "empty"
    (empty / "artifacts").mkdir(parents=True)
    (empty / "artifacts" / "x.bin").write_bytes(b"1")
    with pytest.raises(RunImportInvalid):
        svc.import_run(empty)


def test_lenient_run_json(svc: ExperimentService, tmp_path: Path) -> None:
    bad = {
        "git_commit": "not hex!",
        "config_sha256": "short",
        "exit_code": "zero",
        "seeds": ["a"],
        "hardware": {"cpus": "many", "gpus": [{"name": "x" * 500}]},
        "started_at": "yesterday",
        "status": "succeeded",
        "run_id": "their-own-id",
        "provenance": {"trace_id": "t-1"},
    }
    out = svc.import_run(make_source(tmp_path / "s", run=bad))
    warnings = set(out.warnings)
    assert {"invalid_field:git_commit", "invalid_field:config_sha256", "invalid_field:exit_code"} <= warnings
    assert {"invalid_field:seeds", "invalid_field:hardware"} <= warnings
    record = svc.run_record(out.run.id)
    assert record is not None and record.run_id == "R0001" and record.status == "succeeded"
    assert record.provenance.trace_id == "t-1" and record.started_at is None
    assert record.extra["original"] == {"run_id": "their-own-id"}
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "run.json").write_text("{not json", encoding="utf-8")
    out = svc.import_run(tmp_path / "t")
    assert "run_json_unreadable" in out.warnings and out.run.provenance == "partial"


def test_ledger_is_append_only_and_ignores_uncommitted_imports(
    svc: ExperimentService, tmp_path: Path
) -> None:
    out = svc.import_run(make_source(tmp_path / "a"))
    path = svc.ledger_path
    stray = LedgerEntry(
        id="led_x",
        run_id=out.run.id,
        experiment_id="E0001",
        import_id="imp_never_committed",
        name="acc",
        value=0.99,
        source=LedgerSource(file="x", sha256=SHA),
        imported_at=out.run.imported_at,  # type: ignore[arg-type]
    )
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"partial": tr')  # a writer died mid-line
    append_entries(path, [stray])
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[-2] == '{"partial": tr' and json.loads(lines[-1])["id"] == "led_x"
    assert len(list(read_ledger(path))) == 3  # everything that parses
    assert [e.value for e in svc.ledger()] == [0.8, 0.6]  # only entries of committed imports


def test_read_only_workspace_copies_nothing(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.errors import ReadOnlyWorkspace

    workspace.read_only = True
    try:
        with pytest.raises(ReadOnlyWorkspace):
            svc.import_run(make_source(tmp_path / "a"))
    finally:
        workspace.read_only = False
    assert not (workspace.paths.cache_dir / "staging").exists()


# --- robustness (review findings) ---------------------------------------------------------------


def test_oversized_run_json_values_become_warnings(svc: ExperimentService, tmp_path: Path) -> None:
    run = {
        "notes": "n" * 25_000,
        "command": ["x"] * 5_000,
        "labels": {f"k{i}": i for i in range(100)},
        "exit_code": 0,
    }
    out = svc.import_run(make_source(tmp_path / "big-notes", run=run))
    assert {"notes_truncated", "invalid_field:command", "labels_truncated"} <= set(out.warnings)
    record = svc.run_record(out.run.id)
    assert record is not None and record.notes is not None and len(record.notes) == 20_000
    assert record.command is None and len(record.labels) == 64 and record.exit_code == 0
    # not a string / not a list: dropped with a warning, the import still succeeds
    out = svc.import_run(make_source(tmp_path / "odd", run={"notes": {"a": 1}, "labels": "x", "command": 5}))
    assert {"invalid_field:notes", "invalid_field:labels", "invalid_field:command"} <= set(out.warnings)


def test_deeply_nested_json_is_unreadable_not_a_crash(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "deep", metrics=[{"acc": 0.5}])
    (src / "run.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    with open(src / "metrics.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"a": ' + "[" * 200_000 + "]" * 200_000 + "}\n")
    out = svc.import_run(src)
    assert "run_json_unreadable" in out.warnings and out.run.metrics == {"acc": 0.5}


def test_name_collisions_are_renamed(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_source(tmp_path / "clash")
    (src / "x.txt").write_text("root", encoding="utf-8")
    (src / "artifacts" / "x.txt").write_text("artifact", encoding="utf-8")
    (src / "ckpt").write_text("a file named like a folder below", encoding="utf-8")
    (src / "artifacts" / "ckpt").mkdir()
    (src / "artifacts" / "ckpt" / "last.pt").write_text("weights", encoding="utf-8")
    out = svc.import_run(src)
    run_dir = workspace.root / out.run.dir
    # files that keep their own name win; the moved ones go to artifacts/_renamed/
    assert (run_dir / "artifacts" / "x.txt").read_text(encoding="utf-8") == "artifact"
    assert (run_dir / "artifacts" / "_renamed" / "x.txt").read_text(encoding="utf-8") == "root"
    assert (run_dir / "artifacts" / "ckpt" / "last.pt").read_text(encoding="utf-8") == "weights"
    assert (run_dir / "artifacts" / "_renamed" / "ckpt").read_text(encoding="utf-8").startswith("a file")
    assert {"renamed:artifacts/_renamed/x.txt", "renamed:artifacts/_renamed/ckpt"} <= set(out.warnings)
    record = svc.run_record(out.run.id)
    assert record is not None and "artifacts/_renamed/x.txt" in {f.path for f in record.files}


def test_names_that_differ_only_in_case_do_not_collide(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "case")
    (src / "artifacts" / "Model.bin").write_bytes(b"1")
    try:
        (src / "artifacts" / "model.bin").write_bytes(b"2")
    except OSError:
        pytest.skip("cannot create the second name")
    if len({p.name for p in (src / "artifacts").iterdir()} & {"Model.bin", "model.bin"}) < 2:
        pytest.skip("this file system is case-insensitive")
    out = svc.import_run(src)
    assert any(w.startswith("renamed:artifacts/_renamed/") for w in out.warnings)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_unreadable_file_or_folder_is_a_typed_error(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "locked")
    secret = src / "artifacts" / "private.bin"
    secret.write_bytes(b"x")
    secret.chmod(0)
    try:
        with pytest.raises(RunImportPathInvalid) as exc:
            svc.import_run(src)
        assert exc.value.details == {"path": "artifacts/private.bin", "reason": "unreadable"}
    finally:
        secret.chmod(0o600)
    locked_dir = src / "plots"
    locked_dir.chmod(0)
    try:
        with pytest.raises(RunImportPathInvalid) as exc:
            svc.import_run(src)
        assert exc.value.details == {"path": "plots", "reason": "unreadable"}
    finally:
        locked_dir.chmod(0o755)
    assert svc.list_runs() == []


def test_disk_full_is_a_typed_error(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins
    import errno

    from orange_core.experiments import RunImportStorageFailed
    from orange_core.experiments import importer as importer_mod

    class Full:
        def __init__(self, fh: Any) -> None:
            self.fh = fh

        def write(self, data: bytes) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

        def __enter__(self) -> Full:
            return self

        def __exit__(self, *exc: object) -> None:
            self.fh.close()

    def full_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = builtins.open(path, mode, *args, **kwargs)
        return Full(fh) if mode == "xb" else fh

    monkeypatch.setattr(importer_mod, "open", full_open, raising=False)
    with pytest.raises(RunImportStorageFailed) as exc:
        svc.import_run(make_source(tmp_path / "a"))
    assert exc.value.details == {"reason": "no_space"} and exc.value.http_status == 507
    assert svc.list_runs() == []
    staging = workspace.paths.cache_dir / "staging"
    assert not staging.exists() or not list(staging.iterdir())


def test_files_changed_after_the_scan_are_refused(tmp_path: Path) -> None:
    from orange_core.experiments.importer import copy_files, scan_source

    src = make_source(tmp_path / "race")
    secret = tmp_path / "id_ed25519"
    secret.write_text("PRIVATE KEY", encoding="utf-8")
    scan = scan_source(src, ImportLimits())
    # swapped for a link to a file outside the folder after the scan
    target = src / "artifacts" / "model.safetensors"
    target.unlink()
    os.symlink(secret, target)
    dest = tmp_path / "dest-1"
    dest.mkdir()
    with pytest.raises(RunImportPathInvalid) as exc:
        copy_files(scan, dest)
    assert exc.value.details == {"path": "artifacts/model.safetensors", "reason": "changed"}
    assert not any("PRIVATE" in p.read_text("utf-8", "replace") for p in dest.rglob("*") if p.is_file())
    # replaced by another file (new inode), and a log that is still growing
    for change in ("replace", "grow"):
        src2 = make_source(tmp_path / f"race-{change}")
        scan = scan_source(src2, ImportLimits())
        log_file = src2 / "stdout.log"
        if change == "replace":
            tmp = src2 / "new.log"
            tmp.write_text(log_file.read_text(encoding="utf-8"), encoding="utf-8")
            os.replace(tmp, log_file)
        else:
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("epoch 3\n")
        dest = tmp_path / f"dest-{change}"
        dest.mkdir()
        with pytest.raises(RunImportPathInvalid) as exc:
            copy_files(scan, dest)
        assert exc.value.details["reason"] == "changed"


def test_importing_the_same_files_twice(svc: ExperimentService, workspace: Workspace, tmp_path: Path) -> None:
    from orange_core.experiments import RunAlreadyImported

    src = make_source(tmp_path / "retry", run=COMPLETE_RUN)
    first = svc.import_run(src, title="Retry")
    ledger_lines = len(svc.ledger())
    with pytest.raises(RunAlreadyImported) as exc:
        svc.import_run(src, title="Retry")  # e.g. the client timed out and the user tried again
    assert exc.value.details == {"run": first.run.id, "experiment": first.experiment.id}
    assert exc.value.http_status == 409
    assert [r.id for r in svc.list_runs()] == [first.run.id] and len(svc.ledger()) == ledger_lines
    # a copy of the folder elsewhere is the same evidence
    copy = tmp_path / "copy-of-retry"
    import shutil

    shutil.copytree(src, copy)
    with pytest.raises(RunAlreadyImported):
        svc.import_run(copy)
    second = svc.import_run(copy, allow_duplicate=True)
    assert f"duplicate_of:{first.run.id}" in second.warnings and second.run.id == "R0002"
    # a void run's files may be imported again (the documented way to undo a void)
    svc.mark_run(first.run.id, "void", reason="wrong split")
    svc.mark_run(second.run.id, "void", reason="duplicate")
    third = svc.import_run(src)
    assert third.run.id == "R0003" and not any(w.startswith("duplicate_of:") for w in third.warnings)
    # the fingerprint survives a replay
    root = workspace.root
    workspace.close()
    with open_workspace(root, register=False) as again:
        with pytest.raises(RunAlreadyImported):
            ExperimentService(again).import_run(src)


def test_ledger_seed_comes_from_run_json_when_the_metric_has_none(
    svc: ExperimentService, tmp_path: Path
) -> None:
    src = make_source(
        tmp_path / "seeded",
        run={"seed": 3},
        metrics=[{"name": "acc", "value": 0.7}, {"name": "f1", "value": 0.5, "seed": 9}],
    )
    out = svc.import_run(src)
    assert {(e.name, e.seed) for e in svc.ledger(run_id=out.run.id)} == {("acc", 3), ("f1", 9)}
    # several different seeds: no single seed to fill in
    src = make_source(tmp_path / "multi", run={"seeds": {"torch": 1, "numpy": 2}}, metrics=[{"acc": 0.1}])
    out = svc.import_run(src)
    assert [(e.name, e.seed) for e in svc.ledger(run_id=out.run.id)] == [("acc", None)]
    # the same value under several names is one seed
    src = make_source(tmp_path / "same", run={"seeds": {"torch": 5, "numpy": 5}}, metrics=[{"acc": 0.2}])
    out = svc.import_run(src)
    assert [(e.name, e.seed) for e in svc.ledger(run_id=out.run.id)] == [("acc", 5)]


def test_empty_hardware_is_missing_provenance(svc: ExperimentService, tmp_path: Path) -> None:
    complete = {**COMPLETE_RUN, "hardware": {}}
    out = svc.import_run(make_source(tmp_path / "hw-empty", run=complete))
    assert out.run.provenance == "partial" and out.run.missing_provenance == ("hardware",)
    only_host = {**COMPLETE_RUN, "hardware": {"hostname": "gpu-box", "bogus": 1}}
    out = svc.import_run(make_source(tmp_path / "hw-host", run=only_host))
    assert out.run.missing_provenance == ("hardware",)


def test_invalid_list_filters_are_errors(svc: ExperimentService, tmp_path: Path) -> None:
    out = svc.import_run(make_source(tmp_path / "no-point"))
    assert out.run.point_id is None
    with pytest.raises(ExperimentPointNotFound):
        svc.list_runs(point_id="garbage")
    with pytest.raises(ExperimentNotFound):
        svc.list_runs(experiment_id="garbage")
    with pytest.raises(InvalidRunMark):
        svc.list_runs(mark="maybe")
    assert svc.list_runs(point_id="P0099") == [] and svc.list_runs(experiment_id="E0099") == []
    assert [r.id for r in svc.list_runs(experiment_id="e1")] == [out.run.id]


def test_destination_plan_without_a_file_system(tmp_path: Path) -> None:
    from orange_core.experiments.importer import ScannedFile, _plan_destinations

    def f(rel: str) -> ScannedFile:
        return ScannedFile(rel, tmp_path / rel, 1)

    warnings: list[str] = []
    nfd = "artifacts/café.txt"  # "café" decomposed (macOS) vs composed
    planned = _plan_destinations(
        [f("Run.JSON"), f("run.json"), f("artifacts/Model.bin"), f("artifacts/model.bin"),
         f("artifacts/café.txt"), f(nfd), f("x"), f("artifacts/x")],
        warnings,
    )  # fmt: skip
    dest = {p.rel: p.dest for p in planned}
    assert dest["run.json"] == "run.source.json"
    assert dest["Run.JSON"] == "artifacts/Run.JSON"  # never Orange's own run.json
    assert dest["artifacts/Model.bin"] == "artifacts/Model.bin"
    assert dest["artifacts/model.bin"] == "artifacts/_renamed/artifacts/model.bin"
    assert dest["artifacts/café.txt"] == "artifacts/café.txt"
    assert dest[nfd] == f"artifacts/_renamed/{nfd}"
    assert dest["artifacts/x"] == "artifacts/x" and dest["x"] == "artifacts/_renamed/x"
    assert len(set(dest.values())) == len(dest) and len(warnings) == 3


def test_pinned_requirements_with_a_bom_is_detected(svc: ExperimentService, tmp_path: Path) -> None:
    src = make_source(tmp_path / "bom", run={"exit_code": 0})
    (src / "requirements.txt").write_bytes(b"\xef\xbb\xbfnumpy==1.26.4\n")
    out = svc.import_run(src)
    assert "env_lock_detected:artifacts/requirements.txt" in out.warnings


@pytest.mark.parametrize(
    ("run_json", "sha", "path"),
    [
        # an explicit null next to the nested form says nothing: the nested hash is what run.json says
        ({"env_lock_sha256": None, "env_lock": {"path": "uv.lock", "sha256": SHA}}, SHA, "uv.lock"),
        # a hash under a name Orange does not know: nothing is filled in or detected
        ({"env_lock": {"hash": SHA}}, None, None),
        ({"env_lock": {"path": "uv.lock", "hash": SHA}}, None, "uv.lock"),
        ({"env_lock": {}}, LOCK_SHA, "artifacts/uv.lock"),
        # … whatever level or spelling the null is on
        ({"provenance": {"env_lock_sha256": SHA}, "env_lock_sha256": None}, SHA, None),
        ({"provenance": {"env_lock": {"path": "uv.lock", "sha256": SHA}}, "env_lock": None}, SHA, "uv.lock"),
        ({"env_lock_hash": SHA, "env_lock_sha256": None}, SHA, None),
        ({"env_lock_sha256": None, "env_lock_hash": SHA}, SHA, None),
        ({"provenance": {"env_lock_hash": SHA}}, SHA, None),
    ],
)
def test_an_unclear_env_lock_is_never_replaced(
    svc: ExperimentService, tmp_path: Path, run_json: dict[str, Any], sha: str | None, path: str | None
) -> None:
    src = tmp_path / "unclear"
    src.mkdir()
    (src / "uv.lock").write_bytes(b"lock")
    (src / "metrics.json").write_text('{"acc": 1}')
    (src / "run.json").write_text(json.dumps({"exit_code": 0, **run_json}))
    out = svc.import_run(src)
    record = svc.run_record(out.run.id)
    assert record is not None
    assert (record.provenance.env_lock_sha256, record.provenance.env_lock_path) == (sha, path)


@pytest.mark.parametrize("raw", ['{"env_lock_sha256": "aaa', '["not an object"]'])
def test_an_unreadable_run_json_detects_no_lock(svc: ExperimentService, tmp_path: Path, raw: str) -> None:
    src = tmp_path / "corrupt"
    src.mkdir()
    (src / "uv.lock").write_bytes(b"lock")
    (src / "metrics.json").write_text('{"acc": 1}')
    (src / "run.json").write_text(raw)
    out = svc.import_run(src)
    record = svc.run_record(out.run.id)
    assert record is not None and record.provenance.env_lock_sha256 is None
    assert not any(w.startswith("env_lock_detected") for w in out.warnings)


@pytest.mark.parametrize(
    ("times", "check", "warnings"),
    [
        ({"started_at": "2027-01-02T09:00:00Z"}, "zoned", []),
        ({"started_at": "2027-01-02T09:00:00+08:00"}, "zoned", []),
        ({"started_at": 1798880400}, "zoned", []),
        ({"started_at": "2027-01-02T09:00:00"}, "no_zone", ["time_without_zone"]),
        # a local time of UTC+8 with a false Z
        ({"started_at": "2027-01-03T18:00:00Z"}, "impossible", ["start_after_import"]),
        ({"started_at": "2027-01-03T11:00:00Z", "ended_at": "2027-01-03T20:00:00Z"}, "impossible", ["start_after_import"]),
        # a local time without a zone may be up to 14 hours ahead
        ({"started_at": "2027-01-04T01:00:00"}, "no_zone", ["time_without_zone"]),
        ({"started_at": "2027-01-04T03:00:00"}, "impossible", ["time_without_zone", "start_after_import"]),
        # the day alone, or the day and the hour
        ({"started_at": "2027-01-02"}, "date_only", ["start_without_time"]),
        ({"started_at": "20270102", "ended_at": "2027-01-03"}, "date_only", ["start_without_time"]),
        ({"started_at": "2027-01-02T09Z"}, "date_only", ["start_without_time"]),
        ({"started_at": "2027-01-02 09"}, "date_only", ["start_without_time"]),
        ({"started_at": "2027-01-02T09-08:00"}, "date_only", ["start_without_time"]),
        ({"started_at": "2027-01-02T09:00Z"}, "zoned", []),
        ({"started_at": "20270102T0900"}, "no_zone", ["time_without_zone"]),
        # time.perf_counter() and time.monotonic() do not count from 1970
        ({"started_at": 12345.6}, "impossible", ["start_too_early"]),
        ({"started_at": 0, "ended_at": 60}, "impossible", ["start_too_early"]),
        ({"ended_at": "2027-01-05T20:00:00Z"}, None, []),
        ({}, None, []),
    ],
)  # fmt: skip
def test_a_start_without_zone_and_a_start_after_the_import_are_reported(
    svc: ExperimentService, workspace: Workspace, tmp_path: Path, times: dict[str, Any], check: str | None, warnings: list[str]
) -> None:
    with frozen_clock(datetime(2027, 1, 3, 12, tzinfo=UTC)):
        outcome = svc.import_run(make_source(tmp_path / "results", run={"exit_code": 0, **times}))
    known = ("time_without_zone", "start_without_time", "start_after_import", "start_too_early")
    assert [w for w in outcome.warnings if w in known] == warnings
    assert outcome.run.start_check == check
    event = next(event for event in workspace.events.iter_events() if event.type == "run.imported")
    assert event.data.get("start_check") == check and ("start_check" in event.data) is (check is not None)
    assert outcome.run.imported_seq == event.seq
