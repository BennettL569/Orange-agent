"""Reproduction packages for a paper or for chosen runs."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import itertools
import json
import os
import shutil
import subprocess
import tarfile
import tracemalloc
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import FrozenClock, frozen_clock
from orange_core.datasets import DatasetService
from orange_core.errors import ReadOnlyWorkspace
from orange_core.experiments import ExperimentService
from orange_core.experiments.errors import RunNotCitable
from orange_core.i18n import t
from orange_core.papers import PaperService
from orange_core.plans import PlanService
from orange_core.plans.files import write_plan_files
from orange_core.points.service import PointService
from orange_core.repro import (
    ReproDestinationExists,
    ReproNothingToExport,
    ReproWriteFailed,
    build_repro,
    export_repro,
    find_repro,
)
from orange_core.results import ChartSpec, ResultsService
from orange_core.workspace import Workspace

SHA = "b" * 64


def _git(repo: Path, *args: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": str(repo), "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@x"}  # fmt: skip
    out = subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def runs(workspace: Workspace, tmp_path: Path) -> dict[str, Any]:
    exp = ExperimentService(workspace)

    def source(name: str, metrics: dict[str, float], extra: dict[str, Any] | None = None) -> Path:
        folder = tmp_path / "src" / name
        folder.mkdir(parents=True)
        record = {"exit_code": 0, "seed": 1, "argv": ["python", "train.py", "--name", name],
                  "contract_sha256": SHA, "config_sha256": SHA, "env_lock": {"path": "env/uv.lock", "sha256": SHA},
                  **(extra or {})}  # fmt: skip
        (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
        (folder / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        (folder / "stdout.log").write_text(f"training {name}\n", encoding="utf-8")
        (folder / "cmd.sh").write_text("python train.py\n", encoding="utf-8")
        (folder / "artifacts").mkdir()
        (folder / "artifacts" / "model.bin").write_bytes(b"\x00" * 64)
        return folder

    a = exp.import_run(source("a", {"acc": 0.81, "f1": 0.7}), title="Sweep")
    exp.mark_run(a.run.id, "for_paper")
    b = exp.import_run(source("b", {"acc": 0.86}), experiment_id=a.experiment.id)
    exp.mark_run(b.run.id, "for_paper")
    unused = exp.import_run(source("c", {"acc": 0.5}), experiment_id=a.experiment.id)
    exp.mark_run(unused.run.id, "for_paper")
    void = exp.import_run(source("d", {"acc": 0.99}), experiment_id=a.experiment.id)
    exp.mark_run(void.run.id, "void", reason="leak")
    return {"a": a.run.id, "b": b.run.id, "unused": unused.run.id, "void": void.run.id,
            "experiment": a.experiment.id, "exp_dir": a.experiment.dir}  # fmt: skip


def _paper(workspace: Workspace, runs: dict[str, Any], body: str) -> Any:
    papers = PaperService(workspace)
    paper = papers.create(title="T", experiments=[runs["experiment"]], authors=["Ada Lovelace"])
    section = workspace.root / paper.dir / "sections" / "introduction.tex"
    section.parent.mkdir(parents=True, exist_ok=True)
    section.write_text(body, encoding="utf-8")
    papers.values(paper.id)
    return paper


def test_paper_scope_takes_the_runs_behind_used_keys(workspace: Workspace, runs: dict[str, Any]) -> None:
    a, b = runs["a"], runs["b"]
    ResultsService(workspace).generate_chart(ChartSpec(name="acc", metrics=["acc"], runs=[b]))
    paper = _paper(workspace, runs, (
        "\\section{Introduction}\\label{sec:introduction}\n"
        f"We reach \\ov{{{a}.acc.s1}}.\n"
        "\\begin{figure}[h]\\includegraphics{figures/acc.pdf}\\caption{A.}\\end{figure}\n"
    ))  # fmt: skip
    pkg = build_repro(workspace, paper=paper.id)
    ids = [r.id for r in pkg.manifest.runs]
    assert ids == sorted([a, b])  # a from \ov, b from the figure; the unused for_paper run is not there
    assert runs["unused"] not in ids and runs["void"] not in ids
    assert [(v.key, v.run) for v in pkg.manifest.values] == [(f"{a}.acc.s1", a)]
    files = pkg.all_files()
    assert f"runs/{a}/run.json" in files and f"runs/{a}/ledger.jsonl" in files and f"runs/{a}/cmd.sh" in files
    assert not any("artifacts/" in p for p in files)
    run_a = next(r for r in pkg.manifest.runs if r.id == a)
    assert [x.path for x in run_a.artifacts] == ["artifacts/model.bin"]
    assert run_a.command == ["python", "train.py", "--name", "a"]
    assert (
        "figures/acc.pdf" in files
        and "figures/acc.pdf.provenance.json" in files
        and "figures/acc.svg" in files
    )
    assert "paper/paper.toml" in files and "paper/build.json" in files and "paper/values.json" in files
    assert "data/datasets.json" in files
    exp_dir = workspace.root / runs["exp_dir"]
    run_json = (exp_dir / "runs" / a / "run.json").read_bytes()
    assert files[f"runs/{a}/run.json"] == run_json
    # checksums verify
    lines = files["CHECKSUMS.sha256"].decode("utf-8").splitlines()
    assert len(lines) == len(files) - 1
    for line in lines:
        sha, _, path = line.partition("  ")
        assert hashlib.sha256(files[path]).hexdigest() == sha
    manifest = json.loads(files["manifest.json"])
    assert manifest["format"] == "orange-repro" and manifest["scope"]["paper"] == paper.id
    assert set(manifest["files"]) == set(files) - {"manifest.json", "CHECKSUMS.sha256"}


def test_scripts_in_folders_that_are_never_shared(workspace: Workspace, runs: dict[str, Any]) -> None:
    """A figure's script under references/pdf|parsed (third-party texts), .orange, data/ or a .git folder
    is refused when the figure is registered, and left out of the package (listed in ``excluded``) when a
    provenance file names one anyway."""
    from orange_core.results.errors import ResultsInvalid

    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
    parsed = workspace.root / "references" / "parsed"
    parsed.mkdir(parents=True, exist_ok=True)
    (parsed / "doi_10.1_x.txt").write_text("THIRD-PARTY FULL TEXT", encoding="utf-8")
    figs = workspace.paths.results_figures
    figs.mkdir(parents=True, exist_ok=True)
    (figs / "f1.png").write_bytes(png)
    svc = ResultsService(workspace)
    for script in ("references/parsed/doi_10.1_x.txt", "references/pdf/p.pdf", ".orange/events/x", "data/raw/a.py"):
        with pytest.raises(ResultsInvalid) as refused:
            svc.register_figure("f1.png", generator="code", script=script, runs=[runs["a"]])
        assert refused.value.details["reason"] == "not_shared"
    (workspace.root / "analysis").mkdir(exist_ok=True)
    (workspace.root / "analysis" / "plot.py").write_text("print('plot')\n", encoding="utf-8")
    svc.register_figure("f1.png", generator="code", script="analysis/plot.py", runs=[runs["a"]])
    # a provenance file edited by hand
    prov = figs / "f1.png.provenance.json"
    record = json.loads(prov.read_text(encoding="utf-8"))
    record["script"] = "references/parsed/doi_10.1_x.txt"
    prov.write_text(json.dumps(record), encoding="utf-8")
    paper = _paper(workspace, runs, (
        "\\section{Introduction}\\label{sec:introduction}\n"
        "\\begin{figure}[h]\\includegraphics{figures/f1.png}\\caption{A.}\\end{figure}\n"
    ))  # fmt: skip
    pkg = build_repro(workspace, paper=paper.id)
    assert not any(p.startswith("figures/scripts/") for p in pkg.all_files())
    assert [(e.item, e.reason) for e in pkg.manifest.excluded if e.reason == "not_shared"] == [
        ("figures/scripts/references/parsed/doi_10.1_x.txt", "not_shared")
    ]
    assert t("repro.readme.reason_not_shared", "zh-CN") != "repro.readme.reason_not_shared"


def test_run_scope_and_refusals(workspace: Workspace, runs: dict[str, Any]) -> None:
    pkg = build_repro(workspace, runs=[runs["a"]])
    assert [r.id for r in pkg.manifest.runs] == [runs["a"]] and pkg.manifest.scope.paper is None
    with pytest.raises(RunNotCitable):
        build_repro(workspace, runs=[runs["void"]])
    with pytest.raises(ReproNothingToExport):
        build_repro(workspace, runs=[])
    paper = _paper(workspace, runs, "\\section{Introduction}\nNo values.\n")
    with pytest.raises(ReproNothingToExport):
        build_repro(workspace, paper=paper.id)


def test_changed_files_and_statuses(workspace: Workspace, runs: dict[str, Any]) -> None:
    a = runs["a"]
    exp_dir = workspace.root / runs["exp_dir"]
    (exp_dir / "runs" / a / "stdout.log").write_text("edited\n", encoding="utf-8")
    (exp_dir / "contract.yaml").write_text("goal: x\n", encoding="utf-8")
    pkg = build_repro(workspace, runs=[a])
    run = pkg.manifest.runs[0]
    assert run.files_changed == ["stdout.log"]
    assert run.contract == "differs" and run.env_lock == "missing" and run.data_manifest == "not_recorded"
    assert run.code.snapshot == "not_recorded"
    assert {"code": "files_changed", "run": a, "detail": "stdout.log"} in pkg.warnings
    assert f"experiments/{runs['experiment']}/contract.yaml" in pkg.files


def test_code_snapshot_from_a_git_repository(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    exp = ExperimentService(workspace)
    exp_dir = workspace.root / runs["exp_dir"]
    code = exp_dir / "code"
    code.mkdir()
    _git(code, "init", "-q")
    (code / "train.py").write_text("print('train')\n", encoding="utf-8")
    _git(code, "add", "-A")
    _git(code, "commit", "-q", "-m", "init")
    commit = _git(code, "rev-parse", "HEAD")
    src = tmp_path / "with-commit"
    src.mkdir()
    (src / "run.json").write_text(json.dumps({"exit_code": 0, "commit": commit, "seed": 2}), encoding="utf-8")
    (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    run = exp.import_run(src, experiment_id=runs["experiment"]).run
    pkg = build_repro(workspace, runs=[run.id])
    snap = pkg.manifest.runs[0].code
    assert (
        snap.snapshot == "included"
        and snap.file == f"experiments/{runs['experiment']}/code-{commit[:12]}.tar"
    )
    with tarfile.open(fileobj=io.BytesIO(pkg.files[snap.file])) as tar:
        assert "train.py" in tar.getnames()
    assert (
        build_repro(workspace, runs=[run.id], include_code=False).manifest.runs[0].code.snapshot == "excluded"
    )
    src2 = tmp_path / "missing-commit"
    src2.mkdir()
    (src2 / "run.json").write_text(json.dumps({"exit_code": 0, "commit": "a" * 40}), encoding="utf-8")
    (src2 / "metrics.json").write_text(json.dumps({"acc": 0.1}), encoding="utf-8")
    other = exp.import_run(src2, experiment_id=runs["experiment"]).run
    assert build_repro(workspace, runs=[other.id]).manifest.runs[0].code.snapshot == "missing_commit"


def test_code_snapshot_runs_no_filter_of_the_repository(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A smudge filter named by the repository's own config never runs during an export (git archive would
    run it): the snapshot holds the files as stored in git, keeps the executable bit and links, is the same
    bytes every time, and several runs of one commit read git once."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    import orange_core.repro.package as package_mod

    exp = ExperimentService(workspace)
    code = workspace.root / runs["exp_dir"] / "code"
    code.mkdir()
    _git(code, "init", "-q")
    marker = tmp_path / "filter-ran"
    (code / ".gitattributes").write_text("*.txt filter=evil\n", encoding="utf-8")
    (code / "notes.txt").write_text("stored bytes\n", encoding="utf-8")
    (code / "run.sh").write_text("#!/bin/sh\necho run\n", encoding="utf-8")
    (code / "run.sh").chmod(0o755)
    (code / "src").mkdir()
    (code / "src" / "train.py").write_text("print('train')\n", encoding="utf-8")
    os.symlink("src/train.py", code / "main.py")
    _git(code, "add", "-A")
    _git(code, "commit", "-q", "-m", "init")
    # configured after the commit, as a hostile or careless repository would have it
    _git(code, "config", "filter.evil.smudge", f"touch {marker}; cat")
    _git(code, "config", "filter.evil.clean", "cat")
    commit = _git(code, "rev-parse", "HEAD")
    run_ids = []
    for seed in (3, 4):
        src = tmp_path / f"with-commit-{seed}"
        src.mkdir()
        (src / "run.json").write_text(
            json.dumps({"exit_code": 0, "commit": commit, "seed": seed}), encoding="utf-8"
        )
        (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
        run_ids.append(exp.import_run(src, experiment_id=runs["experiment"]).run.id)
    calls: list[tuple[str, ...]] = []
    real_git = package_mod._git

    def counting_git(repo: Path, *args: str, **kw: Any) -> Any:
        calls.append(args)
        return real_git(repo, *args, **kw)

    monkeypatch.setattr(package_mod, "_git", counting_git)
    pkg = build_repro(workspace, runs=run_ids)
    assert not marker.exists()  # the smudge filter never ran
    assert all(args[0] != "archive" for args in calls)
    assert sum(1 for args in calls if args[:2] == ("ls-tree", "-r")) == 1  # one snapshot for both runs
    files = {r.code.file for r in pkg.manifest.runs}
    assert files == {f"experiments/{runs['experiment']}/code-{commit[:12]}.tar"}
    data = pkg.files[files.pop()]
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        assert names == sorted(names) == [".gitattributes", "main.py", "notes.txt", "run.sh", "src/train.py"]
        assert tar.extractfile("notes.txt").read() == b"stored bytes\n"  # type: ignore[union-attr]
        assert tar.getmember("run.sh").mode == 0o755 and tar.getmember("notes.txt").mode == 0o644
        link = tar.getmember("main.py")
        assert link.issym() and link.linkname == "src/train.py"
        commit_time = int(_git(code, "show", "-s", "--format=%ct", commit))
        assert {m.mtime for m in tar.getmembers()} == {commit_time}
        assert {(m.uid, m.gid, m.uname, m.gname) for m in tar.getmembers()} == {(0, 0, "", "")}
    assert (
        build_repro(workspace, runs=run_ids).files[f"experiments/{runs['experiment']}/code-{commit[:12]}.tar"]
        == data
    )
    assert not marker.exists()
    # too large: refused from the sizes git lists, before any file is read
    monkeypatch.setattr(package_mod, "MAX_CODE_TAR_BYTES", 10)
    calls.clear()
    big = build_repro(workspace, runs=run_ids[:1])
    assert big.manifest.runs[0].code.snapshot == "too_large" and big.manifest.runs[0].code.file is None
    assert not any(args[:1] == ("cat-file",) and "--batch" in args for args in calls)


def test_data_manifest_and_no_data_files(workspace: Workspace, runs: dict[str, Any], tmp_path: Path) -> None:
    f = tmp_path / "secret-data.csv"
    f.write_text("private,data\n", encoding="utf-8")
    DatasetService(workspace).import_dataset(f, {"name": "Private", "license": "proprietary"})
    pkg = build_repro(workspace, runs=[runs["a"]])
    files = pkg.all_files()
    assert "data/MANIFEST.sha256" in files and "data/DATASHEET.md" in files
    assert json.loads(files["data/datasets.json"])[0]["name"] == "Private"
    assert not any(data == f.read_bytes() for data in files.values())
    assert not any(p.startswith(("references/", ".orange")) for p in files)


def test_export_zip_and_folder_never_overwrite(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path
) -> None:
    pkg, result = export_repro(workspace, runs=[runs["a"]])
    assert result.zip and result.path.parent == (workspace.root / "results" / "repro").resolve()
    assert "results/repro/" in workspace.paths.gitignore.read_text(encoding="utf-8").splitlines()
    with zipfile.ZipFile(result.path) as zf:
        names = zf.namelist()
        assert f"{pkg.name}/manifest.json" in names and f"{pkg.name}/README.md" in names
    assert find_repro(workspace, result.path.name) == result.path
    out = tmp_path / "out"
    out.mkdir()
    _, folder = export_repro(
        workspace, runs=[runs["a"]], out=str(out), as_zip=False, now=pkg.manifest.created_at
    )
    assert folder.path.is_dir() and (folder.path / "CHECKSUMS.sha256").is_file()
    with pytest.raises(ReproDestinationExists):
        export_repro(workspace, runs=[runs["a"]], out=str(out), as_zip=False, now=pkg.manifest.created_at)


def test_read_only_export_refused_in_workspace_allowed_outside(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path
) -> None:
    gitignore = workspace.paths.gitignore
    before = gitignore.read_bytes() if gitignore.exists() else None
    workspace.read_only = True
    workspace.events.read_only = True
    with pytest.raises(ReadOnlyWorkspace):
        export_repro(workspace, runs=[runs["a"]])
    assert not (workspace.root / "results" / "repro").exists()
    out = tmp_path / "outside"
    out.mkdir()
    _, result = export_repro(workspace, runs=[runs["a"]], out=str(out))
    assert result.path.parent == out.resolve()
    assert (gitignore.read_bytes() if gitignore.exists() else None) == before


@pytest.mark.parametrize("language", ["en", "zh-CN"])
def test_readme_language(workspace: Workspace, runs: dict[str, Any], language: str, tmp_path: Path) -> None:
    workspace.config.locale.agent_language = language  # type: ignore[misc]
    configs = workspace.root / runs["exp_dir"] / "configs"
    configs.mkdir(exist_ok=True)
    elsewhere = tmp_path / "base.yaml"
    elsewhere.write_text("lr: 0.1\n", encoding="utf-8")
    os.symlink(elsewhere, configs / "linked.yaml")  # left out: a link
    pkg = build_repro(workspace, runs=[runs["a"]])
    readme = pkg.files["README.md"].decode("utf-8")
    assert readme.startswith(f"# {t('repro.readme.title', language)}")
    assert t("repro.readme.no_data", language) in readme
    # the reasons of what was left out are in the README's language, not raw codes
    item = f"experiments/{runs['experiment']}/configs/linked.yaml"
    assert [(x.item, x.reason) for x in pkg.manifest.excluded] == [(item, "link")]
    assert f"- `{item}`: {t('repro.readme.reason_link', language)}" in readme
    assert t("repro.readme.reason_link", language) != "repro.readme.reason_link"


# --- golden byte identity: the streaming export must match the frozen in-memory implementation -----

NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


def _legacy() -> Any:
    """The frozen pre-streaming implementation (``legacy_repro.py``), loaded as its own module."""
    import sys

    if "legacy_repro" in sys.modules:
        return sys.modules["legacy_repro"]
    path = Path(__file__).parent / "legacy_repro.py"
    spec = importlib.util.spec_from_file_location("legacy_repro", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_repro"] = module
    spec.loader.exec_module(module)
    return module


def _folder_bytes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _assert_identical_export(
    workspace: Workspace,
    tmp_path: Path,
    *,
    paper: str | None = None,
    runs: list[str] | None = None,
    include_code: bool = True,
    as_zip: bool,
) -> None:
    """The streaming export and the frozen in-memory writer produce the same bytes for the same inputs."""
    legacy = _legacy()
    run_ids = runs or []
    old_pkg = legacy.build_repro(workspace, paper=paper, runs=run_ids, include_code=include_code, now=NOW)
    old_files = old_pkg.all_files()
    # the in-memory view build_repro still returns is unchanged, byte for byte
    new_pkg = build_repro(workspace, paper=paper, runs=run_ids, include_code=include_code, now=NOW)
    assert new_pkg.all_files() == old_files
    assert new_pkg.manifest_bytes() == old_pkg.manifest_bytes()
    # the streaming export writes the same package
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    old_dest = legacy.resolve_destination(
        workspace, str(old_dir), old_pkg.name, as_zip=as_zip, errors=legacy.REPRO_ERRORS
    )
    old_result = legacy.write_pack(old_pkg, old_dest, as_zip=as_zip, errors=legacy.REPRO_ERRORS)
    _, new_result = export_repro(
        workspace, paper=paper, runs=run_ids, out=str(new_dir), as_zip=as_zip,
        include_code=include_code, now=NOW,
    )  # fmt: skip
    assert new_result.files == old_result.files and new_result.bytes == old_result.bytes
    if as_zip:
        assert new_result.path.read_bytes() == old_dest.read_bytes()
    else:
        assert _folder_bytes(new_result.path) == _folder_bytes(old_dest)
        assert _folder_bytes(new_result.path) == old_files


@pytest.mark.parametrize("as_zip", [True, False])
def test_streaming_matches_in_memory_without_code(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path, as_zip: bool
) -> None:
    _assert_identical_export(workspace, tmp_path, runs=[runs["a"], runs["b"]], as_zip=as_zip)


@pytest.mark.parametrize("as_zip", [True, False])
def test_streaming_matches_in_memory_paper_scope(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path, as_zip: bool
) -> None:
    a, b = runs["a"], runs["b"]
    ResultsService(workspace).generate_chart(ChartSpec(name="acc", metrics=["acc"], runs=[b]))
    paper = _paper(workspace, runs, (
        "\\section{Introduction}\\label{sec:introduction}\n"
        f"We reach \\ov{{{a}.acc.s1}}.\n"
        "\\begin{figure}[h]\\includegraphics{figures/acc.pdf}\\caption{A.}\\end{figure}\n"
    ))  # fmt: skip
    _assert_identical_export(workspace, tmp_path, paper=paper.id, as_zip=as_zip)


@pytest.mark.parametrize("as_zip", [True, False])
@pytest.mark.parametrize("include_code", [True, False])
def test_streaming_matches_in_memory_with_code(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path, as_zip: bool, include_code: bool
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    exp = ExperimentService(workspace)
    code = workspace.root / runs["exp_dir"] / "code"
    code.mkdir()
    _git(code, "init", "-q")
    (code / "train.py").write_text("print('train')\n", encoding="utf-8")
    (code / "run.sh").write_text("#!/bin/sh\necho run\n", encoding="utf-8")
    (code / "run.sh").chmod(0o755)
    (code / "src").mkdir()
    (code / "src" / "train.py").write_text("print('train')\n", encoding="utf-8")
    os.symlink("src/train.py", code / "main.py")
    _git(code, "add", "-A")
    _git(code, "commit", "-q", "-m", "init")
    commit = _git(code, "rev-parse", "HEAD")
    run_ids = []
    for seed in (3, 4):
        src = tmp_path / f"with-commit-{seed}"
        src.mkdir()
        (src / "run.json").write_text(
            json.dumps({"exit_code": 0, "commit": commit, "seed": seed, "contract_sha256": SHA}),
            encoding="utf-8",
        )
        (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
        run_ids.append(exp.import_run(src, experiment_id=runs["experiment"]).run.id)
    _assert_identical_export(workspace, tmp_path, runs=run_ids, include_code=include_code, as_zip=as_zip)


# --- memory: a large member is streamed, never held whole ------------------------------------------


def test_export_streams_a_large_run_file(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path
) -> None:
    """A 50 MiB run log is exported without being held whole: peak traced memory stays far below it."""
    a = runs["a"]
    big = workspace.root / runs["exp_dir"] / "runs" / a / "stdout.log"
    size = 50 * 1024 * 1024
    with open(big, "wb") as fh:  # a sparse file: 50 MiB of zeros, cheap to create
        fh.truncate(size)
    out = tmp_path / "out"
    out.mkdir()
    tracemalloc.start()
    try:
        _, result = export_repro(workspace, runs=[a], out=str(out), as_zip=True, now=NOW)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.bytes >= size  # the large member really was written
    assert peak < 16 * 1024 * 1024, f"peak {peak} bytes is not far below the {size}-byte member"
    with zipfile.ZipFile(result.path) as zf:
        info = zf.getinfo(f"{result.path.name[:-4]}/runs/{a}/stdout.log")
        assert info.file_size == size


def test_export_streams_a_large_code_snapshot(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path
) -> None:
    """A 50 MiB blob in the code repository is streamed into the tar and the zip, never held whole."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    exp = ExperimentService(workspace)
    code = workspace.root / runs["exp_dir"] / "code"
    code.mkdir()
    _git(code, "init", "-q")
    size = 50 * 1024 * 1024
    with open(code / "big.bin", "wb") as fh:
        fh.truncate(size)
    (code / "train.py").write_text("print('train')\n", encoding="utf-8")
    _git(code, "add", "-A")
    _git(code, "commit", "-q", "-m", "init")
    commit = _git(code, "rev-parse", "HEAD")
    src = tmp_path / "with-commit"
    src.mkdir()
    (src / "run.json").write_text(json.dumps({"exit_code": 0, "commit": commit, "seed": 2}), encoding="utf-8")
    (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    run = exp.import_run(src, experiment_id=runs["experiment"]).run
    out = tmp_path / "out"
    out.mkdir()
    tracemalloc.start()
    try:
        _, result = export_repro(workspace, runs=[run.id], out=str(out), as_zip=True, now=NOW)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 16 * 1024 * 1024, f"peak {peak} bytes is not far below the {size}-byte blob"
    with zipfile.ZipFile(result.path) as zf:
        tar_name = f"{result.path.name[:-4]}/experiments/{runs['experiment']}/code-{commit[:12]}.tar"
        assert zf.getinfo(tar_name).file_size > size


# --- review fixes: internal consistency, checked temp reads, key-only lazy view ---------------------


def test_build_repro_hashes_match_the_bytes_it_returns(
    workspace: Workspace, runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file changed between the collect pass and the read pass cannot split ``manifest.files`` from the
    returned bytes: build_repro reads each member once and derives its hash from those bytes."""
    import orange_core.repro.package as package_mod

    a = runs["a"]
    target = f"runs/{a}/stdout.log"
    changed = b"rewritten after gathering\n"
    real_read_all = package_mod._read_all

    def changed_read(source: Any) -> bytes:
        if isinstance(source, package_mod._Copy) and source.path.name == "stdout.log":
            return changed
        return real_read_all(source)

    monkeypatch.setattr(package_mod, "_read_all", changed_read)
    pkg = build_repro(workspace, runs=[a])
    assert pkg.files[target] == changed
    assert pkg.manifest.files[target] == hashlib.sha256(changed).hexdigest()
    files = pkg.all_files()
    assert json.loads(files["manifest.json"])["files"] == pkg.manifest.files
    checksums = {}
    for line in files["CHECKSUMS.sha256"].decode("utf-8").splitlines():
        sha, _, path = line.partition("  ")
        checksums[path] = sha
    for path, sha in pkg.manifest.files.items():
        assert checksums[path] == sha == hashlib.sha256(files[path]).hexdigest()


@pytest.mark.parametrize("kind", ["link", "not_a_file"])
def test_temp_tar_reads_refuse_links_and_non_files(
    workspace: Workspace, runs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The temporary code tar is opened with the same no-follow, regular-file checks as every other read,
    in the hashing pass (build_repro) and in the streaming read (export_repro)."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    import orange_core.repro.package as package_mod

    exp = ExperimentService(workspace)
    code = workspace.root / runs["exp_dir"] / "code"
    code.mkdir()
    _git(code, "init", "-q")
    (code / "train.py").write_text("print('train')\n", encoding="utf-8")
    _git(code, "add", "-A")
    _git(code, "commit", "-q", "-m", "init")
    commit = _git(code, "rev-parse", "HEAD")
    src = tmp_path / "with-commit"
    src.mkdir()
    (src / "run.json").write_text(json.dumps({"exit_code": 0, "commit": commit, "seed": 2}), encoding="utf-8")
    (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    run = exp.import_run(src, experiment_id=runs["experiment"]).run
    outside = tmp_path / "outside.txt"
    outside.write_text("not the tar\n", encoding="utf-8")

    def swap(tar_path: Path) -> None:
        tar_path.unlink()
        if kind == "link":
            os.symlink(outside, tar_path)
        else:
            os.mkfifo(tar_path)

    real_tree_tar = package_mod._tree_tar

    def swapping_tree_tar(code_dir: Path, commit_id: str) -> Any:
        status, tar_path = real_tree_tar(code_dir, commit_id)
        if tar_path is not None:
            swap(tar_path)  # replaced before the hashing pass reads it
        return status, tar_path

    monkeypatch.setattr(package_mod, "_tree_tar", swapping_tree_tar)
    with pytest.raises(ReproWriteFailed) as refused:
        build_repro(workspace, runs=[run.id])
    assert refused.value.details["reason"] == kind

    real_hash_temp = package_mod._hash_temp

    def swapping_hash_temp(path: Path) -> tuple[str, int]:
        out = real_hash_temp(path)
        swap(path)  # replaced after the hashing pass, before the streaming read
        return out

    monkeypatch.setattr(package_mod, "_tree_tar", real_tree_tar)
    monkeypatch.setattr(package_mod, "_hash_temp", swapping_hash_temp)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(ReproWriteFailed) as refused:
        export_repro(workspace, runs=[run.id], out=str(out))
    assert refused.value.details["reason"] == kind
    assert not any(out.iterdir())  # nothing partial is left behind


def test_lazy_files_keys_never_read_content(
    workspace: Workspace, runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Membership, length and iteration of the export's lazy files view work from the keys alone."""
    import orange_core.repro.package as package_mod

    pkg, _ = export_repro(workspace, runs=[runs["a"]])

    def no_read(source: Any) -> bytes:
        raise AssertionError("a key check read file content")

    monkeypatch.setattr(package_mod, "_read_all", no_read)
    assert "README.md" in pkg.files
    assert f"runs/{runs['a']}/stdout.log" in pkg.files
    assert "no/such/member" not in pkg.files
    assert "README.md" in pkg.files.keys()
    assert len(pkg.files) == len(pkg.manifest.files)
    assert list(pkg.files) == sorted(pkg.manifest.files)


# --- each run's environment lock ------------------------------------------------------------------


def _lock_run(
    workspace: Workspace,
    tmp_path: Path,
    name: str,
    files: dict[str, bytes],
    run: dict[str, Any],
    *,
    experiment_id: str | None = None,
) -> str:
    """Import a folder holding ``files`` and ``run.json``; return the new run's id."""
    src = tmp_path / "lock-src" / name
    src.mkdir(parents=True)
    for rel, data in files.items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (src / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (src / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return ExperimentService(workspace).import_run(src, title=name, experiment_id=experiment_id).run.id


def _exp_dir(workspace: Workspace, rid: str) -> Path:
    return (workspace.root / ExperimentService(workspace).get_run(rid).dir).parent.parent


def test_lock_stored_with_the_run(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"uv-lock-bytes\n"
    sha = hashlib.sha256(lock).hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "stored", {"uv.lock": lock},
        {"exit_code": 0, "env_lock": {"path": "uv.lock", "sha256": sha}},
    )  # fmt: skip
    pkg = build_repro(workspace, runs=[rid])
    run = pkg.manifest.runs[0]
    dest = f"env/{sha[:12]}/uv.lock"
    assert run.env_lock == "match" and run.env_lock_file == dest
    files = pkg.all_files()
    assert files[dest] == lock
    assert dest in pkg.manifest.files and dest in files["CHECKSUMS.sha256"].decode("utf-8")
    assert f"`{dest}`" in files["README.md"].decode("utf-8")
    assert not any(w["code"] in ("env_lock_differs", "env_lock_missing") for w in pkg.warnings)


@pytest.mark.parametrize("name", ["conda-lock.yml", "Manifest.toml", "deps.freeze"])
@pytest.mark.parametrize("absolute", [False, True])
def test_lock_found_by_hash_only(workspace: Workspace, tmp_path: Path, name: str, absolute: bool) -> None:
    lock = b"hash-only-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    run: dict[str, Any] = {"exit_code": 0, "env_lock_sha256": sha}
    if absolute:
        run["env_lock_path"] = str(tmp_path / "abs" / name)
    rid = _lock_run(workspace, tmp_path, f"hash-{name}-{absolute}", {name: lock}, run)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "match" and r.env_lock_file == f"env/{sha[:12]}/{name}"
    assert pkg.files[r.env_lock_file] == lock


@pytest.mark.parametrize("location", ["experiment", "root"])
def test_lock_found_by_path(workspace: Workspace, tmp_path: Path, location: str) -> None:
    lock = b"path-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    rid = _lock_run(workspace, tmp_path, f"path-{location}", {}, {"exit_code": 0, "env_lock_path": "poetry.lock"})
    target = _exp_dir(workspace, rid) if location == "experiment" else workspace.root
    (target / "poetry.lock").write_bytes(lock)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "not_recorded" and r.env_lock_file == f"env/{sha[:12]}/poetry.lock"
    assert pkg.files[r.env_lock_file] == lock


def test_two_runs_share_one_lock(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"shared-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    run = {"exit_code": 0, "env_lock": {"path": "uv.lock", "sha256": sha}}
    a = _lock_run(workspace, tmp_path, "share-a", {"uv.lock": lock}, run)
    eid = ExperimentService(workspace).get_run(a).experiment_id
    b = _lock_run(workspace, tmp_path, "share-b", {"uv.lock": lock}, run, experiment_id=eid)
    pkg = build_repro(workspace, runs=[a, b])
    dest = f"env/{sha[:12]}/uv.lock"
    assert [r.env_lock_file for r in pkg.manifest.runs] == [dest, dest]
    assert all(r.env_lock == "match" for r in pkg.manifest.runs)
    assert sum(p.startswith("env/") for p in pkg.files) == 1
    assert pkg.files[dest] == lock


def test_run_lock_equals_experiment_lock(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"experiment-uv-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "exp-lock", {},
        {"exit_code": 0, "env_lock": {"path": "env/uv.lock", "sha256": sha}},
    )  # fmt: skip
    exp_dir = _exp_dir(workspace, rid)
    (exp_dir / "env").mkdir(parents=True, exist_ok=True)
    (exp_dir / "env" / "uv.lock").write_bytes(lock)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    eid = r.experiment
    assert r.env_lock == "match" and r.env_lock_file == f"experiments/{eid}/env/uv.lock"
    assert not any(p.startswith("env/") for p in pkg.files)
    assert pkg.files[f"experiments/{eid}/env/uv.lock"] == lock


def test_changed_lock_is_included_as_differs(workspace: Workspace, tmp_path: Path) -> None:
    original = b"original-lock\n"
    sha = hashlib.sha256(original).hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "changed", {"uv.lock": original},
        {"exit_code": 0, "env_lock": {"path": "uv.lock", "sha256": sha}},
    )  # fmt: skip
    run_dir = workspace.root / ExperimentService(workspace).get_run(rid).dir
    (run_dir / "artifacts" / "uv.lock").write_bytes(b"changed-lock\n")
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    changed_sha = hashlib.sha256(b"changed-lock\n").hexdigest()
    assert r.env_lock == "differs" and r.env_lock_file == f"env/{changed_sha[:12]}/uv.lock"
    assert pkg.files[r.env_lock_file] == b"changed-lock\n"
    assert {"code": "env_lock_differs", "run": rid, "detail": r.env_lock_file} in pkg.warnings
    assert t("repro.readme.status_differs", "en") in pkg.files["README.md"].decode("utf-8")


def test_missing_lock_warns(workspace: Workspace, tmp_path: Path) -> None:
    sha = hashlib.sha256(b"absent\n").hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "absent", {},
        {"exit_code": 0, "env_lock": {"path": "uv.lock", "sha256": sha}},
    )  # fmt: skip
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "missing" and r.env_lock_file is None
    assert {"code": "env_lock_missing", "run": rid} in pkg.warnings


def test_old_import_path_without_hash_is_unchecked(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"old-import-lock\n"
    rid = _lock_run(workspace, tmp_path, "old", {"uv.lock": lock}, {"exit_code": 0})
    run_dir = workspace.root / ExperimentService(workspace).get_run(rid).dir
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    record["provenance"]["env_lock_sha256"] = None  # an old import named the path but recorded no hash
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    sha = hashlib.sha256(lock).hexdigest()
    assert r.env_lock == "not_recorded" and r.env_lock_file == f"env/{sha[:12]}/uv.lock"
    assert pkg.files[r.env_lock_file] == lock
    assert t("repro.readme.status_unchecked", "en") in pkg.files["README.md"].decode("utf-8")


@pytest.mark.parametrize(
    "case", ["dotdot", "absolute", "link", "linked_dir", "orange", "data", "too_large", "notes"]
)
def test_lock_refusals(workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """A named lock that cannot be shared is left out; its bytes are in no package member."""
    import orange_core.repro.package as package_mod

    dangerous = b"NEVER-IN-PACKAGE\n"
    run: dict[str, Any] = {"exit_code": 0, "env_lock_sha256": SHA}  # a hash that matches nothing
    expected: tuple[str, str]
    if case == "dotdot":
        (tmp_path / "outside.lock").write_bytes(dangerous)
        run["env_lock_path"] = "../outside.lock"
        expected = ("runs/{rid}: ../outside.lock", "outside_workspace")
    elif case == "absolute":
        (tmp_path / "abs.lock").write_bytes(dangerous)
        run["env_lock_path"] = str(tmp_path / "abs.lock")
        expected = ("runs/{rid}: " + str(tmp_path / "abs.lock"), "outside_workspace")
    elif case == "link":
        outside = tmp_path / "outside.lock"
        outside.write_bytes(dangerous)
        os.symlink(outside, workspace.root / "linked.lock")
        run["env_lock_path"] = "linked.lock"
        expected = ("linked.lock", "link")
    elif case == "linked_dir":
        outdir = tmp_path / "outdir"
        outdir.mkdir()
        (outdir / "uv.lock").write_bytes(dangerous)
        os.symlink(outdir, workspace.root / "linkeddir")
        run["env_lock_path"] = "linkeddir/uv.lock"
        expected = ("linkeddir/uv.lock", "outside_workspace")
    elif case == "orange":
        (workspace.root / ".orange").mkdir(exist_ok=True)
        (workspace.root / ".orange" / "uv.lock").write_bytes(dangerous)
        run["env_lock_path"] = ".orange/uv.lock"
        expected = (".orange/uv.lock", "not_shared")
    elif case == "data":
        (workspace.root / "data").mkdir(exist_ok=True)
        (workspace.root / "data" / "uv.lock").write_bytes(dangerous)
        run["env_lock_path"] = "data/uv.lock"
        expected = ("data/uv.lock", "not_shared")
    elif case == "too_large":
        monkeypatch.setattr(package_mod, "MAX_SMALL_FILE_BYTES", 10)
        dangerous = b"0123456789ABCDEF"
        (workspace.root / "big.lock").write_bytes(dangerous)
        run["env_lock_path"] = "big.lock"
        expected = ("big.lock", "too_large")
    else:  # notes.txt: a readable file that is no lock is not pulled in, and the README says why
        (workspace.root / "notes.txt").write_bytes(dangerous)
        run["env_lock_path"] = "notes.txt"
        expected = ("notes.txt", "not_a_lock")
    rid = _lock_run(workspace, tmp_path, f"refuse-{case}", {}, run)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "missing" and r.env_lock_file is None
    assert not any(data == dangerous for data in pkg.all_files().values())
    assert (expected[0].format(rid=rid), expected[1]) in [(e.item, e.reason) for e in pkg.manifest.excluded]


@pytest.mark.parametrize("language", ["en", "zh-CN"])
@pytest.mark.parametrize(("recorded", "yaml"), [(False, False), (True, False), (False, True)])
def test_contract_is_optional(
    workspace: Workspace, tmp_path: Path, language: str, recorded: bool, yaml: bool
) -> None:
    workspace.config.locale.agent_language = language  # type: ignore[misc]
    run: dict[str, Any] = {"exit_code": 0}
    if recorded:
        run["contract_sha256"] = SHA
    rid = _lock_run(workspace, tmp_path, f"contract-{recorded}-{yaml}-{language}", {}, run)
    if yaml:
        (_exp_dir(workspace, rid) / "contract.yaml").write_text("goal: x\n", encoding="utf-8")
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    readme = pkg.files["README.md"].decode("utf-8")
    if not recorded and not yaml:
        assert "contract" not in r.model_dump(mode="json", exclude_none=True)
        assert "contract" not in readme and "契约" not in readme
    else:
        assert r.contract is not None
        assert t("repro.readme.contract", language) in readme


# --- the experiment plan ------------------------------------------------------------------------

DAY = timedelta(days=1)


@pytest.fixture
def clock() -> Iterator[FrozenClock]:
    with frozen_clock(NOW) as clock:
        yield clock


def _lock_plan(ws: Workspace, pid: str, seeds: int = 3) -> Any:
    """Lock the next version of the plan of ``pid`` and write its files, as the open project does."""
    plans = PlanService(ws)
    now = plans.get(pid)
    content = {
        "hypothesis": "HYPOTHESIS",
        "metrics": [{"name": "acc", "better": "higher", "note": "PRIVATE NOTE"}],
        "baselines": [{"name": "dense"}],
        "datasets": [{"name": "CIFAR-100"}],
        "seeds": seeds,
        "success": "better",
        "stop": "40 hours",
        "budget": "200 CNY",
    }
    reason = f"{seeds} seeds now" if now.locked else ""
    plans.lock(pid, plan=content, draft_seq=now.draft_seq, plan_seq=now.plan_seq, reason=reason)
    write_plan_files(ws, pid)
    return plans.get(pid).locked


def _plan_run(
    ws: Workspace, tmp_path: Path, pid: str, recorded: str | None = None, *, started: datetime | None = None, **where: Any
) -> str:
    """A run of ``pid``, in the experiment of its plan unless ``where`` says otherwise, whose script recorded
    ``recorded`` as the hash of the plan."""
    folder = tmp_path / f"run-{ws.state.experiments.max_run_number}"
    folder.mkdir()
    run: dict[str, Any] = {"exit_code": 0, "seed": 1}
    if recorded:
        run["contract_sha256"] = recorded
    if started is not None:
        run["started_at"] = started.timestamp()
    (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (folder / "metrics.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    (folder / "stdout.log").write_text(folder.name, encoding="utf-8")
    where = where or {"experiment_id": PlanService(ws).version(pid).experiment_id}
    return ExperimentService(ws).import_run(folder, point_id=pid, **where).run.id


def _said(pkg: Any, rid: str, language: str = "en") -> list[str]:
    """What the README says about the plan of a run: everything between the environment lock and the data."""
    section = pkg.files["README.md"].decode("utf-8").split(f"### {rid} ")[1].split("###")[0].splitlines()
    first, last = (
        next(i for i, line in enumerate(section) if line.startswith(f"- {t(f'repro.readme.{key}', language)}: "))
        for key in ("env_lock", "data_manifest")
    )
    return [line.removeprefix("- ") for line in section[first + 1 : last]]


def _plan_texts(pkg: Any) -> dict[str, str]:
    return {name: data.decode("utf-8") for name, data in pkg.files.items() if "/contract" in name}


def test_a_run_of_an_earlier_plan_version_matches(workspace: Workspace, tmp_path: Path) -> None:
    pid = PointService(workspace).add_user_point("sparse attention").id
    versions = [_lock_plan(workspace, pid, seeds) for seeds in range(1, 13)]
    hashes = {1: versions[0].sha256, 11: versions[10].sha256, 12: "sha256:" + versions[11].sha256.upper()}
    runs = {number: _plan_run(workspace, tmp_path, pid, sha) for number, sha in hashes.items()}
    folder = f"experiments/{versions[0].experiment_id}"
    files = {1: f"{folder}/contract-v1.yaml", 11: f"{folder}/contract-v11.yaml", 12: f"{folder}/contract.yaml"}

    pkg = build_repro(workspace, runs=list(runs.values()))
    by_id = {r.id: r for r in pkg.manifest.runs}
    for number, rid in runs.items():
        assert (by_id[rid].contract, by_id[rid].contract_file) == ("match", files[number])
        # a script may write the checksum when it ends, so this says nothing about what came first
        assert _said(pkg, rid)[0].endswith(f"`{files[number]}` — included; the run recorded the checksum of this file")
    assert [(p.point, p.version, p.sha256, p.locked_at) for p in pkg.manifest.plans] == [
        (pid, v.version, v.sha256, v.locked_at) for v in versions
    ]
    assert {p.file: p.sha256 for p in pkg.manifest.plans} == {
        name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in _plan_texts(pkg).items()
    }


@pytest.mark.parametrize("language", ["en", "zh-CN"])
def test_the_locked_plan_is_in_the_package(workspace: Workspace, tmp_path: Path, language: str) -> None:
    workspace.config.locale.agent_language = language  # type: ignore[misc]
    pid = PointService(workspace).add_user_point("sparse attention").id
    version = _lock_plan(workspace, pid)
    silent, other = _plan_run(workspace, tmp_path, pid), _plan_run(workspace, tmp_path, pid, SHA)
    pkg, result = export_repro(workspace, runs=[silent, other], now=NOW)
    path = f"experiments/{version.experiment_id}/contract.yaml"
    with zipfile.ZipFile(result.path) as archive:
        name = next(n for n in archive.namelist() if n.endswith("/contract.yaml"))
        assert hashlib.sha256(archive.read(name)).hexdigest() == version.sha256
    readme = pkg.files["README.md"].decode("utf-8").splitlines()
    assert f"- {t('repro.readme.contents_plan', language)}" in readme
    assert f"## {t('repro.readme.plan', language)}" in readme and t("repro.readme.plan_about", language) in readme
    locked = f"{version.locked_at:%Y-%m-%d %H:%M:%S} UTC"
    assert f"- {t('repro.readme.plan_version', language, point=pid, version=1, date=locked)}: `{path}`" in readme
    by_id = {r.id: (r.contract, r.contract_file) for r in pkg.manifest.runs}
    assert by_id == {silent: ("not_recorded", path), other: ("differs", path)}
    for rid, (status, _) in by_id.items():
        said = f"{t('repro.readme.contract', language)}: `{path}` — {t(f'repro.readme.plan_{status}', language)}"
        assert _said(pkg, rid, language)[0] == said


def test_the_package_says_which_plan_was_there_when_a_run_started(
    workspace: Workspace, tmp_path: Path, clock: FrozenClock
) -> None:
    """Also when a run recorded the checksum of a plan that is younger than the run."""
    pid = PointService(workspace).add_user_point("sparse attention").id
    first = _lock_plan(workspace, pid)
    clock.set(NOW + 2 * DAY)
    runs = {
        "1": _plan_run(workspace, tmp_path, pid, started=NOW + DAY),
        "late": _plan_run(workspace, tmp_path, pid, first.sha256, started=NOW - DAY),
        "open": _plan_run(workspace, tmp_path, pid),
    }
    clock.set(NOW + 3 * DAY)
    second = _lock_plan(workspace, pid, 5)
    clock.set(NOW + 5 * DAY)
    runs["2"] = _plan_run(workspace, tmp_path, pid, started=NOW + 4 * DAY)
    PlanService(workspace).match(
        pid, plan_seq=PlanService(workspace).get(pid).plan_seq, runs={runs["2"]: {"kind": "none", "why": "PRIVATE WHY"}}
    )

    pkg = build_repro(workspace, runs=list(runs.values()))
    v1, v2 = f"experiments/{first.experiment_id}/contract-v1.yaml", f"experiments/{first.experiment_id}/contract.yaml"
    assert _plan_texts(pkg) == {v1: first.contract, v2: second.contract}
    by_id = {r.id: (r.plan_at_start, r.contract_file, r.plan_left_out) for r in pkg.manifest.runs}
    assert {name: by_id[rid] for name, rid in runs.items()} == {
        "1": ([1], v1, None),
        "late": ([0], v1, None),
        "open": ([0, 1], v2, None),
        "2": ([2], v2, True),
    }
    start = {name: _said(pkg, rid)[1:] for name, rid in runs.items()}
    assert start == {
        "1": ["Plan when the run started: version 1, by the start time in run.json"],
        "late": ["Plan when the run started: none yet, by the start time in run.json or the date of the import"],
        "open": ["Plan when the run started: Orange cannot tell which version, or whether there was one"],
        "2": [
            "Plan when the run started: version 2, by the start time in run.json",
            "The user left this run out of the plan.",
        ],
    }
    assert b"PRIVATE WHY" not in b"".join(pkg.all_files().values())


def test_a_changed_or_old_file_is_not_taken_for_the_plan(workspace: Workspace, tmp_path: Path) -> None:
    """What was locked goes into the package, whatever lies in the folder of the experiment."""
    pid = PointService(workspace).add_user_point("sparse attention").id
    version = _lock_plan(workspace, pid)
    file = workspace.root / version.dir / "contract.yaml"
    changed = version.contract.replace("name: acc", "name: f1")
    changed_sha = hashlib.sha256(changed.encode("utf-8")).hexdigest()
    runs = [_plan_run(workspace, tmp_path, pid, sha) for sha in (None, changed_sha)]
    path = f"experiments/{version.experiment_id}/contract.yaml"
    for found in (changed, "an older version", None):
        file.unlink()
        if found:
            file.write_text(found, encoding="utf-8")
        pkg = build_repro(workspace, runs=runs)
        assert _plan_texts(pkg) == {path: version.contract}
        assert [(r.contract, r.contract_file) for r in pkg.manifest.runs] == [("not_recorded", path), ("differs", path)]


def test_a_contract_that_was_not_locked_in_orange_is_named_as_such(workspace: Workspace, tmp_path: Path) -> None:
    """A file of the user's own, or one that stayed because it was edited before its point was deleted."""
    points = PointService(workspace)
    pid = points.add_user_point("sparse attention").id
    version = _lock_plan(workspace, pid)
    edited = version.contract + "# by hand\n"
    (workspace.root / version.dir / "contract.yaml").write_text(edited, encoding="utf-8")
    sha = hashlib.sha256(edited.encode("utf-8")).hexdigest()
    runs = [_plan_run(workspace, tmp_path, pid, recorded) for recorded in (None, sha)]
    points.archive(pid, reason="not worth it")
    points.purge(pid)
    path = f"experiments/{version.experiment_id}/contract.yaml"

    pkg = build_repro(workspace, runs=runs)
    assert _plan_texts(pkg) == {path: edited} and pkg.manifest.plans == []
    assert [(r.contract, r.contract_file) for r in pkg.manifest.runs] == [("not_recorded", path), ("match", path)]
    for rid in runs:
        assert _said(pkg, rid)[1:] == [
            "This contract.yaml comes from the folder of the experiment. It is not a plan that was locked in Orange."
        ]
    readme = pkg.files["README.md"].decode("utf-8")
    assert t("repro.readme.plan_about", "en") not in readme and t("repro.readme.contents_plan", "en") not in readme


def test_the_plan_is_there_for_runs_in_another_experiment(workspace: Workspace, tmp_path: Path) -> None:
    """Orange makes an experiment for the plan when the point has none or several."""
    pid = PointService(workspace).add_user_point("sparse attention").id
    early = [_plan_run(workspace, tmp_path, pid, title=title) for title in ("ours", "baseline")]
    homes = {ExperimentService(workspace).get_run(rid).experiment_id for rid in early}
    own = workspace.root / ExperimentService(workspace).get_experiment(min(homes)).dir / "contract.yaml"
    own.write_text("goal: my own\n", encoding="utf-8")
    own_sha = hashlib.sha256(own.read_bytes()).hexdigest()
    version = _lock_plan(workspace, pid)
    assert len(homes) == 2 and version.experiment_id not in homes
    later = [_plan_run(workspace, tmp_path, pid, sha, experiment_id=min(homes)) for sha in (None, own_sha)]

    path = f"experiments/{version.experiment_id}/contract.yaml"
    pkg = build_repro(workspace, runs=[*early, later[0]])
    assert _plan_texts(pkg) == {path: version.contract}
    by_id = {r.id: (r.contract_file, r.plan_at_start, r.plan_left_out) for r in pkg.manifest.runs}
    assert by_id == {**dict.fromkeys(early, (path, [0], True)), later[0]: (path, [0, 1], None)}
    # the checksum that a run recorded decides, also for the user's own file beside the run
    own_path = f"experiments/{min(homes)}/contract.yaml"
    pkg = build_repro(workspace, runs=[later[1]])
    assert _plan_texts(pkg) == {path: version.contract, own_path: "goal: my own\n"}
    assert [(r.contract, r.contract_file) for r in pkg.manifest.runs] == [("match", own_path)]


def test_the_plan_can_be_left_out(workspace: Workspace, tmp_path: Path) -> None:
    pid = PointService(workspace).add_user_point("sparse attention").id
    first = _lock_plan(workspace, pid)
    _lock_plan(workspace, pid, 5)
    runs = [_plan_run(workspace, tmp_path, pid, sha) for sha in (None, first.sha256)]
    runs.append(_plan_run(workspace, tmp_path, pid, title="another experiment"))
    pkg = build_repro(workspace, runs=runs, include_plan=False)
    assert not _plan_texts(pkg) and pkg.manifest.plans == []
    assert not any(word in data for data in pkg.all_files().values() for word in (b"HYPOTHESIS", b"PRIVATE", b"200 CNY"))
    assert [(r.contract, r.contract_file, r.plan_at_start) for r in pkg.manifest.runs] == [("excluded", None, None)] * 3
    assert [_said(pkg, rid) for rid in runs] == [["Experiment plan (contract.yaml): left out on request"]] * 3
    readme = pkg.files["README.md"].decode("utf-8")
    assert t("repro.readme.plan_about", "en") not in readme and t("repro.readme.contents_plan", "en") not in readme


def test_a_recorded_plan_that_is_not_there(workspace: Workspace, tmp_path: Path) -> None:
    """Nothing is said to be left out on request that was never there."""
    rid = _lock_run(workspace, tmp_path, "gone", {}, {"exit_code": 0, "contract_sha256": SHA})
    for include_plan in (True, False):
        pkg = build_repro(workspace, runs=[rid], include_plan=include_plan)
        assert [(r.contract, r.contract_file) for r in pkg.manifest.runs] == [("missing", None)]
        said = "the run recorded the checksum of a plan that was not found"
        assert _said(pkg, rid) == [f"Experiment plan (contract.yaml): {said}"]


def test_two_exports_with_a_lock_are_byte_identical(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"identical-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "identical", {"uv.lock": lock},
        {"exit_code": 0, "env_lock": {"path": "uv.lock", "sha256": sha}},
    )  # fmt: skip
    d1 = tmp_path / "out1"
    d1.mkdir()
    d2 = tmp_path / "out2"
    d2.mkdir()
    pkg, r1 = export_repro(workspace, runs=[rid], out=str(d1), as_zip=True, now=NOW)
    _, r2 = export_repro(workspace, runs=[rid], out=str(d2), as_zip=True, now=NOW)
    _assert_lock_in_package(pkg, rid, f"env/{sha[:12]}/uv.lock")
    assert r1.path.read_bytes() == r2.path.read_bytes()


def _assert_lock_in_package(pkg: Any, rid: str, dest: str) -> None:
    r = next(r for r in pkg.manifest.runs if r.id == rid)
    assert r.env_lock == "match" and r.env_lock_file == dest
    assert {"code": "env_lock_missing", "run": rid} not in pkg.warnings
    assert not any(e.item.endswith("uv.lock") for e in pkg.manifest.excluded)


@pytest.mark.parametrize("recorded_path", [False, True])
def test_lock_equal_to_the_experiment_lock_is_match(
    workspace: Workspace, tmp_path: Path, recorded_path: bool
) -> None:
    lock = b"experiment-own-lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    run: dict[str, Any] = {"exit_code": 0, "env_lock_sha256": sha}
    if recorded_path:
        run["env_lock_path"] = str(tmp_path / "elsewhere" / "uv.lock")
    rid = _lock_run(workspace, tmp_path, "exp-own", {}, run)
    exp = _exp_dir(workspace, rid)
    (exp / "env").mkdir(exist_ok=True)
    (exp / "env" / "uv.lock").write_bytes(lock)
    pkg = build_repro(workspace, runs=[rid])
    dest = f"experiments/{exp.name.split('-')[0]}/env/uv.lock"
    _assert_lock_in_package(pkg, rid, dest)
    assert [n for n, data in pkg.all_files().items() if data == lock] == [dest]


@pytest.mark.parametrize("holder_first", [False, True])
def test_lock_held_by_another_run_is_match(
    workspace: Workspace, tmp_path: Path, holder_first: bool
) -> None:
    lock = b"shared-between-runs\n"
    sha = hashlib.sha256(lock).hexdigest()
    run: dict[str, Any] = {"exit_code": 0, "env_lock_sha256": sha}
    ids: dict[bool, str] = {}
    for holder in (holder_first, not holder_first):
        files = {"uv.lock": lock} if holder else {}
        ids[holder] = _lock_run(workspace, tmp_path, f"holder-{holder}", files, run)
    pkg = build_repro(workspace, runs=list(ids.values()))
    dest = f"env/{sha[:12]}/uv.lock"
    for rid in ids.values():
        _assert_lock_in_package(pkg, rid, dest)
    assert [n for n, data in pkg.all_files().items() if data == lock] == [dest]


def test_changed_lock_with_an_unusual_name_is_included(workspace: Workspace, tmp_path: Path) -> None:
    sha = hashlib.sha256(b"frozen\n").hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "freeze-changed", {"deps.freeze": b"frozen\n"},
        {"exit_code": 0, "env_lock": {"path": "deps.freeze", "sha256": sha}},
    )  # fmt: skip
    run_dir = workspace.root / ExperimentService(workspace).get_run(rid).dir
    (run_dir / "artifacts" / "deps.freeze").write_bytes(b"thawed\n")
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "differs" and r.env_lock_file is not None
    assert pkg.files[r.env_lock_file] == b"thawed\n"
    assert {"code": "env_lock_differs", "run": rid, "detail": r.env_lock_file} in pkg.warnings


def test_unhashed_lock_with_an_unusual_name_is_included(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"frozen-without-hash\n"
    rid = _lock_run(
        workspace, tmp_path, "freeze-old", {"deps.freeze": lock},
        {"exit_code": 0, "env_lock_path": "deps.freeze"},
    )  # fmt: skip
    run_dir = workspace.root / ExperimentService(workspace).get_run(rid).dir
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    record["provenance"]["env_lock_sha256"] = None
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "not_recorded" and r.env_lock_file is not None
    assert pkg.files[r.env_lock_file] == lock
    assert t("repro.readme.status_unchecked", "en") in pkg.files["README.md"].decode("utf-8")


@pytest.mark.parametrize("where", ["root", "run"])
def test_hidden_file_is_never_the_lock(workspace: Workspace, tmp_path: Path, where: str) -> None:
    secret = b"API_KEY=NEVER-IN-PACKAGE\n"
    run: dict[str, Any] = {"exit_code": 0, "env_lock_path": ".env"}
    if where == "root":
        (workspace.root / ".env").write_bytes(secret)
        run["env_lock_sha256"] = hashlib.sha256(secret).hexdigest()
    rid = _lock_run(workspace, tmp_path, f"hidden-{where}", {".env": secret} if where == "run" else {}, run)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "missing" and r.env_lock_file is None
    assert secret not in pkg.all_files().values()
    assert any(e.reason == "hidden_file" for e in pkg.manifest.excluded)


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("x`\n\n## Fake heading\n\n```sh\nrm -rf ~\n```", "unreadable"),
        ("env\\uv.lock", "unreadable"),
        ("..\\uv.lock", "outside_workspace"),
        ("C:\\x\\uv.lock", "outside_workspace"),
        ("\\\\server\\share\\uv.lock", "outside_workspace"),
    ],
)
def test_refused_lock_path_cannot_break_the_readme(
    workspace: Workspace, tmp_path: Path, path: str, reason: str
) -> None:
    rid = _lock_run(
        workspace, tmp_path, "refused", {},
        {"exit_code": 0, "env_lock_sha256": SHA, "env_lock_path": path},
    )  # fmt: skip
    pkg = build_repro(workspace, runs=[rid])
    [item] = [e for e in pkg.manifest.excluded if e.item.startswith(f"runs/{rid}: ")]
    assert item.reason == reason and "\n" not in item.item and "`" not in item.item
    readme = pkg.files["README.md"].decode("utf-8")
    assert "## Fake heading" not in readme.splitlines()


def test_readme_does_not_say_a_refused_lock_was_removed(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.repro.package as package_mod

    monkeypatch.setattr(package_mod, "MAX_SMALL_FILE_BYTES", 10)
    (workspace.root / "big.lock").write_bytes(b"0123456789ABCDEF")
    rid = _lock_run(
        workspace, tmp_path, "big", {},
        {"exit_code": 0, "env_lock_sha256": SHA, "env_lock_path": "big.lock"},
    )  # fmt: skip
    readme = build_repro(workspace, runs=[rid]).files["README.md"].decode("utf-8")
    assert t("repro.readme.lock_missing", "en") in readme


# --- second review: private files, links, order ---------------------------------------------------

PRIVATE = b"aws_secret_access_key = NEVER-IN-PACKAGE\n"


@pytest.mark.parametrize("hashed", [True, False])
@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (".aws/uv.lock", "hidden_file"),
        ("sub/.secrets/uv.lock", "hidden_file"),
        ("open/uv.lock", "hidden_file"),  # open -> .aws
        ("data/uv.lock", "not_shared"),  # data -> datasets_store
        ("datasets_store/uv.lock", "not_shared"),  # the same folder under its own name
        ("references/pdf/uv.lock", "not_shared"),
        ("reference\u017f/pdf/uv.lock", "not_shared"),
        ("REFERENCES/PDF/uv.lock", "not_shared"),
    ],
)
def test_private_folders_never_give_a_lock(
    workspace: Workspace, tmp_path: Path, path: str, reason: str, hashed: bool
) -> None:
    root = workspace.root
    for rel in (".aws", "sub/.secrets", "datasets_store", "references/pdf"):
        (root / rel).mkdir(parents=True, exist_ok=True)
        (root / rel / "uv.lock").write_bytes(PRIVATE)
    (root / "open").symlink_to(".aws")
    if (root / "data").is_dir():
        shutil.rmtree(root / "data")
    (root / "data").symlink_to("datasets_store")
    run: dict[str, Any] = {"exit_code": 0, "env_lock_path": path}
    if hashed:
        run["env_lock_sha256"] = hashlib.sha256(PRIVATE).hexdigest()
    rid = _lock_run(workspace, tmp_path, "private", {}, run)
    pkg = build_repro(workspace, runs=[rid])
    r = pkg.manifest.runs[0]
    assert r.env_lock == "missing" and r.env_lock_file is None
    assert PRIVATE not in pkg.all_files().values()
    if (root / path).exists():  # the odd spellings only open the folder on macOS / Windows
        assert reason in {e.reason for e in pkg.manifest.excluded}


def test_a_hidden_folder_of_the_run_never_gives_a_lock(workspace: Workspace, tmp_path: Path) -> None:
    rid = _lock_run(
        workspace, tmp_path, "hidden-dir", {".env.d/prod": PRIVATE}, {"exit_code": 0, "env_lock_path": ".env.d/prod"}
    )
    pkg = build_repro(workspace, runs=[rid])
    assert pkg.manifest.runs[0].env_lock == "missing"
    assert PRIVATE not in pkg.all_files().values()


def test_an_experiment_folder_linked_into_the_data_gives_no_lock(workspace: Workspace, tmp_path: Path) -> None:
    rid = _lock_run(workspace, tmp_path, "linked-env", {}, {"exit_code": 0})
    (workspace.root / "data").mkdir(exist_ok=True)
    (workspace.root / "data" / "uv.lock").write_bytes(PRIVATE)
    (_exp_dir(workspace, rid) / "env").symlink_to(workspace.root / "data")
    pkg = build_repro(workspace, runs=[rid])
    assert PRIVATE not in pkg.all_files().values()
    assert any(e.reason == "not_shared" for e in pkg.manifest.excluded)


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_lock_answers_do_not_depend_on_the_order_of_the_runs(
    workspace: Workspace, tmp_path: Path, order: tuple[int, ...]
) -> None:
    one, two = b"lock-one\n", b"lock-two\n"
    sha = {data: hashlib.sha256(data).hexdigest() for data in (one, two)}
    # recorded lock, file the folder holds now, its name
    cases = [(one, two, "uv.lock"), (two, None, "uv.lock"), (one, one, "poetry.lock")]
    ids: dict[int, str] = {}
    for i in order:
        recorded, now, name = cases[i]
        files = {name: recorded} if now is not None else {}
        run = {"exit_code": 0, "env_lock": {"path": name, "sha256": sha[recorded]}, "note": i}
        ids[i] = _lock_run(workspace, tmp_path, f"order-{i}", files, run)
        if now is not None and now != recorded:
            folder = workspace.root / ExperimentService(workspace).get_run(ids[i]).dir
            (folder / "artifacts" / name).write_bytes(now)
    pkg = build_repro(workspace, runs=sorted(ids.values()))
    found = {r.id: (r.env_lock, r.env_lock_file) for r in pkg.manifest.runs}
    first, second = f"env/{sha[one][:12]}/poetry.lock", f"env/{sha[two][:12]}/uv.lock"
    # every recorded lock is in one of the folders, so every run gets the one it recorded
    assert [found[ids[i]] for i in range(3)] == [("match", first), ("match", second), ("match", first)]
    assert sorted(k for k in pkg.files if k.startswith("env/")) == sorted([first, second])
    assert pkg.files[first] == one and pkg.files[second] == two


def test_a_backtick_in_a_lock_path_cannot_break_the_readme(workspace: Workspace, tmp_path: Path) -> None:
    (workspace.root / "x`y.lock").symlink_to("elsewhere")
    rid = _lock_run(workspace, tmp_path, "tick", {}, {"exit_code": 0, "env_lock_path": "x`y.lock"})
    pkg = build_repro(workspace, runs=[rid])
    assert "x`y" not in pkg.files["README.md"].decode("utf-8")


def _lock_answer(workspace: Workspace, tmp_path: Path, path: str, data: bytes, *, hashed: bool = True) -> Any:
    run: dict[str, Any] = {"exit_code": 0, "env_lock_path": path}
    if hashed:
        run["env_lock_sha256"] = hashlib.sha256(data).hexdigest()
    rid = _lock_run(workspace, tmp_path, "answer", {}, run)
    pkg = build_repro(workspace, runs=[rid])
    return pkg.manifest.runs[0], pkg, {e.reason for e in pkg.manifest.excluded}


@pytest.mark.parametrize(
    ("links", "stored", "path", "reason"),
    [
        # a link in the middle of the way into or out of a private folder
        ({"data": "store", "store/sub": "../extra"}, "extra/uv.lock", "store/sub/uv.lock", "not_shared"),
        ({"data/sub": "../raw", "open": "data/sub"}, "raw/uv.lock", "open/uv.lock", "not_shared"),
        ({"references/pdf/sub": "../../pdfs", "open": "references/pdf/sub"}, "pdfs/uv.lock", "open/uv.lock", "not_shared"),
        ({".aws": "keys", "open": ".aws"}, "keys/uv.lock", "open/uv.lock", "hidden_file"),
        # a private folder under its own, visible name: only the file name tells
        ({".git": "store"}, "store/config", "store/config", "not_a_lock"),
        ({".aws": "keys"}, "keys/credentials", "keys/credentials", "not_a_lock"),
        ({"sub/.aws": "../keys"}, "keys/credentials", "keys/credentials", "not_a_lock"),
        ({".aws": "experiments/keys"}, "experiments/keys/id_rsa", "experiments/keys/id_rsa", "not_a_lock"),
        ({"data/sub": "../extra"}, "extra/patients.csv", "extra/patients.csv", "not_a_lock"),
        ({"data": "store", "store/sub": "../extra"}, "extra/patients.csv", "extra/patients.csv", "not_a_lock"),
        ({"loop": "loop2", "loop2": "loop"}, "x", "loop/uv.lock", None),
    ],
)
def test_links_on_the_way_to_a_lock(
    workspace: Workspace, tmp_path: Path, links: dict[str, str], stored: str, path: str, reason: str | None
) -> None:
    root = workspace.root
    for name in (".git", "data"):
        if name in links and (root / name).exists():
            shutil.rmtree(root / name)
    (root / stored).parent.mkdir(parents=True, exist_ok=True)
    (root / stored).write_bytes(PRIVATE)
    for name, target in links.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).symlink_to(target)
    run, pkg, reasons = _lock_answer(workspace, tmp_path, path, PRIVATE)
    assert run.env_lock == "missing" and PRIVATE not in pkg.all_files().values()
    assert reason is None or reason in reasons


def test_an_experiment_env_linked_through_a_hidden_link_gives_no_lock(workspace: Workspace, tmp_path: Path) -> None:
    rid = _lock_run(workspace, tmp_path, "hidden-env", {}, {"exit_code": 0})
    (workspace.root / "keys").mkdir()
    (workspace.root / "keys" / "uv.lock").write_bytes(PRIVATE)
    (workspace.root / ".aws").symlink_to("keys")
    (_exp_dir(workspace, rid) / "env").symlink_to("../../.aws")
    pkg = build_repro(workspace, runs=[rid])
    assert PRIVATE not in pkg.all_files().values()
    assert "hidden_file" in {e.reason for e in pkg.manifest.excluded}


@pytest.mark.parametrize("where", ["data/patients.csv", "references/pdf/paper.pdf", ".aws/credentials", "outside"])
@pytest.mark.parametrize("hashed", [True, False])
def test_a_hard_link_is_never_the_lock(workspace: Workspace, tmp_path: Path, where: str, hashed: bool) -> None:
    source = tmp_path / "outside" if where == "outside" else workspace.root / where
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(PRIVATE)
    os.link(source, workspace.root / "uv.lock")
    run, pkg, reasons = _lock_answer(workspace, tmp_path, "uv.lock", PRIVATE, hashed=hashed)
    assert run.env_lock == "missing" and PRIVATE not in pkg.all_files().values()
    assert "link" in reasons


@pytest.mark.parametrize("absolute", [True, False])
def test_a_lock_in_a_shared_folder_of_the_workspace_is_included(
    workspace: Workspace, tmp_path: Path, absolute: bool
) -> None:
    """Links as such are fine: experiments that share one environment folder, a shortcut to a run."""
    lock = b"shared-lock\n"
    rid = _lock_run(
        workspace, tmp_path, "shared", {},
        {"exit_code": 0, "env_lock": {"path": "env/uv.lock", "sha256": hashlib.sha256(lock).hexdigest()}},
    )  # fmt: skip
    (workspace.root / "envs" / "base").mkdir(parents=True)
    (workspace.root / "envs" / "base" / "uv.lock").write_bytes(lock)
    exp = _exp_dir(workspace, rid)
    (exp / "env").symlink_to(workspace.root / "envs" / "base" if absolute else "../../envs/base")
    (workspace.root / ".latest").symlink_to(exp)
    (workspace.root / ".active_env").symlink_to("envs/base")
    (workspace.root / ".self").symlink_to(".")
    pkg = build_repro(workspace, runs=[rid])
    _assert_lock_in_package(pkg, rid, f"experiments/{exp.name.split('-')[0]}/env/uv.lock")


def test_a_backtick_in_an_included_lock_name(workspace: Workspace, tmp_path: Path) -> None:
    lock = b"lock\n"
    sha = hashlib.sha256(lock).hexdigest()
    rid = _lock_run(
        workspace, tmp_path, "ticked", {"my`lock.txt": lock},
        {"exit_code": 0, "env_lock": {"path": "my`lock.txt", "sha256": sha}},
    )  # fmt: skip
    pkg = build_repro(workspace, runs=[rid])
    _assert_lock_in_package(pkg, rid, f"env/{sha[:12]}/my_lock.txt")
    assert pkg.files[f"env/{sha[:12]}/my_lock.txt"] == lock
    assert "my`lock" not in pkg.files["README.md"].decode("utf-8")
