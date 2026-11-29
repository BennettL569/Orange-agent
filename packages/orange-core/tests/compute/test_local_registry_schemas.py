"""``local`` backend, plugin registry (entry points ``orange.compute_backends``) and exported schemas."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from orange_core.compute import (
    ENTRY_POINT_GROUP,
    BackendPluginFailed,
    CheckReport,
    ComputeBackend,
    DescriptorBackend,
    ExecutionNotAvailable,
    LocalBackend,
    RunSpec,
    UnknownBackendKind,
    available_kinds,
    check_backend,
    create_backend,
    get_backend,
    register_kind,
    save_backend,
    unregister_kind,
)
from orange_core.compute import local as local_mod
from orange_core.compute._proc import ProcResult
from orange_core.compute.backend import BackendInfo
from orange_core.config import AppConfig, ComputeBackendConfig

REPO = Path(__file__).resolve().parents[4]

# --- local --------------------------------------------------------------------------------------


def test_local_check_reports_this_machine() -> None:
    report = LocalBackend().check()
    assert report.ok and report.reachable and report.backend_id == "local"
    assert report.cpus == os.cpu_count() and report.python
    assert report.memory_gb is None or report.memory_gb > 0
    with pytest.raises(ExecutionNotAvailable):
        LocalBackend().submit(RunSpec(argv=["python", "-V"]), run_id="R0001")
    info = LocalBackend().describe()
    assert info.builtin and not info.capabilities.remote and info.execution == "planned"


def test_local_check_finds_nvidia_gpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    smi = bindir / "nvidia-smi"
    smi.write_text("#!/bin/sh\necho 'NVIDIA GeForce RTX 4090, 24564 MiB, 560.35.03'\n", encoding="utf-8")
    smi.chmod(smi.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(local_mod, "_apple_gpu", lambda runner: None)
    report = LocalBackend().check()
    assert [(g.name, g.vendor, g.memory_mb) for g in report.gpus] == [
        ("NVIDIA GeForce RTX 4090", "nvidia", 24564)
    ]
    assert report.details["driver"] == "560.35.03"


def test_local_check_apple_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_mod.sys, "platform", "darwin")
    monkeypatch.setattr(local_mod.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(local_mod.shutil, "which", lambda name: None)

    def runner(argv: list[str], timeout: float) -> ProcResult:
        assert argv[-1] in ("machdep.cpu.brand_string", "hw.memsize")
        return ProcResult(0, "Apple M3 Max\n", "")

    report = LocalBackend(runner=runner).check()
    assert [(g.name, g.vendor, g.memory_mb) for g in report.gpus] == [("Apple M3 Max GPU", "apple", None)]


# --- registry -----------------------------------------------------------------------------------


class FakeBackend(DescriptorBackend):
    kind = "fake"

    def __init__(self, backend_id: str, config: ComputeBackendConfig) -> None:
        self.id = backend_id
        self.config = config

    def describe(self) -> BackendInfo:
        return BackendInfo(id=self.id, kind=self.kind, host=self.config.host)

    def check(self) -> CheckReport:
        return CheckReport(backend_id=self.id, kind=self.kind, ok=True, reachable=True, cpus=1)


def test_builtin_kinds_and_errors() -> None:
    kinds = available_kinds()
    assert {"local", "ssh"} <= set(kinds) and kinds["ssh"].builtin
    with pytest.raises(ValueError):
        register_kind("ssh", lambda i, c: FakeBackend(i, c))
    with pytest.raises(UnknownBackendKind) as exc:
        create_backend("x", ComputeBackendConfig(kind="nope", host="h"))
    assert "ssh" in exc.value.details["known"]


def test_registered_kind_is_used_and_must_be_a_backend() -> None:
    register_kind("fake", lambda i, c: FakeBackend(i, c), source="tests")
    try:
        app = save_backend(AppConfig(), "box", {"kind": "fake", "host": "h"})
        backend = get_backend(app, "box")
        assert isinstance(backend, ComputeBackend) and backend.describe().host == "h"
        assert check_backend(app, "box").ok
        register_kind("fake", lambda i, c: object())  # type: ignore[arg-type,return-value]
        with pytest.raises(BackendPluginFailed):
            get_backend(app, "box")
    finally:
        unregister_kind("fake")


def _write_plugin(root: Path, name: str, module_code: str, entry: str) -> None:
    pkg = root / f"{name}.py"
    pkg.write_text(module_code, encoding="utf-8")
    dist = root / f"{name}-0.1.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1\n", encoding="utf-8")
    (dist / "entry_points.txt").write_text(f"[{ENTRY_POINT_GROUP}]\n{entry}\n", encoding="utf-8")


PLUGIN = """
from orange_core.compute import BackendInfo, CheckReport, DescriptorBackend

class ClusterBackend(DescriptorBackend):
    kind = "cluster"

    def __init__(self, backend_id, config):
        self.id = backend_id
        self.partition = (config.model_extra or {}).get("partition")

    def describe(self):
        return BackendInfo(id=self.id, kind=self.kind, plugin="orange_fake_cluster")

    def check(self):
        return CheckReport(backend_id=self.id, kind=self.kind, ok=True, reachable=True,
                           details={"partition": self.partition})

def create_backend(backend_id, config):
    return ClusterBackend(backend_id, config)
"""


def test_entry_point_plugin_is_discovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_plugin(tmp_path, "orange_fake_cluster", PLUGIN, "cluster = orange_fake_cluster:create_backend")
    _write_plugin(tmp_path, "orange_evil", "def f(i, c):\n    raise SystemExit\n", "ssh = orange_evil:f")
    _write_plugin(tmp_path, "orange_broken", "raise ImportError('boom')\n", "broken = orange_broken:f")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        kinds = available_kinds(refresh=True)
        assert kinds["cluster"].available and kinds["cluster"].source == "orange_fake_cluster"
        assert kinds["ssh"].builtin  # a plugin can never replace a built-in kind
        assert not kinds["broken"].available and "boom" in (kinds["broken"].error or "")
        cfg = ComputeBackendConfig.model_validate({"kind": "cluster", "partition": "gpu"})
        report = create_backend("hpc", cfg).check()
        assert report.ok and report.details == {"partition": "gpu"}
        with pytest.raises(BackendPluginFailed):
            create_backend("x", ComputeBackendConfig(kind="broken"))
    finally:
        monkeypatch.undo()
        for mod in ("orange_fake_cluster", "orange_evil", "orange_broken"):
            sys.modules.pop(mod, None)
        available_kinds(refresh=True)


# --- schemas ------------------------------------------------------------------------------------


def _export_module() -> Any:
    spec = importlib.util.spec_from_file_location("export_schemas", REPO / "scripts" / "export_schemas.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exported_schemas_are_up_to_date() -> None:
    assert _export_module().main(["--check"]) == 0


def test_schema_files_validate_examples(tmp_path: Path) -> None:
    module = _export_module()
    assert module.main(["--root", str(tmp_path)]) == 0
    run_schema = json.loads((tmp_path / "compute" / "run.schema.json").read_text(encoding="utf-8"))
    spec_schema = json.loads((tmp_path / "compute" / "run-spec.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(run_schema)
    record = {
        "schema_version": 1,
        "run_id": "R0001",
        "experiment_id": "E0001",
        "provenance": {"git_commit": "abcdef1", "seeds": {"seed": 1}},
        "metrics_summary": {"acc": 0.9},
    }
    jsonschema.validate(record, run_schema)
    jsonschema.validate({"argv": ["python", "train.py"], "cwd": "code"}, spec_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"argv": ["python"], "surprise": 1}, spec_schema)
