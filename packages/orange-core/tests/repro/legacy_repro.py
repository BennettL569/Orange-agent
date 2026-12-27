"""Frozen copy of the pre-streaming reproduction-package implementation (golden reference).

This is ``orange_core/repro/package.py`` as it was before the export became a stream, plus the
writing package's old in-memory writer, kept verbatim so ``test_repro.py`` can assert that the
streaming export produces byte-identical packages. Do not modernise this file; only the services
and models it imports may evolve. One intentional wording change is mirrored here: a missing
environment lock is described by ``repro.readme.lock_missing``.

Reproduction packages (plan §5.10 "导出复现包"; ``docs/dev/COMPUTE.md`` §12).

:func:`build_repro` gathers, for one paper or for chosen runs, what someone needs to reproduce the
results — never the data files, never third-party PDFs, never Orange's internal folders:

* ``README.md`` — what is inside and how to reproduce each run, with honesty notes (partial provenance,
  data that changed since a run, files that changed since the import, code snapshots that could not be
  made); in the workspace's agent language;
* ``manifest.json`` (:class:`~orange_core.repro.model.ReproManifest`) and ``CHECKSUMS.sha256``
  (``sha256sum -c`` format, over every other file);
* ``runs/<R>/`` — ``run.json`` byte for byte, ``run.source.json``, ``cmd.sh``, ``metrics.json(l)``,
  ``stdout.log`` / ``stderr.log`` and the run's ``ledger.jsonl``; ``artifacts/`` are listed (size, SHA-256)
  but not copied;
* ``experiments/<E>/`` — ``contract.yaml``, ``configs/``, ``env/uv.lock`` / ``pixi.lock`` and, when the
  experiment's ``code/`` is a git repository that has the run's commit, ``code-<commit12>.tar`` — the
  commit's files as stored in git, read from the object database (``git ls-tree`` + ``git cat-file
  --batch``) and written by Orange, never through ``git archive``, which runs the repository's smudge
  filters (a command named by that repository's ``.git/config``); once per experiment and commit;
* ``data/`` — ``MANIFEST.sha256``, ``DATASHEET.md`` and ``datasets.json`` (the registry);
* ``paper/`` — ``paper.toml``, ``values.json``, ``orange-values.tex``, ``build.json`` (paper scope);
* ``figures/`` and ``tables/`` — the figures and tables the paper includes, with their provenance and,
  when it names a workspace file, the plotting script (``figures/scripts/<path>``).

Scope: a paper → the runs behind the ``\\ov`` / ``\\ovn`` keys its body uses plus the runs named by the
provenance of the figures and tables it includes; runs → those runs. A void run is never included.
Every file is read without following links and must lie inside the workspace.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any

from orange_core import __version__
from orange_core.clock import utcnow
from orange_core.datasets import DatasetService
from orange_core.datasets.manifest import DATASHEET_NAME, MANIFEST_NAME, data_root
from orange_core.errors import OrangeError, PermissionDenied
from orange_core.experiments import ExperimentService, RunNotCitable
from orange_core.experiments.model import RunSummary
from orange_core.i18n import normalize_locale, t
from orange_core.papers.pack import PackErrors, PackWriteResult, resolve_destination
from orange_core.repro.errors import (
    ReproDestinationExists,
    ReproDestinationInvalid,
    ReproNotFound,
    ReproNothingToExport,
    ReproWriteFailed,
)
from orange_core.repro.model import (
    ReproArtifact,
    ReproCode,
    ReproExcluded,
    ReproFigure,
    ReproManifest,
    ReproRun,
    ReproScope,
    ReproTable,
    ReproValue,
)

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "REPRO_ERRORS",
    "ReproPackage",
    "build_repro",
    "default_repro_name",
    "export_repro",
    "find_repro",
    "repro_dir",
]

log = logging.getLogger(__name__)

REPRO_ERRORS = PackErrors(
    invalid=ReproDestinationInvalid, exists=ReproDestinationExists, failed=ReproWriteFailed
)
MANIFEST_FILE = "manifest.json"
CHECKSUMS_FILE = "CHECKSUMS.sha256"
RUN_FILES = (
    "run.json",
    "run.source.json",
    "cmd.sh",
    "metrics.json",
    "metrics.jsonl",
    "stdout.log",
    "stderr.log",
)
MAX_RUN_FILE_BYTES = 50 * 1024 * 1024
MAX_SMALL_FILE_BYTES = 5 * 1024 * 1024
MAX_CONFIG_FILES = 500
MAX_CONFIG_BYTES = 20 * 1024 * 1024
MAX_CODE_TAR_BYTES = 200 * 1024 * 1024
MAX_FIGURE_BYTES = 100 * 1024 * 1024
_GIT_TIMEOUT_S = 120
_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)
_NAME_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_COMMIT_RE = re.compile(r"[0-9a-fA-F]{7,64}")


@dataclass
class ReproPackage:
    name: str
    manifest: ReproManifest
    files: dict[str, bytes]
    warnings: list[dict[str, str]] = field(default_factory=list)

    def manifest_bytes(self) -> bytes:
        return _json_bytes(self.manifest.model_dump(mode="json", exclude_none=True))

    def all_files(self) -> dict[str, bytes]:
        """Every file: the content, ``manifest.json`` and ``CHECKSUMS.sha256`` (over all others)."""
        out = dict(sorted(self.files.items()))
        out[MANIFEST_FILE] = self.manifest_bytes()
        out[CHECKSUMS_FILE] = "".join(
            f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in sorted(out.items())
        ).encode("utf-8")
        return dict(sorted(out.items()))


def _json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def repro_dir(ws: Workspace) -> Path:
    """``results/repro/`` (default destination; git-ignored)."""
    return ws.paths.results / "repro"


def default_repro_name(paper: str | None, runs: Sequence[str], now: datetime) -> str:
    head = (
        paper if paper else "-".join(list(runs)[:3]) + (f"-and-{len(runs) - 3}-more" if len(runs) > 3 else "")
    )
    return f"repro-{head}-{now.strftime('%Y%m%d-%H%M%S')}"


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _read(path: Path, root: Path, max_bytes: int) -> tuple[bytes | None, str | None]:
    """``(bytes, None)`` of a regular file inside ``root`` read without following a link, else
    ``(None, reason)``: ``missing``, ``link``, ``outside_workspace``, ``not_a_file``, ``too_large``,
    ``unreadable``."""
    if path.is_symlink():
        return None, "link"
    if not path.exists():
        return None, "missing"
    if not _inside(path.parent, root) or not _inside(path, root):
        return None, "outside_workspace"
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError as exc:
        return None, "link" if exc.errno == errno.ELOOP else "unreadable"
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None, "not_a_file"
            if st.st_size > max_bytes:
                return None, "too_large"
            data = fh.read(max_bytes + 1)
    except OSError:
        return None, "unreadable"
    if len(data) > max_bytes:
        return None, "too_large"
    return data, None


def _git_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "TMPDIR", "SYSTEMROOT")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes] | None:
    """Plumbing only (no command here converts files: no smudge / clean filter, no textconv runs)."""
    exe = shutil.which("git")
    if exe is None:
        return None
    try:
        return subprocess.run(
            [exe, "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *args],
            cwd=repo,
            env=_git_env(),
            input=stdin if stdin is not None else b"",
            capture_output=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("repro: git %s in %s failed: %s", args[:1], repo, exc)
        return None


def _safe_tree_path(path: str) -> bool:
    """A path a tar entry may carry: relative, no ``.`` / ``..`` / empty part, nothing inside ``.git``."""
    parts = path.split("/")
    return (
        bool(path)
        and not path.startswith("/")
        and all(p not in ("", ".", "..") for p in parts)
        and not any(p.lower() == ".git" for p in parts)
    )


def _commit_time(code: Path, commit: str) -> int | None:
    head = _git(code, "cat-file", "commit", commit)
    if head is None or head.returncode != 0:
        return None
    for line in head.stdout.split(b"\n"):
        if not line:
            break
        if line.startswith(b"committer "):
            fields = line.split()
            try:
                return max(0, int(fields[-2]))
            except (IndexError, ValueError):
                return 0
    return 0


def _tree_tar(code: Path, commit: str) -> tuple[str, bytes | None]:
    """The commit's files as a tar, read from git's object database and written here.

    ``git archive`` is not used: it converts every file as a checkout would, which runs the smudge filter
    (``filter.<name>.smudge``) a ``.gitattributes`` names — a command from the repository's own config.
    ``git ls-tree`` and ``git cat-file --batch`` (without ``--filters``) never convert, so the files are
    exactly as stored in git (an LFS pointer stays a pointer; ``export-ignore`` / ``export-subst`` do not
    apply). Deterministic: entries sorted by path, mtime = the commit's committer time, uid / gid 0, no
    user names, mode 0644 / 0755 from git, symlinks as links; submodules are left out."""
    mtime = _commit_time(code, commit)
    if mtime is None:
        return "failed", None
    listed = _git(code, "ls-tree", "-r", "-z", "-l", "--full-tree", commit)
    if listed is None or listed.returncode != 0:
        return "failed", None
    entries: list[tuple[str, str, str]] = []
    total = 0
    for item in listed.stdout.split(b"\0"):
        if not item:
            continue
        meta, sep, raw_path = item.partition(b"\t")
        fields = meta.split()
        if not sep or len(fields) != 4:
            return "failed", None
        mode, kind, oid, size = (f.decode("ascii", "replace") for f in fields)
        if kind != "blob":  # a submodule (commit): its code is in another repository
            continue
        path = raw_path.decode("utf-8", "surrogateescape")
        if not _safe_tree_path(path):
            log.warning("repro: %s at %s has an unsafe path; left out of the snapshot", code, commit[:12])
            continue
        try:
            total += int(size)
        except ValueError:
            return "failed", None
        if total > MAX_CODE_TAR_BYTES:  # before any blob is read
            return "too_large", None
        entries.append((path, mode, oid))
    oids = list(dict.fromkeys(oid for _, _, oid in entries))
    out = b""
    blobs: dict[str, tuple[int, int]] = {}  # object id → (offset, size) in ``out`` (no copy per blob)
    if oids:
        batch = _git(code, "cat-file", "--batch", stdin=("\n".join(oids) + "\n").encode("ascii"))
        if batch is None or batch.returncode != 0:
            return "failed", None
        out, pos = batch.stdout, 0
        for _ in oids:
            nl = out.find(b"\n", pos)
            header = out[pos:nl].split() if nl >= 0 else []
            if len(header) != 3 or header[1] != b"blob" or not header[2].isdigit():
                return "failed", None
            size = int(header[2])
            start = nl + 1
            if start + size > len(out):
                return "failed", None
            blobs[header[0].decode("ascii", "replace")] = (start, size)
            pos = start + size + 1
    buf = io.BytesIO()
    try:
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for path, mode, oid in sorted(entries):
                where = blobs.get(oid)
                if where is None:
                    return "failed", None
                start, size = where
                info = tarfile.TarInfo(path)
                info.mtime = mtime
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                if mode == "120000":
                    info.type = tarfile.SYMTYPE
                    info.linkname = out[start : start + size].decode("utf-8", "surrogateescape")
                    info.mode = 0o777
                    tar.addfile(info)
                else:
                    info.mode = 0o755 if mode == "100755" else 0o644
                    info.size = size
                    tar.addfile(info, io.BytesIO(memoryview(out)[start : start + size]))
    except (tarfile.TarError, UnicodeError, ValueError) as exc:  # a name tar cannot carry
        log.warning("repro: cannot write the code snapshot of %s at %s: %s", code, commit[:12], exc)
        return "failed", None
    return "included", buf.getvalue()


def _code_snapshot(code: Path, commit: str | None, *, include: bool) -> tuple[str, bytes | None]:
    if not commit:
        return "not_recorded", None
    if not include:
        return "excluded", None
    if code.is_symlink() or not (code / ".git").exists():
        return "no_repo", None
    if not _COMMIT_RE.fullmatch(commit):  # run.json validates it; never pass anything else to git
        return "missing_commit", None
    check = _git(code, "cat-file", "-e", f"{commit}^{{commit}}")
    if check is None:
        return "failed", None
    if check.returncode != 0:
        return "missing_commit", None
    return _tree_tar(code, commit)


def _file_status(recorded: str | None, data: bytes | None) -> str:
    if not recorded:
        return "not_recorded"
    if data is None:
        return "missing"
    return "match" if _sha(data) == recorded.lower().removeprefix("sha256:") else "differs"


class _Builder:
    def __init__(self, ws: Workspace, *, include_code: bool) -> None:
        self.ws = ws
        self.root = ws.paths.root.resolve()
        self.exp = ExperimentService(ws)
        self.include_code = include_code
        self.files: dict[str, bytes] = {}
        self.excluded: list[ReproExcluded] = []
        self.warnings: list[dict[str, str]] = []
        self._snapshots: dict[tuple[str, str], tuple[str, bytes | None]] = {}
        """Code snapshot per (experiment, commit): several runs of one commit read git once."""

    def add(self, path: str, data: bytes) -> None:
        self.files[path] = data

    def exclude(self, item: str, reason: str) -> None:
        if not any(ex.item == item and ex.reason == reason for ex in self.excluded):
            self.excluded.append(ReproExcluded(item=item, reason=reason))

    def code_snapshot(self, eid: str, exp_dir: Path, commit: str | None) -> tuple[str, bytes | None]:
        if not commit or not self.include_code:
            return _code_snapshot(exp_dir / "code", commit, include=self.include_code)
        key = (eid, commit.lower())
        if key not in self._snapshots:
            self._snapshots[key] = _code_snapshot(exp_dir / "code", commit, include=True)
        return self._snapshots[key]

    def copy(
        self,
        src: Path,
        dest: str,
        *,
        max_bytes: int = MAX_SMALL_FILE_BYTES,
        quiet_missing: bool = True,
        root: Path | None = None,
    ) -> bytes | None:
        """Add ``src`` as ``dest``; ``root``: the folder it must stay in (the workspace by default)."""
        data, reason = _read(src, root or self.root, max_bytes)
        if data is None:
            if not (quiet_missing and reason == "missing"):
                self.exclude(dest, reason or "unreadable")
            return None
        self.add(dest, data)
        return data

    # --- runs -------------------------------------------------------------------------------------
    def run(self, run: RunSummary) -> ReproRun:
        rid = run.id
        record = self.exp.run_record(rid)
        try:
            folder = self.exp.run_dir(rid)
        except PermissionDenied:
            folder = None
        copied: list[str] = []
        changed: list[str] = []
        recorded = {f.path: f.sha256 for f in (record.files if record else [])}
        if folder is not None:
            for name in RUN_FILES:
                data = self.copy(folder / name, f"runs/{rid}/{name}", max_bytes=MAX_RUN_FILE_BYTES)
                if data is None:
                    continue
                copied.append(name)
                if name in recorded and _sha(data) != recorded[name]:
                    changed.append(name)
        else:
            self.exclude(f"runs/{rid}", "outside_workspace")
        entries = self.exp.ledger(run_id=rid)
        self.add(
            f"runs/{rid}/ledger.jsonl",
            "".join(
                json.dumps(e.model_dump(mode="json", exclude_none=True), sort_keys=True) + "\n"
                for e in entries
            ).encode("utf-8"),
        )
        artifacts = [
            ReproArtifact(path=f.path, bytes=f.bytes, sha256=f.sha256)
            for f in (record.files if record else [])
            if f.path.startswith("artifacts/")
        ]
        prov = record.provenance if record else None
        exp_dir = self._experiment_dir(run.experiment_id)
        lock_data = None
        lock_rel = (prov.env_lock_path if prov else None) or ""
        if (
            exp_dir is not None
            and lock_rel
            and ".." not in PurePosixPath(lock_rel).parts
            and not lock_rel.startswith("/")
        ):
            lock_data, _ = _read(exp_dir / lock_rel, self.root, MAX_SMALL_FILE_BYTES)
        contract_data = (
            _read(exp_dir / "contract.yaml", self.root, MAX_SMALL_FILE_BYTES)[0] if exp_dir else None
        )
        commit = prov.git_commit if prov else None
        snapshot, tar = (
            self.code_snapshot(run.experiment_id, exp_dir, commit) if exp_dir else ("no_repo", None)
        )
        code_file = None
        if tar is not None and commit:
            code_file = f"experiments/{run.experiment_id}/code-{commit[:12]}.tar"
            self.add(code_file, tar)
        elif snapshot in ("too_large", "missing_commit", "no_repo", "failed") and commit:
            self.exclude(f"experiments/{run.experiment_id}/code", snapshot)
        data_status = self.exp.data_manifest(rid, record)["status"]
        return ReproRun(
            id=rid,
            experiment=run.experiment_id,
            point=run.point_id,
            mark=run.mark.value,
            provenance=run.provenance,
            missing_provenance=list(run.missing_provenance),
            command=record.command if record else None,
            seeds=prov.seeds if prov else None,
            data_manifest=data_status,
            env_lock=_file_status(prov.env_lock_sha256 if prov else None, lock_data),  # type: ignore[arg-type]
            contract=_file_status(prov.contract_sha256 if prov else None, contract_data),  # type: ignore[arg-type]
            code=ReproCode(
                commit=commit, dirty=prov.git_dirty if prov else None, snapshot=snapshot, file=code_file
            ),  # type: ignore[arg-type]
            files=copied,
            files_changed=changed,
            artifacts=artifacts,
        )

    def _experiment_dir(self, eid: str) -> Path | None:
        try:
            exp = self.exp.get_experiment(eid)
            return self.ws.paths.resolve_inside(exp.dir)
        except Exception:
            return None

    def experiment(self, eid: str) -> None:
        folder = self._experiment_dir(eid)
        if folder is None:
            self.exclude(f"experiments/{eid}", "missing")
            return
        base = f"experiments/{eid}"
        self.copy(folder / "contract.yaml", f"{base}/contract.yaml")
        for lock in ("env/uv.lock", "env/pixi.lock", "pixi.lock"):
            self.copy(folder / lock, f"{base}/{lock}")
        configs = folder / "configs"
        if configs.is_symlink():
            self.exclude(f"{base}/configs", "link")
        elif configs.is_dir():
            count = 0
            total = 0
            for dirpath, dirnames, filenames in os.walk(configs, followlinks=False):
                dirnames[:] = sorted(
                    d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink()
                )
                for name in sorted(filenames):
                    if name.startswith("."):
                        continue
                    path = Path(dirpath) / name
                    rel = path.relative_to(folder).as_posix()
                    if count >= MAX_CONFIG_FILES or total >= MAX_CONFIG_BYTES:
                        self.exclude(f"{base}/{rel}", "too_many")
                        continue
                    data = self.copy(path, f"{base}/{rel}", quiet_missing=False)
                    if data is not None:
                        count += 1
                        total += len(data)

    # --- data ---------------------------------------------------------------------------------
    def data(self) -> int:
        root = data_root(self.ws.paths)  # data/ may be a link to another disk (the user's choice)
        self.copy(root / MANIFEST_NAME, f"data/{MANIFEST_NAME}", root=root)
        self.copy(root / DATASHEET_NAME, f"data/{DATASHEET_NAME}", root=root)
        registry = DatasetService(self.ws).registry_json()
        self.add("data/datasets.json", _json_bytes(registry))
        return len(registry)


def _normalize_runs(exp: ExperimentService, runs: Iterable[str]) -> list[RunSummary]:
    out: dict[str, RunSummary] = {}
    for rid in runs:
        run = exp.get_run(rid)
        if not run.citable:
            raise RunNotCitable(f"run {run.id} is void and cannot be exported", details={"run": run.id})
        out[run.id] = run
    return list(out.values())


def _paper_scope(
    builder: _Builder, paper_id: str
) -> tuple[Any, list[str], list[ReproValue], list[ReproFigure], list[ReproTable]]:
    from orange_core.papers import PaperService
    from orange_core.papers.build import body_files
    from orange_core.papers.figures import provenance_path, script_not_shared
    from orange_core.papers.sanitize import sanitize_paper

    papers = PaperService(builder.ws)
    paper = papers.get(paper_id)
    toml = papers.read_toml(paper.id, sync=False)
    folder = papers.paper_dir(paper)
    lint = papers.lint_numbers(paper.id, record=False)
    by_key = papers._collect(toml).by_key()
    values = [
        ReproValue(key=k, entry=by_key[k].entry_id, run=by_key[k].run_id)
        for k in sorted(set(lint.keys_used)) if k in by_key
    ]  # fmt: skip
    run_ids = [v.run for v in values]
    present, _ = body_files(folder, toml)
    try:
        environments = papers._template(toml).spec.environments
    except Exception:
        environments = []
    report = sanitize_paper(
        folder, present, figures_dir=builder.ws.paths.results_figures, environments=environments
    )
    figures: list[ReproFigure] = []
    entry_runs = {e.id: e.run_id for e in builder.exp.ledger()}
    for written, image in sorted(report.graphics.items()):
        name = image.name
        dest = f"figures/{name}"
        if dest in builder.files:
            continue
        data = builder.copy(image, dest, max_bytes=MAX_FIGURE_BYTES, quiet_missing=False)
        prov_file = provenance_path(image)
        prov: dict[str, Any] = {}
        if prov_file is not None:
            raw = builder.copy(prov_file, f"figures/{prov_file.name}")
            try:
                prov = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                prov = {}
        if not isinstance(prov, dict):
            prov = {}
        if prov.get("tool") == "orange-chart":
            stem = Path(name).stem
            builder.copy(image.with_name(f"{stem}.chart.json"), f"figures/{stem}.chart.json")
            builder.copy(image.with_name(f"{stem}.svg"), f"figures/{stem}.svg")
        script = prov.get("script") if isinstance(prov.get("script"), str) else None
        script_included = False
        if script and not script.startswith("orange:") and script_not_shared(script):
            # Orange's internals, third-party full texts, datasets: never part of a package
            builder.exclude(f"figures/scripts/{script}", "not_shared")
        elif (
            script
            and not script.startswith("orange:")
            and ".." not in PurePosixPath(script).parts
            and not script.startswith("/")
        ):
            script_included = (
                builder.copy(builder.ws.paths.root / script, f"figures/scripts/{script}", quiet_missing=False)
                is not None
            )
        fig_runs = (
            [r for r in prov.get("runs", []) if isinstance(r, str)]
            if isinstance(prov.get("runs"), list)
            else []
        )
        fig_entries = (
            [e for e in prov.get("ledger_entries", []) if isinstance(e, str)]
            if isinstance(prov.get("ledger_entries"), list)
            else []
        )
        run_ids += fig_runs
        run_ids += [entry_runs[e] for e in fig_entries if e in entry_runs]
        try:
            source = image.resolve().relative_to(builder.root).as_posix()
        except ValueError:
            source = written
        figures.append(
            ReproFigure(
                path=dest, source=source, generator=prov.get("generator") if isinstance(prov.get("generator"), str) else None,
                tool=prov.get("tool") if isinstance(prov.get("tool"), str) else None, script=script,
                script_included=script_included, runs=fig_runs, ledger_entries=fig_entries,
                status="included" if data is not None else "missing",
            )
        )  # fmt: skip
    tables: list[ReproTable] = []
    for rel in report.files:
        if not rel.startswith("tables/") or not rel.endswith(".tex"):
            continue
        name = PurePosixPath(rel).name
        builder.copy(folder / rel, f"tables/{name}")
        stem = name[:-4]
        results_tables = builder.ws.paths.results_tables
        prov_raw = builder.copy(results_tables / f"{name}.provenance.json", f"tables/{name}.provenance.json")
        builder.copy(results_tables / f"{stem}.csv", f"tables/{stem}.csv")
        prov = {}
        try:
            prov = json.loads(prov_raw.decode("utf-8")) if prov_raw else {}
        except ValueError:
            prov = {}
        tables.append(
            ReproTable(
                path=f"tables/{name}", source=f"{paper.dir}/{rel}",
                runs=[r for r in prov.get("runs", []) if isinstance(r, str)] if isinstance(prov, dict) else [],
                keys=[k for k in prov.get("keys", []) if isinstance(k, str)] if isinstance(prov, dict) else [],
            )
        )  # fmt: skip
    # paper files
    for name in ("paper.toml", "values.json", "orange-values.tex"):
        builder.copy(folder / name, f"paper/{name}")
    build = paper.last_build.model_dump(mode="json", exclude_none=True) if paper.last_build else None
    builder.add("paper/build.json", _json_bytes(build or {}))
    return paper, run_ids, values, figures, tables


def build_repro(
    ws: Workspace,
    *,
    paper: str | None = None,
    runs: Sequence[str] = (),
    include_code: bool = True,
    now: datetime | None = None,
) -> ReproPackage:
    """Gather the package in memory (reads state and files only; see the module docstring)."""
    now = now or utcnow()
    builder = _Builder(ws, include_code=include_code)
    explicit = _normalize_runs(builder.exp, runs)
    values: list[ReproValue] = []
    figures: list[ReproFigure] = []
    tables: list[ReproTable] = []
    run_ids: list[str] = [r.id for r in explicit]
    paper_obj = None
    if paper:
        paper_obj, paper_runs, values, figures, tables = _paper_scope(builder, paper)
        run_ids += paper_runs
    known = {r.id: r for r in builder.exp.list_runs()}
    chosen: list[RunSummary] = []
    for rid in dict.fromkeys(run_ids):
        run = known.get(rid)
        if run is None:
            builder.exclude(f"runs/{rid}", "not_found")
        elif not run.citable:
            builder.exclude(f"runs/{rid}", "void")
        else:
            chosen.append(run)
    chosen.sort(key=lambda r: r.id)
    if not chosen:
        raise ReproNothingToExport(
            "nothing to export: no citable run is behind the paper or the selection",
            details={"paper": paper_obj.id if paper_obj else "", "runs": len(list(runs))},
        )
    repro_runs = [builder.run(r) for r in chosen]
    for eid in sorted({r.experiment_id for r in chosen}):
        builder.experiment(eid)
    datasets = builder.data()
    language = ws.config.locale.agent_language
    locale = normalize_locale(language)
    manifest = ReproManifest(
        orange_version=__version__,
        created_at=now,
        language=language,
        scope=ReproScope(paper=paper_obj.id if paper_obj else None, runs=[r.id for r in explicit]),
        runs=repro_runs,
        values=values,
        figures=figures,
        tables=tables,
        datasets=datasets,
        paper_build=paper_obj.last_build.model_dump(mode="json", exclude_none=True)
        if paper_obj and paper_obj.last_build
        else None,
        excluded=builder.excluded,
    )
    builder.add("README.md", _readme(manifest, locale).encode("utf-8"))
    manifest.files = {p: _sha(d) for p, d in sorted(builder.files.items())}
    warnings = _warnings(manifest)
    name = default_repro_name(paper_obj.id if paper_obj else None, [r.id for r in chosen], now)
    return ReproPackage(name=name, manifest=manifest, files=builder.files, warnings=warnings)


def _warnings(manifest: ReproManifest) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for run in manifest.runs:
        if run.provenance != "complete":
            out.append(
                {"code": "provenance_partial", "run": run.id, "detail": ", ".join(run.missing_provenance)}
            )
        if run.data_manifest == "differs":
            out.append({"code": "data_manifest_differs", "run": run.id})
        if run.files_changed:
            out.append({"code": "files_changed", "run": run.id, "detail": ", ".join(run.files_changed)})
        if run.code.snapshot in ("missing_commit", "no_repo", "too_large", "failed"):
            out.append({"code": f"code_{run.code.snapshot}", "run": run.id})
    for ex in manifest.excluded:
        if ex.reason in ("link", "outside_workspace", "too_large", "unreadable", "not_a_file", "not_shared"):
            out.append({"code": "file_excluded", "detail": f"{ex.item} ({ex.reason})"})
    return out


def _reason_text(tr: Any, reason: str) -> str:
    """Why a file was left out, in the README's language (``repro.readme.reason_<code>``; the code itself
    for a reason the catalogs do not know)."""
    key = f"reason_{reason}"
    text = tr(key)
    return reason if text == f"repro.readme.{key}" else text


def _readme(manifest: ReproManifest, locale: str) -> str:
    def tr(key: str, **args: Any) -> str:
        return t(f"repro.readme.{key}", locale, **args)

    lines = [f"# {tr('title')}", "", tr("intro"), ""]
    if manifest.scope.paper:
        lines += [tr("scope_paper", paper=manifest.scope.paper), ""]
    lines += [tr("scope_runs", runs=", ".join(r.id for r in manifest.runs)), "", f"## {tr('contents')}", ""]
    for key in ("contents_runs", "contents_experiments", "contents_data", "contents_paper", "contents_figures",
                "contents_checksums"):  # fmt: skip
        lines.append(f"- {tr(key)}")
    lines += ["", tr("no_data"), "", f"## {tr('how')}", ""]
    for run in manifest.runs:
        lines += [f"### {run.id} ({run.experiment})", ""]
        command = " ".join(run.command) if run.command else tr("no_command")
        lines.append(f"- {tr('command')}: `{command}`" if run.command else f"- {tr('command')}: {command}")
        if run.code.commit:
            dirty = (
                tr("dirty") if run.code.dirty else tr("clean") if run.code.dirty is False else tr("unknown")
            )
            lines.append(
                f"- {tr('code')}: `{run.code.commit}` ({dirty}) — {tr('snapshot_' + run.code.snapshot)}"
            )
        else:
            lines.append(f"- {tr('code')}: {tr('snapshot_not_recorded')}")
        lock_key = "lock_missing" if run.env_lock == "missing" else f"status_{run.env_lock}"
        lines.append(f"- {tr('env_lock')}: {tr(lock_key)}")
        lines.append(f"- {tr('contract')}: {tr('status_' + run.contract)}")
        lines.append(f"- {tr('data_manifest')}: {tr('data_' + run.data_manifest)}")
        if run.seeds:
            lines.append(f"- {tr('seeds')}: " + ", ".join(f"{k}={v}" for k, v in sorted(run.seeds.items())))
        if run.artifacts:
            lines.append(f"- {tr('artifacts', count=len(run.artifacts))}")
        if run.provenance != "complete":
            lines.append(f"- **{tr('partial', fields=', '.join(run.missing_provenance) or '—')}**")
        if run.files_changed:
            lines.append(f"- **{tr('files_changed', files=', '.join(run.files_changed))}**")
        lines.append("")
    if manifest.excluded:
        lines += [f"## {tr('excluded')}", ""]
        lines += [f"- `{ex.item}`: {_reason_text(tr, ex.reason)}" for ex in manifest.excluded]
        lines.append("")
    lines += [f"## {tr('verify')}", "", "```", "sha256sum -c CHECKSUMS.sha256", "```", ""]
    return "\n".join(lines)


def export_repro(
    ws: Workspace,
    *,
    paper: str | None = None,
    runs: Sequence[str] = (),
    out: str | os.PathLike[str] | None = None,
    as_zip: bool = True,
    include_code: bool = True,
    now: datetime | None = None,
) -> tuple[ReproPackage, PackWriteResult]:
    """Build and write a package; the default destination is ``results/repro/`` (git-ignored)."""
    pkg = build_repro(ws, paper=paper, runs=runs, include_code=include_code, now=now)
    default_dir = repro_dir(ws)
    if out is None or str(out) == "":
        ws.ensure_writable()  # results/repro/ is inside the workspace: none in a read-only one
        default_dir.mkdir(parents=True, exist_ok=True)
        if not _inside(default_dir, ws.paths.root):
            raise ReproDestinationInvalid(
                "results/repro leaves the workspace", details={"path": "results/repro", "reason": "internal"}
            )
        _ensure_ignored(ws)
    dest = resolve_destination(ws, out, pkg.name, as_zip=as_zip, default_dir=default_dir, errors=REPRO_ERRORS)
    return pkg, write_pack(pkg, dest, as_zip=as_zip, errors=REPRO_ERRORS)


def _ensure_ignored(ws: Workspace) -> None:
    from orange_core.workspace import REPRO_GITIGNORE_LINE, ensure_gitignore_line

    try:
        ensure_gitignore_line(ws.paths.gitignore, REPRO_GITIGNORE_LINE)
    except OSError as exc:
        log.warning("cannot add %s to .gitignore: %s", REPRO_GITIGNORE_LINE, exc)


def find_repro(ws: Workspace, name: str) -> Path:
    """A zip package in ``results/repro/`` by file name (download); refuses other names and links."""
    stem = name[:-4] if name.endswith(".zip") else ""
    if not stem.startswith("repro-") or any(ch not in _NAME_CHARS for ch in stem) or len(name) > 200:
        raise ReproNotFound(f"no reproduction package {name!r}", details={"name": name})
    root = repro_dir(ws)
    path = root / name
    if path.is_symlink() or not path.is_file() or path.resolve().parent != root.resolve():
        raise ReproNotFound(f"no reproduction package {name!r}", details={"name": name})
    return path.resolve()


# --- the writing package's old in-memory writer (frozen; papers/pack.py before streaming) ---------

_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


def _write_zip(fh: IO[bytes], files: Mapping[str, bytes], top: str) -> None:
    with zipfile.ZipFile(fh, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            info = zipfile.ZipInfo(f"{top}/{path}", date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)


def write_pack(
    pack: ReproPackage, dest: Path, *, as_zip: bool, errors: PackErrors = PackErrors()
) -> PackWriteResult:
    if dest.exists() or dest.is_symlink():
        raise errors.exists(f"{dest} already exists", details={"path": str(dest)})
    all_files = pack.all_files()
    total = sum(len(b) for b in all_files.values())
    try:
        if as_zip:
            top = dest.name[:-4] if dest.name.endswith(".zip") else dest.name
            fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
            try:
                with os.fdopen(fd, "wb") as fh:
                    _write_zip(fh, all_files, top)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o644)
                _rename_new(Path(tmp), dest, errors)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        else:
            tmp_dir = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent))
            try:
                for path, data in all_files.items():
                    target = tmp_dir / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                os.chmod(tmp_dir, 0o755)
                _rename_new(tmp_dir, dest, errors)
            except BaseException:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
    except (OrangeError, PermissionDenied):
        raise
    except OSError as exc:
        raise errors.failed(
            f"cannot write the package to {dest}: {exc.strerror or exc}",
            details={"path": str(dest), "reason": "no_space" if exc.errno == 28 else "write_failed"},
        ) from exc
    return PackWriteResult(path=dest, zip=as_zip, files=len(all_files), bytes=total)


def _rename_new(src: Path, dest: Path, errors: PackErrors = PackErrors()) -> None:
    if dest.exists() or dest.is_symlink():
        raise errors.exists(f"{dest} already exists", details={"path": str(dest)})
    os.rename(src, dest)
