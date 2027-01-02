"""Reproduction packages (plan §5.10 "导出复现包"; ``docs/dev/COMPUTE.md`` §12).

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
* ``experiments/<E>/`` — the experiment plans of the runs' research points (``contract.yaml`` and the earlier
  versions, as locked; not with ``include_plan=False``), ``configs/``, ``env/uv.lock`` / ``pixi.lock`` and, when
  the experiment's ``code/`` is a git repository that has the run's commit, ``code-<commit12>.tar`` — the
  commit's files as stored in git, read from the object database (``git ls-tree`` + ``git cat-file
  --batch``) and written by Orange, never through ``git archive``, which runs the repository's smudge
  filters (a command named by that repository's ``.git/config``); once per experiment and commit;
* ``env/<sha12>/`` — the environment lock each run used, found by the hash or path the run recorded
  (or, for an old import that named a path without a hash, by name); a lock several runs share is
  stored once, and a run whose lock is the experiment's own points at ``experiments/<E>/...``;
* ``data/`` — ``MANIFEST.sha256``, ``DATASHEET.md`` and ``datasets.json`` (the registry);
* ``paper/`` — ``paper.toml``, ``values.json``, ``orange-values.tex``, ``build.json`` (paper scope);
* ``figures/`` and ``tables/`` — the figures and tables the paper includes, with their provenance and,
  when it names a workspace file, the plotting script (``figures/scripts/<path>``).

Scope: a paper → the runs behind the ``\\ov`` / ``\\ovn`` keys its body uses plus the runs named by the
provenance of the figures and tables it includes; runs → those runs. A void run is never included.
Every file is read without following links and must lie inside the workspace.

Memory: the export (:func:`export_repro`) is a stream. Gathering keeps only each member's source (a path
to copy, a generator for generated text, or a code snapshot written to a temporary tar file), its size
and its SHA-256 — never its bytes. The manifest and ``CHECKSUMS.sha256`` are computed from those hashes,
then every member is written one at a time through a bounded buffer, so peak memory does not grow with
the package. :func:`build_repro` still materialises the whole package in memory for callers that need the
in-memory view (a preview, tests), deriving each member's hash and size from the bytes it returns so its
manifest and ``CHECKSUMS.sha256`` always agree with them; the export path does not use it for file contents.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any

from orange_core import __version__
from orange_core.clock import utcnow
from orange_core.compute.envlock import is_env_lock_name, looks_like_env_lock
from orange_core.compute.record import RunRecord
from orange_core.compute.spec import check_relative_path
from orange_core.datasets import DatasetService
from orange_core.datasets.manifest import DATASHEET_NAME, MANIFEST_NAME, data_root
from orange_core.errors import PermissionDenied
from orange_core.experiments import ExperimentService, RunNotCitable
from orange_core.experiments.importer import destination_name
from orange_core.experiments.model import RunSummary
from orange_core.i18n import normalize_locale, t
from orange_core.papers.pack import PackErrors, PackWriteResult, resolve_destination, write_pack
from orange_core.plans import PlanService, PlanVersion, PointPlan
from orange_core.plans.files import CONTRACT_FILE, contract_path
from orange_core.plans.rules import PlanCheck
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
    ReproPlan,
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
#: Bounded buffer every member is streamed through (hashing and writing); peak memory is a few of these.
_CHUNK = 1024 * 1024
_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)
_NAME_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_COMMIT_RE = re.compile(r"[0-9a-fA-F]{7,64}")
_MAX_LINKS = 40
_PATH_UNSAFE_RE = re.compile(r"[\x00-\x1f\x7f`]")


def _sanitize_lock_path(path: str) -> str:
    """A refused ``env_lock_path`` as it may appear in the README: every control character and backtick
    becomes ``?`` and it is cut to 200 characters, so it can never break out into a heading or code."""
    return _PATH_UNSAFE_RE.sub("?", path)[:200]


def _refused_lock_path_reason(path: str) -> str:
    """Why ``check_relative_path`` refused a lock path: ``outside_workspace`` when it is absolute, starts
    with ``~``, a backslash or a drive letter, or has a ``..`` part (``/`` or ``\\`` separators); every
    other refusal (inner backslash, control character, blank) is ``unreadable``."""
    if path.startswith(("/", "~", "\\")) or re.match(r"^[A-Za-z]:", path):
        return "outside_workspace"
    if ".." in re.split(r"[/\\]", path):
        return "outside_workspace"
    return "unreadable"


def _run_file_candidate(c: Path, folder: Path | None, run_files: set[str]) -> bool:
    """True when candidate ``c`` is a file of the run itself: inside the run folder and listed in
    ``record.files`` (such a file is eligible as the lock whatever its name)."""
    if folder is None:
        return False
    try:
        rel = c.relative_to(folder).as_posix()
    except ValueError:
        return False
    return rel in run_files


# ============================================================================================
# members: a package is a sorted map of path → member; a member is a source plus its hash and size
# ============================================================================================


@dataclass(frozen=True)
class _Copy:
    """A regular file inside ``root`` to copy (read without following a link, capped at ``max_bytes``)."""

    path: Path
    root: Path
    max_bytes: int


@dataclass(frozen=True)
class _Temp:
    """A file Orange produced (a code snapshot tar); streamed and removed when the package is done."""

    path: Path


@dataclass(frozen=True)
class _Bytes:
    """Small generated text (README, manifest, checksums, registries) kept in memory."""

    data: bytes


@dataclass(frozen=True)
class _Generated:
    """Generated text produced on demand (the run's ledger), so it is never held whole."""

    factory: Callable[[], Iterator[bytes]]


_Source = _Copy | _Temp | _Bytes | _Generated


@dataclass(frozen=True)
class _Member:
    sha: str
    size: int
    source: _Source


@dataclass
class ReproPackage:
    name: str
    manifest: ReproManifest
    files: Mapping[str, bytes]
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


def _open_regular(path: Path) -> tuple[IO[bytes] | None, str | None]:
    """Open ``path`` without following a link (``O_NOFOLLOW`` where available) and verify it is a regular
    file, or ``(None, reason)``: ``link``, ``not_a_file``, ``unreadable``. The caller closes the handle."""
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError as exc:
        return None, "link" if exc.errno == errno.ELOOP else "unreadable"
    try:
        fh = os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return None, "unreadable"
    try:
        regular = stat.S_ISREG(os.fstat(fh.fileno()).st_mode)
    except OSError:
        fh.close()
        return None, "unreadable"
    if not regular:
        fh.close()
        return None, "not_a_file"
    return fh, None


def _open_checked(path: Path, root: Path, max_bytes: int) -> tuple[IO[bytes] | None, str | None]:
    """An open binary file handle of a regular file inside ``root``, read without following a link, or
    ``(None, reason)``: ``missing``, ``link``, ``outside_workspace``, ``not_a_file``, ``too_large``,
    ``unreadable``. The caller closes the handle."""
    if path.is_symlink():
        return None, "link"
    if not path.exists():
        return None, "missing"
    if not _inside(path.parent, root) or not _inside(path, root):
        return None, "outside_workspace"
    fh, reason = _open_regular(path)
    if fh is None:
        return None, reason
    try:
        if os.fstat(fh.fileno()).st_size > max_bytes:
            fh.close()
            return None, "too_large"
    except OSError:
        fh.close()
        return None, "unreadable"
    return fh, None


def _open_temp(path: Path) -> tuple[IO[bytes] | None, str | None]:
    """A temporary file Orange produced, opened with the same no-follow, regular-file checks as
    :func:`_open_checked` (it lives in the system temp dir, so no workspace or size check applies)."""
    if path.is_symlink():
        return None, "link"
    if not path.exists():
        return None, "missing"
    return _open_regular(path)


def _read(path: Path, root: Path, max_bytes: int) -> tuple[bytes | None, str | None]:
    """``(bytes, None)`` of a regular file inside ``root`` read without following a link, else
    ``(None, reason)`` (see :func:`_open_checked`). Reads the whole file; for small files only."""
    fh, reason = _open_checked(path, root, max_bytes)
    if fh is None:
        return None, reason
    try:
        with fh:
            data = fh.read(max_bytes + 1)
    except OSError:
        return None, "unreadable"
    if len(data) > max_bytes:
        return None, "too_large"
    return data, None


def _hash_copy(src: Path, root: Path, max_bytes: int) -> tuple[str | None, int, str | None]:
    """``(sha256, size, None)`` of a checked file streamed through :data:`_CHUNK`, else
    ``(None, 0, reason)``. Never holds the file whole."""
    fh, reason = _open_checked(src, root, max_bytes)
    if fh is None:
        return None, 0, reason
    digest = hashlib.sha256()
    total = 0
    try:
        with fh:
            while total <= max_bytes:
                chunk = fh.read(min(_CHUNK, max_bytes + 1 - total))
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)
    except OSError:
        return None, 0, "unreadable"
    if total > max_bytes:
        return None, 0, "too_large"
    return digest.hexdigest(), total, None


def _hash_stream(chunks: Iterable[bytes]) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    for chunk in chunks:
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def _temp_chunks(path: Path) -> Iterator[bytes]:
    """Stream a temporary file Orange produced through the same checked open as every other read."""
    fh, reason = _open_temp(path)
    if fh is None:
        raise ReproWriteFailed(
            f"cannot read the temporary file {path} ({reason})",
            details={"path": str(path), "reason": reason or "unreadable"},
        )
    with fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            yield chunk


def _hash_temp(path: Path) -> tuple[str, int]:
    return _hash_stream(_temp_chunks(path))


def _chunks(source: _Source) -> Iterator[bytes]:
    """The member's bytes as a stream of bounded chunks (re-reads a copied file; never holds it whole)."""
    if isinstance(source, _Bytes):
        yield source.data
    elif isinstance(source, _Generated):
        yield from source.factory()
    elif isinstance(source, _Temp):
        yield from _temp_chunks(source.path)
    else:
        fh, reason = _open_checked(source.path, source.root, source.max_bytes)
        if fh is None:
            raise ReproWriteFailed(
                f"cannot read {source.path} while writing the package ({reason})",
                details={"path": str(source.path), "reason": reason or "unreadable"},
            )
        with fh:
            remaining = source.max_bytes + 1
            while remaining > 0:
                chunk = fh.read(min(_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk


def _read_all(source: _Source) -> bytes:
    return b"".join(_chunks(source))


def _verified_chunks(member: _Member) -> Iterator[bytes]:
    """Stream a member while re-hashing it; refuse a file that changed since it was gathered, so the
    written package always matches its manifest and ``CHECKSUMS.sha256``."""
    digest = hashlib.sha256()
    total = 0
    for chunk in _chunks(member.source):
        digest.update(chunk)
        total += len(chunk)
        yield chunk
    if digest.hexdigest() != member.sha or total != member.size:
        raise ReproWriteFailed(
            "a file changed while the package was written", details={"reason": "changed"}
        )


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


class _BlobReader:
    """A bounded ``read`` view of ``git cat-file --batch`` stdout for one blob, so a blob of any size
    streams into the tar without being held whole."""

    def __init__(self, fh: IO[bytes], size: int, deadline: float) -> None:
        self._fh = fh
        self._left = size
        self._deadline = deadline

    def read(self, n: int = -1) -> bytes:
        if self._left <= 0:
            return b""
        if time.monotonic() > self._deadline:
            raise TimeoutError("git cat-file timed out")
        want = self._left if n < 0 else min(n, self._left)
        data = self._fh.read(want)
        if not data:
            raise ValueError("git cat-file ended before the blob was complete")
        self._left -= len(data)
        return data


def _read_exactly(fh: IO[bytes], size: int, deadline: float) -> bytes:
    out = bytearray()
    while len(out) < size:
        if time.monotonic() > deadline:
            raise TimeoutError("git cat-file timed out")
        chunk = fh.read(size - len(out))
        if not chunk:
            raise ValueError("git cat-file ended before the blob was complete")
        out += chunk
    return bytes(out)


def _tree_tar(code: Path, commit: str) -> tuple[str, Path | None]:
    """The commit's files as a tar written to a temporary file, streamed from git's object database.

    ``git archive`` is not used: it converts every file as a checkout would, which runs the smudge filter
    (``filter.<name>.smudge``) a ``.gitattributes`` names — a command from the repository's own config.
    ``git ls-tree`` and ``git cat-file --batch`` (without ``--filters``) never convert, so the files are
    exactly as stored in git (an LFS pointer stays a pointer; ``export-ignore`` / ``export-subst`` do not
    apply). Deterministic: entries sorted by path, mtime = the commit's committer time, uid / gid 0, no
    user names, mode 0644 / 0755 from git, symlinks as links; submodules are left out. Each blob is read
    from the batch pipe straight into the tar through a bounded buffer (a blob shared by several paths is
    re-read from the object database rather than buffered), so peak memory does not grow with the code."""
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
    entries.sort()
    fd, tar_path = tempfile.mkstemp(prefix="orange-repro-code-", suffix=".tar")
    proc: subprocess.Popen[bytes] | None = None
    try:
        with os.fdopen(fd, "wb") as out_fh:
            with tarfile.open(fileobj=out_fh, mode="w", format=tarfile.PAX_FORMAT) as tar:
                if entries:
                    exe = shutil.which("git")
                    if exe is None:
                        raise ValueError("git is not installed")
                    proc = subprocess.Popen(
                        [exe, "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "cat-file", "--batch"],
                        cwd=code,
                        env=_git_env(),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                    )
                    deadline = time.monotonic() + _GIT_TIMEOUT_S
                    assert proc.stdin is not None and proc.stdout is not None
                    for path, mode, oid in entries:
                        if time.monotonic() > deadline:
                            raise TimeoutError("git cat-file timed out")
                        proc.stdin.write((oid + "\n").encode("ascii"))
                        proc.stdin.flush()
                        header = proc.stdout.readline().split()
                        if (
                            len(header) != 3
                            or header[0] != oid.encode("ascii")
                            or header[1] != b"blob"
                            or not header[2].isdigit()
                        ):
                            raise ValueError(f"unexpected cat-file reply for {oid}")
                        size = int(header[2])
                        info = tarfile.TarInfo(path)
                        info.mtime = mtime
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        if mode == "120000":
                            info.type = tarfile.SYMTYPE
                            info.linkname = _read_exactly(proc.stdout, size, deadline).decode(
                                "utf-8", "surrogateescape"
                            )
                            info.mode = 0o777
                            tar.addfile(info)
                        else:
                            info.mode = 0o755 if mode == "100755" else 0o644
                            info.size = size
                            tar.addfile(info, _BlobReader(proc.stdout, size, deadline))
                        if proc.stdout.read(1) != b"\n":
                            raise ValueError("git cat-file blob was not newline-terminated")
                    proc.stdin.close()
                    if proc.wait(timeout=max(1.0, deadline - time.monotonic())) != 0:
                        raise ValueError("git cat-file failed")
        return "included", Path(tar_path)
    except (tarfile.TarError, UnicodeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        log.warning("repro: cannot write the code snapshot of %s at %s: %s", code, commit[:12], exc)
        Path(tar_path).unlink(missing_ok=True)
        return "failed", None
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    pipe.close()


def _code_snapshot(code: Path, commit: str | None, *, include: bool) -> tuple[str, Path | None]:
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


def _plan_path(plan: PointPlan, version: PlanVersion) -> str:
    """Where a version goes in the package: as in the project, in the folder named by the experiment's id."""
    folder, name = contract_path(plan, version).rsplit("/", 1)
    return f"{folder.partition('-')[0]}/{name}"


@dataclass(frozen=True)
class _LockFile:
    """A readable lock file that may be shared: where it is, its content and its name in the package."""

    path: Path
    sha: str
    size: int

    @property
    def dest(self) -> str:
        return f"env/{self.sha[:12]}/{_PATH_UNSAFE_RE.sub('_', self.path.name)}"


@dataclass
class _RunLock:
    """What one run recorded about its environment lock and what was found for it."""

    experiment: str
    sha: str | None = None
    recorded: bool = False
    found: _LockFile | None = None
    """The file with the recorded hash, else the first other file that may stand in for it."""
    problem: tuple[str, str] | None = None


class _Builder:
    def __init__(self, ws: Workspace, *, include_code: bool, include_plan: bool) -> None:
        self.ws = ws
        self.root = ws.paths.root.resolve()
        self.exp = ExperimentService(ws)
        self.include_code = include_code
        self.include_plan = include_plan
        self.files: dict[str, _Member] = {}
        self.temps: list[Path] = []
        self.excluded: list[ReproExcluded] = []
        self.warnings: list[dict[str, str]] = []
        self.exp_locks: dict[str, dict[str, str]] = {}
        """Experiment → lock SHA-256 → package path of the experiment's own copy."""
        self.run_locks: dict[str, _RunLock] = {}
        """Run id → what was found for its environment lock (decided in :meth:`finalize_locks`)."""
        self._private_dirs: set[tuple[int, int]] | None = None
        self.plan_service = PlanService(ws)
        every = tuple(ws.state.plans.plans.values())
        self.plan_files = {_plan_path(plan, version) for plan in every for version in plan.versions}
        """Where a plan that was locked in Orange goes, whatever lies there in the project."""
        self.plans: dict[str, PlanCheck] = {}
        """Research point → its locked experiment plan (:meth:`point_plans`)."""
        self._snapshots: dict[tuple[str, str], tuple[str, _Member | None]] = {}
        """Code snapshot per (experiment, commit): several runs of one commit read git once."""

    def add(self, path: str, data: bytes) -> None:
        self.files[path] = _Member(_sha(data), len(data), _Bytes(data))

    def add_generated(self, path: str, factory: Callable[[], Iterator[bytes]]) -> None:
        sha, size = _hash_stream(factory())
        self.files[path] = _Member(sha, size, _Generated(factory))

    def exclude(self, item: str, reason: str) -> None:
        if not any(ex.item == item and ex.reason == reason for ex in self.excluded):
            self.excluded.append(ReproExcluded(item=item, reason=reason))

    def code_snapshot(self, eid: str, exp_dir: Path, commit: str | None) -> tuple[str, _Member | None]:
        if not commit or not self.include_code:
            status, _ = _code_snapshot(exp_dir / "code", commit, include=self.include_code)
            return status, None
        key = (eid, commit.lower())
        if key not in self._snapshots:
            status, tar_path = _code_snapshot(exp_dir / "code", commit, include=True)
            member = None
            if tar_path is not None:
                self.temps.append(tar_path)
                sha, size = _hash_temp(tar_path)
                member = _Member(sha, size, _Temp(tar_path))
            self._snapshots[key] = (status, member)
        return self._snapshots[key]

    def copy(
        self,
        src: Path,
        dest: str,
        *,
        max_bytes: int = MAX_SMALL_FILE_BYTES,
        quiet_missing: bool = True,
        root: Path | None = None,
    ) -> _Member | None:
        """Add ``src`` as ``dest`` (streamed, hashed, not held); ``root``: the folder it must stay in."""
        source = _Copy(src, root or self.root, max_bytes)
        sha, size, reason = _hash_copy(src, root or self.root, max_bytes)
        if sha is None:
            if not (quiet_missing and reason == "missing"):
                self.exclude(dest, reason or "unreadable")
            return None
        member = _Member(sha, size, source)
        self.files[dest] = member
        return member

    # --- runs -------------------------------------------------------------------------------------
    def _private_ids(self) -> set[tuple[int, int]]:
        """``(device, inode)`` of the folders whose files are never shared. The identity decides, not the
        spelling: a link ``data -> store`` makes ``store`` private too, whatever name leads there."""
        if self._private_dirs is None:
            found = set()
            for rel in ("data", ".orange", ".orange-cache", "references/pdf", "references/parsed"):
                with contextlib.suppress(OSError, RuntimeError):
                    info = (self.root / rel).stat()
                    found.add((info.st_dev, info.st_ino))
            self._private_dirs = found
        return self._private_dirs

    def _passed(self, path: Path) -> list[Path] | None:
        """Every file and folder a lookup of ``path`` passes, link by link, relative to the workspace
        (``None`` when it leaves the workspace). Resolving all links at once would hide a private folder
        in the middle (``open -> data/sub``, ``data/sub -> ../store``)."""
        try:
            todo = list(path.relative_to(self.root).parts)
        except ValueError:
            return None
        at: list[str] = []
        passed: list[Path] = []
        links = 0
        while todo:
            part = todo.pop(0)
            if part == "..":
                if not at:
                    return None
                at.pop()
                continue
            at.append(part)
            here = self.root.joinpath(*at)
            passed.append(Path(*at))
            if not here.is_symlink():
                continue
            links += 1
            if links > _MAX_LINKS:
                return None
            target = Path(os.readlink(here))
            at.pop()
            if target.is_absolute():
                base = next((b for b in (target, *target.parents) if b.exists() and b.samefile(self.root)), None)
                if base is None:
                    return None
                at, target = [], target.relative_to(base)
            todo = [*target.parts, *todo]
        return passed

    def lock_refusal(self, path: Path) -> str | None:
        """Why a readable file inside the workspace may not be packed as an environment lock, or ``None``:
        ``hidden_file`` when anything on its way starts with a dot (``.env``, ``.aws/credentials``,
        ``.ssh/…`` hold secrets), ``not_shared`` inside a folder that is never shared, ``link`` for a
        hard link (the same file may also be a data file or lie outside the workspace)."""
        from orange_core.papers.figures import script_not_shared

        try:
            passed = self._passed(path)
            if passed is None:
                return "outside_workspace"
            for rel in passed:
                if script_not_shared(rel.as_posix()):
                    return "not_shared"
                if rel.name.startswith("."):
                    return "hidden_file"
                info = (self.root / rel).stat()
                if (info.st_dev, info.st_ino) in self._private_ids():
                    return "not_shared"
            return "link" if path.stat().st_nlink > 1 else None
        except (OSError, RuntimeError, ValueError):
            return "outside_workspace"

    def find_env_lock(
        self, run: RunSummary, record: RunRecord | None, folder: Path | None, exp_dir: Path | None
    ) -> None:
        """Find the run's environment lock (``docs/dev/COMPUTE.md`` §12); :meth:`finalize_locks` decides.

        Looks where the run's ``env_lock_path`` points (run folder, the imported ``artifacts/`` name,
        experiment folder, workspace root), then at the run's files whose hash is the recorded one. The
        file with the recorded hash is taken; otherwise the first readable one that has a known lock name
        or is a file of the run itself. ``run.json`` may come from anyone, so a file that is not the run's
        own counts only under a name locks go by (:func:`looks_like_env_lock`), whatever its hash:
        ``keys/credentials`` or ``extra/patients.csv`` is never one. Nor is one :meth:`lock_refusal` refuses."""
        prov = record.provenance if record else None
        h = prov.env_lock_sha256 if prov else None
        p = prov.env_lock_path if prov else None
        rid = run.id
        out = self.run_locks[rid] = _RunLock(experiment=run.experiment_id, sha=h, recorded=bool(h or p))
        if not out.recorded:
            return
        problems: list[tuple[str, str]] = []
        candidates: dict[Path, None] = {}
        run_files = {f.path for f in record.files} if record else set()

        def shown(c: Path) -> str:
            try:
                return _sanitize_lock_path(c.relative_to(self.root).as_posix())
            except ValueError:
                return _sanitize_lock_path(str(c))

        rel: str | None = None
        if p:
            try:
                rel = check_relative_path(p)
            except ValueError:
                problems.append((f"runs/{rid}: {_sanitize_lock_path(p)}", _refused_lock_path_reason(p)))
        if rel is not None:
            if folder is not None:
                candidates[folder / rel] = None
                candidates[folder / destination_name(rel)] = None
            if exp_dir is not None:
                candidates[exp_dir / rel] = None
            candidates[self.root / rel] = None
        if h and record is not None and folder is not None:
            for f in sorted(record.files, key=lambda f: f.path):
                if f.sha256 != h:
                    continue
                try:
                    candidates[folder / check_relative_path(f.path)] = None
                except ValueError:
                    continue
        for c in candidates:
            sha, size, reason = _hash_copy(c, self.root, MAX_SMALL_FILE_BYTES)
            if sha is None:
                if reason != "missing":
                    problems.append((shown(c), reason or "unreadable"))
                continue
            refused = self.lock_refusal(c)
            if refused is not None:
                problems.append((shown(c), refused))
                continue
            own = _run_file_candidate(c, folder, run_files)
            if not own and not looks_like_env_lock(c.name):
                problems.append((shown(c), "not_a_lock"))
                continue
            if h and sha == h:
                out.found = _LockFile(c, sha, size)
                return
            if out.found is None and (own or is_env_lock_name(c.name)):
                out.found = _LockFile(c, sha, size)
        out.problem = problems[0] if problems else None

    def finalize_locks(self, repro_runs: list[ReproRun]) -> None:
        """Decide every run's lock once all runs are known, so the answer does not depend on their order.

        A recorded hash that any lock of the package's runs or experiments has is ``match`` (the
        experiment's own copy first). Otherwise the run's own file is included as ``differs`` (a hash was
        recorded) or ``not_recorded`` (included but unchecked); without one the run is ``missing`` and its
        first problem is listed in ``excluded``. Each content is stored once; only named files are."""
        files: dict[str, _LockFile] = {}
        for lock in self.run_locks.values():
            if lock.found is not None:
                known = files.get(lock.found.sha)
                key = (lock.found.path.name, lock.found.path.as_posix())
                if known is None or key < (known.path.name, known.path.as_posix()):
                    files[lock.found.sha] = lock.found
        copies: dict[str, str] = {}
        for own in self.exp_locks.values():
            for sha, dest in own.items():
                copies[sha] = min(dest, copies.get(sha, dest))

        def place(lock: _RunLock, sha: str) -> str | None:
            dest = self.exp_locks.get(lock.experiment, {}).get(sha) or copies.get(sha)
            if dest is None and sha in files:
                dest = files[sha].dest
                source = _Copy(files[sha].path, self.root, MAX_SMALL_FILE_BYTES)
                self.files[dest] = _Member(sha, files[sha].size, source)
            return dest

        for i, r in enumerate(repro_runs):
            lock = self.run_locks[r.id]
            status, dest = "missing", None
            if not lock.recorded:
                status = "not_recorded"
            elif lock.sha and (dest := place(lock, lock.sha)) is not None:
                status = "match"
            elif lock.found is not None:
                status, dest = ("differs" if lock.sha else "not_recorded"), place(lock, lock.found.sha)
            elif lock.problem is not None:
                self.exclude(*lock.problem)
            repro_runs[i] = r.model_copy(update={"env_lock": status, "env_lock_file": dest})

    def point_plans(self, runs: Iterable[RunSummary]) -> list[ReproPlan]:
        """Add every version of the experiment plans of the research points that ``runs`` belong to, as locked. The
        text comes from the log: the files in the project are copies, which may be edited, old or missing."""
        out = []
        for pid in sorted({pid for run in runs if (pid := self.plan_service.point_of(run))}):
            card = self.ws.state.points.get(pid)
            check = self.plan_service.check(card, ()) if card is not None else None
            if check is None:
                continue
            self.plans[pid] = check
            for v in check.plan.versions if self.include_plan else ():
                path = _plan_path(check.plan, v)
                self.add(path, v.contract.encode("utf-8"))
                out.append(
                    ReproPlan(point=pid, version=v.version, locked_at=v.locked_at, sha256=v.sha256, file=path)
                )
        return out

    def plan(self, run: RunSummary, exp_dir: Path | None, recorded: str | None) -> dict[str, Any]:
        """What the manifest says about the experiment plan of ``run``: that of its research point, else a
        ``contract.yaml`` that did not come from Orange and lies in the folder of its experiment. A hash that the
        run recorded decides between them, and between the versions."""
        files: dict[str, str] = {}
        """SHA-256 → path in the package."""
        file, about = None, {}
        check = self.plans.get(self.plan_service.point_of(run) or "")
        if check is not None:
            versions, at_start = check.plan.versions, list(check.in_force(run))
            files = {v.sha256: _plan_path(check.plan, v) for v in versions}
            number = at_start[0] if len(at_start) == 1 else 0
            file = _plan_path(check.plan, versions[(number or len(versions)) - 1])
            said = check.plan.runs.get(run.id)
            left_out = said is not None and said.kind == "none"
            about = {"plan_at_start": at_start, "plan_left_out": True if left_out else None}
        other = f"experiments/{run.experiment_id}/{CONTRACT_FILE}"
        if exp_dir is not None and other not in self.plan_files:
            sha, _, reason = _hash_copy(exp_dir / CONTRACT_FILE, self.root, MAX_SMALL_FILE_BYTES)
            if sha is not None:
                files.setdefault(sha, other)
                file = file or other
            elif reason != "missing":
                self.exclude(other, reason or "unreadable")
        found = files.get(recorded or "")
        file = found or file
        if file is None:
            return {"contract": "missing"} if recorded else {}
        if not self.include_plan:
            return {"contract": "excluded"}
        if exp_dir is not None and file not in self.files:  # not from Orange: a file of the project
            self.copy(exp_dir / CONTRACT_FILE, file)
        return {
            "contract": "match" if found else "differs" if recorded else "not_recorded",
            "contract_file": file,
            **about,
        }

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
                member = self.copy(folder / name, f"runs/{rid}/{name}", max_bytes=MAX_RUN_FILE_BYTES)
                if member is None:
                    continue
                copied.append(name)
                if name in recorded and member.sha != recorded[name]:
                    changed.append(name)
        else:
            self.exclude(f"runs/{rid}", "outside_workspace")

        def ledger_lines() -> Iterator[bytes]:
            for e in self.exp.ledger(run_id=rid):
                yield (json.dumps(e.model_dump(mode="json", exclude_none=True), sort_keys=True) + "\n").encode(
                    "utf-8"
                )

        self.add_generated(f"runs/{rid}/ledger.jsonl", ledger_lines)
        artifacts = [
            ReproArtifact(path=f.path, bytes=f.bytes, sha256=f.sha256)
            for f in (record.files if record else [])
            if f.path.startswith("artifacts/")
        ]
        prov = record.provenance if record else None
        exp_dir = self._experiment_dir(run.experiment_id)
        self.find_env_lock(run, record, folder, exp_dir)
        commit = prov.git_commit if prov else None
        snapshot, member = (
            self.code_snapshot(run.experiment_id, exp_dir, commit) if exp_dir else ("no_repo", None)
        )
        code_file = None
        if member is not None and commit:
            code_file = f"experiments/{run.experiment_id}/code-{commit[:12]}.tar"
            self.files[code_file] = member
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
            env_lock="missing",  # decided for all runs together in finalize_locks
            env_lock_file=None,
            **self.plan(run, exp_dir, prov.contract_sha256 if prov else None),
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

    def experiment_locks(self, eid: str) -> None:
        """Copy the experiment's own locks to ``experiments/<E>/...`` and remember them for de-duplication
        (called before the runs, so a run whose lock is the experiment's points at that copy)."""
        folder = self._experiment_dir(eid)
        if folder is None:
            return
        base = f"experiments/{eid}"
        for lock in ("env/uv.lock", "env/pixi.lock", "pixi.lock"):
            reason = self.lock_refusal(folder / lock) if (folder / lock).is_file() else None
            if reason is not None:
                self.exclude(f"{base}/{lock}", reason)
                continue
            member = self.copy(folder / lock, f"{base}/{lock}")
            if member is not None:
                self.exp_locks.setdefault(eid, {}).setdefault(member.sha, f"{base}/{lock}")

    def experiment(self, eid: str) -> None:
        folder = self._experiment_dir(eid)
        if folder is None:
            self.exclude(f"experiments/{eid}", "missing")
            return
        base = f"experiments/{eid}"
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
                    member = self.copy(path, f"{base}/{rel}", quiet_missing=False)
                    if member is not None:
                        count += 1
                        total += member.size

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
        member = builder.copy(image, dest, max_bytes=MAX_FIGURE_BYTES, quiet_missing=False)
        prov_file = provenance_path(image)
        prov: dict[str, Any] = {}
        if prov_file is not None:
            builder.copy(prov_file, f"figures/{prov_file.name}")
            raw, _ = _read(prov_file, builder.root, MAX_SMALL_FILE_BYTES)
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
                status="included" if member is not None else "missing",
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
        builder.copy(results_tables / f"{name}.provenance.json", f"tables/{name}.provenance.json")
        builder.copy(results_tables / f"{stem}.csv", f"tables/{stem}.csv")
        prov_raw, _ = _read(results_tables / f"{name}.provenance.json", builder.root, MAX_SMALL_FILE_BYTES)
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


@dataclass
class _Collection:
    """Everything gathered for a package, with each member's source, hash and size — never its bytes."""

    name: str
    manifest: ReproManifest
    members: dict[str, _Member]
    warnings: list[dict[str, str]]
    temps: list[Path]

    def manifest_bytes(self) -> bytes:
        return _json_bytes(self.manifest.model_dump(mode="json", exclude_none=True))

    def final_members(self) -> dict[str, _Member]:
        """The content members plus ``manifest.json`` and ``CHECKSUMS.sha256``, sorted by path (the same
        order and bytes :meth:`ReproPackage.all_files` produces)."""
        out = dict(sorted(self.members.items()))
        manifest = self.manifest_bytes()
        out[MANIFEST_FILE] = _Member(_sha(manifest), len(manifest), _Bytes(manifest))
        checksums = "".join(f"{m.sha}  {p}\n" for p, m in sorted(out.items())).encode("utf-8")
        out[CHECKSUMS_FILE] = _Member(_sha(checksums), len(checksums), _Bytes(checksums))
        return dict(sorted(out.items()))


def _collect(
    ws: Workspace,
    *,
    paper: str | None,
    runs: Sequence[str],
    include_code: bool,
    include_plan: bool,
    now: datetime,
) -> _Collection:
    builder = _Builder(ws, include_code=include_code, include_plan=include_plan)
    try:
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
        for eid in sorted({r.experiment_id for r in chosen}):
            builder.experiment_locks(eid)
        plans = builder.point_plans(chosen)
        repro_runs = [builder.run(r) for r in chosen]
        for eid in sorted({r.experiment_id for r in chosen}):
            builder.experiment(eid)
        datasets = builder.data()
        builder.finalize_locks(repro_runs)
        language = ws.config.locale.agent_language
        locale = normalize_locale(language)
        manifest = ReproManifest(
            orange_version=__version__,
            created_at=now,
            language=language,
            scope=ReproScope(paper=paper_obj.id if paper_obj else None, runs=[r.id for r in explicit]),
            runs=repro_runs,
            plans=plans,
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
        manifest.files = {p: m.sha for p, m in sorted(builder.files.items())}
        warnings = _warnings(manifest)
        name = default_repro_name(paper_obj.id if paper_obj else None, [r.id for r in chosen], now)
        return _Collection(
            name=name, manifest=manifest, members=builder.files, warnings=warnings, temps=builder.temps
        )
    except BaseException:
        _cleanup_temps(builder.temps)
        raise


def _cleanup_temps(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.warning("repro: cannot remove the temporary snapshot %s", path)


def build_repro(
    ws: Workspace,
    *,
    paper: str | None = None,
    runs: Sequence[str] = (),
    include_code: bool = True,
    include_plan: bool = True,
    now: datetime | None = None,
) -> ReproPackage:
    """Gather the package in memory (reads state and files only; see the module docstring). Each member is
    read once here and its hash and size come from those bytes, so ``manifest.files``, ``CHECKSUMS.sha256``
    and ``files`` always agree, even if a file changed while gathering. The export path streams instead;
    this stays for callers that need the whole package as bytes (a preview, tests)."""
    now = now or utcnow()
    col = _collect(
        ws, paper=paper, runs=runs, include_code=include_code, include_plan=include_plan, now=now
    )
    try:
        files: dict[str, bytes] = {}
        members: dict[str, _Member] = {}
        for path, member in col.members.items():
            data = _read_all(member.source)
            files[path] = data
            members[path] = _Member(_sha(data), len(data), _Bytes(data))
    finally:
        _cleanup_temps(col.temps)
    col.manifest.files = {p: m.sha for p, m in sorted(members.items())}
    return ReproPackage(name=col.name, manifest=col.manifest, files=files, warnings=col.warnings)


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
        if run.env_lock == "differs":
            out.append({"code": "env_lock_differs", "run": run.id, "detail": run.env_lock_file or ""})
        if run.env_lock == "missing":
            out.append({"code": "env_lock_missing", "run": run.id})
        if run.code.snapshot in ("missing_commit", "no_repo", "too_large", "failed"):
            out.append({"code": f"code_{run.code.snapshot}", "run": run.id})
    for ex in manifest.excluded:
        if ex.reason in (
            "link", "outside_workspace", "too_large", "unreadable", "not_a_file", "not_shared", "hidden_file",
            "not_a_lock",
        ):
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
    contents_keys = ["contents_runs", "contents_experiments"]
    if manifest.plans:
        contents_keys.append("contents_plan")
    if any(r.env_lock_file and r.env_lock_file.startswith("env/") for r in manifest.runs):
        contents_keys.append("contents_env")
    contents_keys += ["contents_data", "contents_paper", "contents_figures", "contents_checksums"]
    for key in contents_keys:
        lines.append(f"- {tr(key)}")
    lines += ["", tr("no_data"), ""]
    if manifest.plans:
        lines += [f"## {tr('plan')}", "", tr("plan_about"), ""]
        for plan in manifest.plans:
            date = f"{plan.locked_at:%Y-%m-%d %H:%M:%S} UTC"
            named = tr("plan_version", point=plan.point, version=plan.version, date=date)
            lines.append(f"- {named}: `{plan.file}`")
        lines.append("")
    lines += [f"## {tr('how')}", ""]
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
        if run.env_lock_file:
            status_key = "status_unchecked" if run.env_lock == "not_recorded" else f"status_{run.env_lock}"
            lines.append(f"- {tr('env_lock')}: `{run.env_lock_file}` — {tr(status_key)}")
        else:
            status_key = "lock_missing" if run.env_lock == "missing" else f"status_{run.env_lock}"
            lines.append(f"- {tr('env_lock')}: {tr(status_key)}")
        if run.contract is not None:
            file = f"`{run.contract_file}` — " if run.contract_file else ""
            lines.append(f"- {tr('contract')}: {file}{tr(f'plan_{run.contract}')}")
            if file and all(plan.file != run.contract_file for plan in manifest.plans):
                lines.append(f"- {tr('plan_not_orange')}")
        if run.plan_at_start:
            first, *more = run.plan_at_start
            when = tr("plan_start_unknown" if more else "plan_start_version" if first else "plan_start_before", version=first)
            lines.append(f"- {tr('plan_start')}: {when}")
        if run.plan_left_out:
            lines.append(f"- {tr('plan_left_out')}")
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


class _LazyFiles(Mapping[str, bytes]):
    """The in-memory view of a streamed package, materialised on demand (the export never holds it).
    Membership, length and iteration work from the keys alone — they never read a member's content."""

    def __init__(self, members: Mapping[str, _Member]) -> None:
        self._members = members

    def __getitem__(self, key: str) -> bytes:
        return _read_all(self._members[key].source)

    def __contains__(self, key: object) -> bool:
        return key in self._members

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._members))

    def __len__(self) -> int:
        return len(self._members)


class _StreamPack:
    """Adapts a collection to the writing package's streaming writer: ``iter_files`` yields each member
    (path, chunks) in sorted order, re-hashing as it goes so a changed file is refused."""

    def __init__(self, col: _Collection) -> None:
        self._col = col

    def iter_files(self) -> Iterator[tuple[str, Iterator[bytes]]]:
        for path, member in self._col.final_members().items():
            yield path, _verified_chunks(member)


def export_repro(
    ws: Workspace,
    *,
    paper: str | None = None,
    runs: Sequence[str] = (),
    out: str | os.PathLike[str] | None = None,
    as_zip: bool = True,
    include_code: bool = True,
    include_plan: bool = True,
    now: datetime | None = None,
) -> tuple[ReproPackage, PackWriteResult]:
    """Build and write a package as a stream; the default destination is ``results/repro/`` (git-ignored).

    Peak memory is bounded by the streaming buffer, not the package size: members are gathered as sources
    with their hashes, then written one at a time. The returned package's ``files`` is a lazy view."""
    now = now or utcnow()
    col = _collect(
        ws, paper=paper, runs=runs, include_code=include_code, include_plan=include_plan, now=now
    )
    try:
        default_dir = repro_dir(ws)
        if out is None or str(out) == "":
            ws.ensure_writable()  # results/repro/ is inside the workspace: none in a read-only one
            default_dir.mkdir(parents=True, exist_ok=True)
            if not _inside(default_dir, ws.paths.root):
                raise ReproDestinationInvalid(
                    "results/repro leaves the workspace",
                    details={"path": "results/repro", "reason": "internal"},
                )
            _ensure_ignored(ws)
        dest = resolve_destination(ws, out, col.name, as_zip=as_zip, default_dir=default_dir, errors=REPRO_ERRORS)
        result = write_pack(_StreamPack(col), dest, as_zip=as_zip, errors=REPRO_ERRORS)
    except BaseException:
        _cleanup_temps(col.temps)
        raise
    pkg = ReproPackage(
        name=col.name, manifest=col.manifest, files=_LazyFiles(col.members), warnings=col.warnings
    )
    weakref.finalize(pkg, _cleanup_temps, col.temps)
    return pkg, result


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
