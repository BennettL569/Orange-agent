"""Reproduction packages for a paper or for chosen runs."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tarfile
import tracemalloc
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.datasets import DatasetService
from orange_core.errors import ReadOnlyWorkspace
from orange_core.experiments import ExperimentService
from orange_core.experiments.errors import RunNotCitable
from orange_core.i18n import t
from orange_core.papers import PaperService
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
            json.dumps({"exit_code": 0, "commit": commit, "seed": seed}), encoding="utf-8"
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
