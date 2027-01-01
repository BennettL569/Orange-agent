"""Acceptance: the user guides' ``write_run_json`` helper produces a complete run whose lock is exported.

The only ```` ```python ```` block of each guide is executed in a temporary git project (clean and dirty
tree), the run folder is imported and exported, and both guides must hold the same code.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.repro import build_repro
from orange_core.workspace import Workspace

ROOT = Path(__file__).parents[4]
LANGS = ["en", "zh-CN"]
LOCK = b"# uv lock\n"


def _guide_code(lang: str) -> str:
    text = (ROOT / "docs" / "user-guide" / f"{lang}.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    assert len(blocks) == 1, f"the {lang} guide must hold exactly one python block"
    return blocks[0]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("dirty", [False, True])
def test_user_guide_helper_imports_complete_and_exports_the_lock(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, dirty: bool
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".gitignore").write_text("out/\n", encoding="utf-8")
    (project / "uv.lock").write_bytes(LOCK)
    (project / "config.yaml").write_text("lr: 0.1\n", encoding="utf-8")
    (project / "data").mkdir()
    (project / "data" / "MANIFEST.sha256").write_text("abc  data/raw/x\n", encoding="utf-8")
    (project / "out").mkdir()
    (project / "out" / "metrics.json").write_text('{"acc": 0.9}\n', encoding="utf-8")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "init")
    if dirty:
        (project / "config.yaml").write_text("lr: 0.2\n", encoding="utf-8")
    monkeypatch.chdir(project)
    ns: dict[str, Any] = {}
    exec(compile(_guide_code(lang), f"user-guide-{lang}", "exec"), ns)
    ns["write_run_json"]("out", seed=1, started=1700000000.0, config="config.yaml")

    out = ExperimentService(workspace).import_run(project / "out", title="Guide")
    assert out.run.provenance == "complete" and out.run.missing_provenance == ()
    record = ExperimentService(workspace).run_record(out.run.id)
    assert record is not None and record.provenance_status == "complete"
    assert record.provenance.git_dirty is dirty
    assert out.run.labels == {}  # no experiment plan, no labels

    pkg = build_repro(workspace, runs=[out.run.id])
    run = pkg.manifest.runs[0]
    assert run.env_lock == "match" and run.env_lock_file is not None
    assert pkg.files[run.env_lock_file] == LOCK
    assert f"`{run.env_lock_file}`" in pkg.files["README.md"].decode("utf-8")


def _ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> Any:
    """The helper of the guide, in a small git project with the files it reads."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    (tmp_path / "uv.lock").write_bytes(LOCK)
    (tmp_path / "config.yaml").write_text("lr: 0.1\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "MANIFEST.sha256").write_text("abc  data/raw/x\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    monkeypatch.chdir(tmp_path)
    ns: dict[str, Any] = {}
    exec(compile(_guide_code(lang), f"user-guide-{lang}", "exec"), ns)
    return ns["write_run_json"]


@pytest.mark.parametrize("lang", LANGS)
def test_user_guide_helper_creates_a_missing_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    _ready(tmp_path, monkeypatch, lang)("new/folder", seed=1, started=1700000000.0, config="config.yaml")
    assert (tmp_path / "new" / "folder" / "run.json").is_file()


@pytest.mark.parametrize("lang", LANGS)
def test_user_guide_helper_names_the_row_of_the_experiment_plan(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    write_run_json = _ready(tmp_path, monkeypatch, lang)
    about = {"seed": 1, "started": 1700000000.0, "config": "config.yaml"}
    write_run_json("one", **about, plan="Dense | \"official\"", dataset="CIFAR-100")
    write_run_json("two", **about, plan="without the gate")
    service = ExperimentService(workspace)
    labels = [service.import_run(tmp_path / name, title="Guide").run.labels for name in ("one", "two")]
    assert labels == [{"plan": 'Dense | "official"', "dataset": "CIFAR-100"}, {"plan": "without the gate"}]


def test_both_guides_hold_the_same_code() -> None:
    assert _guide_code("en") == _guide_code("zh-CN")
