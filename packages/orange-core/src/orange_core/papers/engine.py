"""TeX engine discovery and the safe build run (plan D10; ``docs/dev/WRITING.md`` §6).

Discovery order (D10): the system **TeX Live** (``latexmk`` plus the template's engine; without
``latexmk`` the engine and BibTeX / biber are run directly), then a pinned **TeX Live Docker image**
— only when Docker answers and the image is already present (Orange never pulls it: that is a
download the user starts) —, then **Tectonic** as an optional component (``--untrusted``,
``--only-cached``: no shell escape, no network; BibTeX templates only, Tectonic has no biber).

Every run:

* ``-interaction=nonstopmode -halt-on-error -file-line-error``, no shell escape (``-no-shell-escape``
  and ``shell_escape=f`` in the environment, which also disables the restricted list);
* ``latexmk -norc``: no ``latexmkrc`` is read (they are Perl code: the user's, the system's, or one
  planted next to the sources);
* kpathsea ``openout_any=p`` (no writes outside the build folder, no dot files) and ``openin_any=p``
  — the latter is a no-op since TeX Live 2026, so reading is restricted by the sanitizer and checked
  after the build: TeX runs with ``-recorder`` and the recorder file of **every** pass is kept
  (latexmk runs each pass through :mod:`~orange_core.papers._texpass`) for
  :func:`~orange_core.papers.recorder.check_records`. Docker confines reads to the container (only
  the build folder is mounted); Tectonic writes no recorder file, so a Tectonic build is refused
  (``inputs_unverified``) until it can run under a sandbox;
* a clean environment (``PATH`` with the TeX binaries, ``HOME``, ``TMPDIR``, locale; no Orange
  secrets, no ``TEXINPUTS`` / ``TEXMFOUTPUT`` of the user), ``max_print_line=1000`` for parseable logs;
* POSIX limits through ``/bin/sh -c 'ulimit …'``: at most :data:`FILE_LIMIT_BLOCKS` 512-byte blocks per
  written file and :data:`CPU_LIMIT_S` CPU seconds; a wall-clock timeout that kills the whole process
  group (``docker kill`` for a container); stdout / stderr go to files in the build folder and only
  their last :data:`OUTPUT_TAIL_BYTES` are read back;
* Docker: ``--network none --read-only --cap-drop ALL --security-opt no-new-privileges``, a pids and
  memory limit, the host user's uid / gid, only the build folder mounted.
"""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from orange_core.papers.errors import TexEngineNotFound

__all__ = [
    "CPU_LIMIT_S",
    "DEFAULT_DOCKER_IMAGE",
    "DEFAULT_TIMEOUT_S",
    "ENGINE_KINDS",
    "FILE_LIMIT_BLOCKS",
    "OUTPUT_TAIL_BYTES",
    "RunOutcome",
    "TexEngine",
    "build_argv",
    "discover_engine",
    "engine_report",
    "run_build",
    "tex_env",
]

EngineKind = Literal["texlive", "docker", "tectonic"]
ENGINE_KINDS: tuple[EngineKind, ...] = ("texlive", "docker", "tectonic")
DEFAULT_TIMEOUT_S = 180
MAX_TIMEOUT_S = 1800
CPU_LIMIT_S = 900
FILE_LIMIT_BLOCKS = 1_048_576  # 512 MiB in 512-byte blocks (1 GiB where the shell counts 1 KiB blocks)
OUTPUT_TAIL_BYTES = 64 * 1024
#: Pinned TeX Live image (override with ``ORANGE_TEX_DOCKER_IMAGE``, ideally ``name@sha256:…``).
#: Orange does not pull it; the build reports the digest it used.
DEFAULT_DOCKER_IMAGE = "texlive/texlive:TL2025-historic"
#: Where TeX Live puts its binaries when they are not on PATH (macOS MacTeX, Linux installer).
_EXTRA_BIN_DIRS = (
    "/Library/TeX/texbin",
    "/usr/local/texlive/2026/bin",
    "/usr/local/texlive/2025/bin",
    "/usr/bin",
)


@dataclass(frozen=True)
class TexEngine:
    kind: EngineKind
    programs: dict[str, str] = field(default_factory=dict)
    """Program → absolute path (``latexmk``, ``pdflatex``, ``xelatex``, ``bibtex``, ``biber``, ``kpsewhich``)."""
    version: str | None = None
    docker: str | None = None
    image: str | None = None
    image_digest: str | None = None
    tectonic: str | None = None

    @property
    def read_barrier(self) -> Literal["recorder", "container"] | None:
        """How file reads of a build are confined or checked (``None``: not at all)."""
        if self.kind == "texlive":
            return "recorder"
        if self.kind == "docker":
            return "container"
        return None

    @property
    def bin_dir(self) -> str | None:
        prog = self.programs.get("latexmk") or self.programs.get("pdflatex") or self.programs.get("xelatex")
        return str(Path(prog).parent) if prog else None

    def has(self, program: str) -> bool:
        if self.kind == "docker":
            return True
        if self.kind == "tectonic":
            return program in ("pdflatex", "xelatex", "bibtex")
        return program in self.programs

    def has_tex_file(self, name: str) -> bool:
        """Whether ``kpsewhich`` finds ``name`` (Docker / Tectonic: assumed, they carry a full tree)."""
        if self.kind != "texlive" or "kpsewhich" not in self.programs:
            return True
        try:
            res = subprocess.run(
                [self.programs["kpsewhich"], name],
                capture_output=True,
                timeout=15,
                env=tex_env(self, None),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0 and bool(res.stdout.strip())

    def as_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "version": self.version,
            "programs": dict(sorted(self.programs.items())),
            "image": self.image,
            "image_digest": self.image_digest,
        }


def _which(name: str, which: Callable[[str], str | None]) -> str | None:
    found = which(name)
    if found:
        return found
    for base in _EXTRA_BIN_DIRS:
        root = Path(base)
        candidates = [root / name]
        if root.name == "bin" and root.is_dir():  # /usr/local/texlive/<year>/bin/<platform>/
            candidates += [p / name for p in sorted(root.iterdir()) if p.is_dir()]
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


def _run_quiet(argv: Sequence[str], timeout: float = 10.0) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(list(argv), capture_output=True, timeout=timeout, check=False, env=_base_env())
    except (OSError, subprocess.SubprocessError):
        return None


_WORKS: dict[tuple[str, int], bool] = {}


def _program_works(path: str) -> bool:
    """Whether ``<path> --version`` succeeds (cached per file and modification time). biber is a
    self-extracting binary that can be installed and still not run (seen on macOS 27: its ``lipo``
    step fails), so it is probed before a build relies on it."""
    try:
        key = (path, os.stat(path).st_mtime_ns)
    except OSError:
        return False
    if key not in _WORKS:
        res = _run_quiet([path, "--version"], timeout=60)
        _WORKS[key] = res is not None and res.returncode == 0
    return _WORKS[key]


def _texlive(which: Callable[[str], str | None]) -> TexEngine | None:
    names = ("latexmk", "pdflatex", "xelatex", "lualatex", "bibtex", "biber", "kpsewhich")
    programs = {name: path for name in names if (path := _which(name, which))}
    if not ({"pdflatex", "xelatex"} & set(programs)):
        return None
    if "biber" in programs and not _program_works(programs["biber"]):
        programs.pop("biber")
    version = None
    probe = programs.get("pdflatex") or programs.get("xelatex")
    res = _run_quiet([probe, "--version"]) if probe else None
    if res is not None and res.returncode == 0:
        first = res.stdout.decode("utf-8", "replace").splitlines()[:1]
        version = first[0].strip()[:120] if first else None
    return TexEngine(kind="texlive", programs=programs, version=version)


def _docker(which: Callable[[str], str | None], image: str) -> TexEngine | None:
    docker = which("docker")
    if not docker:
        return None
    res = _run_quiet([docker, "version", "--format", "{{.Server.Version}}"], timeout=8)
    if res is None or res.returncode != 0:
        return None
    res = _run_quiet([docker, "image", "inspect", "--format", "{{index .RepoDigests 0}}", image], timeout=8)
    if res is None or res.returncode != 0:
        return None
    digest = res.stdout.decode("utf-8", "replace").strip() or None
    return TexEngine(kind="docker", docker=docker, image=image, image_digest=digest, version=image)


def _tectonic(which: Callable[[str], str | None]) -> TexEngine | None:
    path = which("tectonic")
    if not path:
        return None
    res = _run_quiet([path, "--version"])
    version = (
        res.stdout.decode("utf-8", "replace").strip()[:120]
        if res is not None and res.returncode == 0
        else None
    )
    return TexEngine(kind="tectonic", tectonic=path, version=version)


def docker_image() -> str:
    return os.environ.get("ORANGE_TEX_DOCKER_IMAGE") or DEFAULT_DOCKER_IMAGE


def engine_report(which: Callable[[str], str | None] = shutil.which) -> list[dict[str, object]]:
    """What each engine kind looks like on this machine (for ``doctor`` and error details)."""
    out: list[dict[str, object]] = []
    for kind, probe in (
        ("texlive", lambda: _texlive(which)),
        ("docker", lambda: _docker(which, docker_image())),
        ("tectonic", lambda: _tectonic(which)),
    ):
        engine = probe()
        out.append(
            {"kind": kind, "available": engine is not None, **({"version": engine.version} if engine else {})}
        )
    return out


def discover_engine(
    prefer: str = "auto",
    *,
    program: str = "pdflatex",
    bib_backend: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> TexEngine:
    """The first usable engine in D10 order (or the one asked for), able to run ``program``."""
    if prefer not in ("auto", *ENGINE_KINDS):
        raise TexEngineNotFound(f"unknown TeX engine {prefer!r}", details={"engine": prefer, "tried": ""})
    order = list(ENGINE_KINDS) if prefer == "auto" else [prefer]
    tried: list[str] = []
    for kind in order:
        tried.append(kind)
        if kind == "texlive":
            engine = _texlive(which)
            if (
                engine is not None
                and engine.has(program)
                and (bib_backend is None or engine.has(bib_backend))
            ):
                return engine
        elif kind == "docker":
            engine = _docker(which, docker_image())
            if engine is not None:
                return engine
        else:
            engine = _tectonic(which)
            if engine is not None and program in ("pdflatex", "xelatex") and bib_backend in (None, "bibtex"):
                return engine
    raise TexEngineNotFound(
        "no usable TeX engine found",
        details={
            "engine": prefer,
            "tried": ", ".join(tried),
            "program": program,
            "bibliography": bib_backend or "",
        },
    )


def _base_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "SYSTEMROOT"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    return env


def tex_env(engine: TexEngine, workdir: Path | None) -> dict[str, str]:
    """The clean, paranoid environment of a TeX run."""
    env = _base_env()
    if engine.bin_dir and engine.bin_dir not in env["PATH"].split(os.pathsep):
        env["PATH"] = engine.bin_dir + os.pathsep + env["PATH"]
    env.update(
        {
            "openin_any": "p",
            "openout_any": "p",
            "shell_escape": "f",
            "max_print_line": "1000",
            "error_line": "254",
            "half_error_line": "238",
        }
    )
    return env


_LATEXMK_MODE = {"pdflatex": "-pdf", "xelatex": "-xelatex", "lualatex": "-lualatex"}
_TEX_FLAGS = ("-interaction=nonstopmode", "-halt-on-error", "-file-line-error", "-no-shell-escape")


def _pass_command(engine: TexEngine, program: str) -> str | None:
    """latexmk's command for one TeX pass through :mod:`~orange_core.papers._texpass` (``None`` when a
    path contains ``%``, which latexmk would read as a placeholder)."""
    from orange_core.papers.recorder import WRAPPER

    parts = [sys.executable, "-I", "-S", str(WRAPPER), engine.programs[program]]
    if any("%" in part for part in parts):
        return None
    return shlex.join(parts) + " %O %S"


def build_argv(
    engine: TexEngine,
    *,
    program: str,
    bib_backend: str | None,
    main: str = "main.tex",
    workdir: Path | None = None,
    container: str | None = None,
    record: bool = False,
) -> list[list[str]]:
    """The command(s) of one build, in order (one ``latexmk`` call, or engine / bib / engine passes).
    ``record``: keep the recorder file of every pass (``ORANGE_TEX_RECORD``, TeX Live only)."""
    if engine.kind == "tectonic":
        assert engine.tectonic is not None
        return [
            [
                engine.tectonic,
                "-X",
                "compile",
                "--untrusted",
                "--only-cached",
                "--keep-logs",
                "--keep-intermediates",
                main,
            ]
        ]
    latexmk_args = [
        "-norc",
        _LATEXMK_MODE[program],
        *_TEX_FLAGS,
        "-recorder",
        "-bibtex" if bib_backend else "-bibtex-",
        main,
    ]
    if engine.kind == "docker":
        assert engine.docker and engine.image and workdir is not None
        uid = getattr(os, "getuid", lambda: 1000)()
        gid = getattr(os, "getgid", lambda: 1000)()
        envs: list[str] = []
        for key, value in (
            ("HOME", "/tmp"),
            ("openin_any", "p"),
            ("openout_any", "p"),
            ("shell_escape", "f"),
            ("max_print_line", "1000"),
        ):
            envs += ["-e", f"{key}={value}"]
        return [
            [
                engine.docker, "run", "--rm", "--name", container or "orange-tex-build", "--network", "none",
                "--read-only", "--tmpfs", "/tmp:rw,size=256m", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "2g",
                "--user", f"{uid}:{gid}", *envs, "-v", f"{workdir}:/work", "-w", "/work", engine.image,
                "latexmk", *latexmk_args,
            ]
        ]  # fmt: skip
    pass_cmd = _pass_command(engine, program) if record and "latexmk" in engine.programs else None
    if "latexmk" in engine.programs and (pass_cmd is not None or not record):
        if pass_cmd is not None:
            latexmk_args.insert(1, f"-{program}={pass_cmd}")
        return [[engine.programs["latexmk"], *latexmk_args]]
    tex = engine.programs[program]
    stem = main.removesuffix(".tex")
    flags = (*_TEX_FLAGS, "-recorder")
    passes = [[tex, *flags, main]]
    if bib_backend:
        passes.append([engine.programs[bib_backend], stem])
        passes += [[tex, *flags, main], [tex, *flags, main]]
    else:
        passes.append([tex, *flags, main])
    return passes


@dataclass
class RunOutcome:
    returncode: int
    timed_out: bool = False
    duration_s: float = 0.0
    stdout_tail: str = ""
    stderr_tail: str = ""
    argv: list[list[str]] = field(default_factory=list)


def _tail(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - OUTPUT_TAIL_BYTES))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _limited(argv: list[str]) -> list[str]:
    if sys.platform.startswith("win") or not Path("/bin/sh").exists():
        return argv
    script = f'ulimit -f {FILE_LIMIT_BLOCKS} 2>/dev/null; ulimit -t {CPU_LIMIT_S} 2>/dev/null; exec "$@"'
    return ["/bin/sh", "-c", script, "orange-tex", *argv]


def run_build(
    engine: TexEngine,
    workdir: Path,
    *,
    program: str,
    bib_backend: str | None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    main: str = "main.tex",
    record_dir: Path | None = None,
) -> RunOutcome:
    """Run the build in ``workdir`` (see the module docstring); never raises for a failing build.
    ``record_dir`` (outside ``workdir``) receives the recorder file of every TeX pass."""
    from orange_core.papers.recorder import RECORD_ENV

    container = f"orange-tex-{os.getpid()}-{int(time.time() * 1000) % 10**9}"
    record = record_dir is not None and engine.kind == "texlive"
    commands = build_argv(
        engine,
        program=program,
        bib_backend=bib_backend,
        main=main,
        workdir=workdir,
        container=container,
        record=record,
    )
    env = tex_env(engine, workdir)
    if record and record_dir is not None:
        env[RECORD_ENV] = str(record_dir)
    tex_program = engine.programs.get(program)
    fls = workdir / (main.removesuffix(".tex") + ".fls")
    deadline = time.monotonic() + max(1.0, min(float(timeout_s), MAX_TIMEOUT_S))
    started = time.monotonic()
    out_path = workdir / "orange-build.out"
    err_path = workdir / "orange-build.err"
    outcome = RunOutcome(returncode=0, argv=commands)
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        for argv in commands:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                outcome.timed_out = True
                outcome.returncode = -1
                break
            try:
                proc = subprocess.Popen(
                    _limited(argv),
                    cwd=workdir,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            except OSError as exc:
                err.write(f"cannot start {argv[0]}: {exc}\n".encode())
                outcome.returncode = 127
                break
            try:
                code = proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                outcome.timed_out = True
                _kill(proc, engine, container)
                outcome.returncode = -1
                break
            outcome.returncode = code
            if record and record_dir is not None and argv[0] == tex_program and fls.is_file():
                count = len(list(record_dir.glob("*.fls")))
                shutil.copyfile(fls, record_dir / f"pass-{count + 1:03d}.fls")  # a plain TeX pass
            if (
                code != 0
                and engine.kind == "texlive"
                and "latexmk" not in engine.programs
                and argv[0] == engine.programs.get(bib_backend or "")
            ):
                continue  # a BibTeX warning exit (1/2) must not stop the TeX passes; the log tells
            if code != 0:
                break
    outcome.duration_s = time.monotonic() - started
    outcome.stdout_tail = _tail(out_path)
    outcome.stderr_tail = _tail(err_path)
    return outcome


def _kill(proc: subprocess.Popen[bytes], engine: TexEngine, container: str) -> None:
    if engine.kind == "docker" and engine.docker:
        _run_quiet([engine.docker, "kill", container], timeout=15)
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass
