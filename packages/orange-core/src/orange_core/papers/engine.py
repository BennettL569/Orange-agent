"""TeX engine discovery and the safe build run (plan D10; ``docs/dev/WRITING.md`` §6).

Discovery order (D10): the system **TeX Live** (``latexmk`` plus the template's engine; without
``latexmk`` the engine and BibTeX / biber are run directly), then the **TeX Live Docker image**
— only when Docker answers and the image is already present (a build never pulls it: that is a
download the user starts, ``orange component install texlive``; ``docs/dev/COMPONENTS.md``) —, then **Tectonic** as an optional component (``--untrusted``,
``--only-cached``: no shell escape, no network; BibTeX templates only, Tectonic has no biber).

Every run:

* ``-interaction=nonstopmode -halt-on-error -file-line-error``, no shell escape (``-no-shell-escape``
  and ``shell_escape=f`` in the environment, which also disables the restricted list);
* ``latexmk -norc``: no ``latexmkrc`` is read (they are Perl code: the user's, the system's, or one
  planted next to the sources);
* kpathsea ``openout_any=p`` (no writes outside the build folder, no dot files), ``MKTEXTFM=0`` (no
  ``mktextfm``: it writes into the user's TeX tree) and ``openin_any=p``
  — the latter is a no-op since TeX Live 2026, so reading is restricted by the sanitizer and checked
  after the build: TeX runs with ``-recorder`` and **every** pass runs through
  :mod:`~orange_core.papers._texpass` (latexmk's, ``$bibtex`` / ``$biber`` included, and Orange's own
  passes without latexmk), which keeps the recorder file of each TeX pass and writes one for each
  BibTeX / biber pass, for :func:`~orange_core.papers.recorder.check_records`. XeTeX writes an XDV
  file (``latexmk -xdv``, ``xelatex -no-pdf``) and Orange runs xdvipdfmx itself — which has no
  recorder — only after ``check_xdv`` (the caller's: the recorder check so far and
  :func:`~orange_core.papers.recorder.check_xdv`) found nothing. Docker confines reads to the
  container (only the build folder is mounted); Tectonic writes no recorder file, so a Tectonic build
  is refused (``inputs_unverified``) until it can run under a sandbox;
* a clean environment (``PATH`` with the TeX binaries, ``HOME``, ``TMPDIR``, locale; no Orange
  secrets, no ``TEXINPUTS`` / ``TEXMFOUTPUT`` of the user), ``max_print_line=1000`` for parseable logs;
* reproducible output: ``SOURCE_DATE_EPOCH`` (a fixed epoch the caller passes — the paper's creation
  time, never the clock) and ``FORCE_SOURCE_DATE=1``, so the PDF's dates and TeX's ``\\today`` /
  ``\\time`` come from it; with the fixed trailer ``/ID`` of ``main.tex``
  (:func:`~orange_core.papers.build.render_main`) the same sources give the same bytes;
* POSIX limits through ``/bin/sh -c 'ulimit …'``: at most :data:`FILE_LIMIT_BLOCKS` 512-byte blocks per
  written file and :data:`CPU_LIMIT_S` CPU seconds; a wall-clock timeout that kills the whole process
  group (``docker kill`` for a container); stdout / stderr go to files in the build folder and only
  their last :data:`OUTPUT_TAIL_BYTES` are read back;
* Docker: ``--network none --read-only --cap-drop ALL --security-opt no-new-privileges``, a pids and
  memory limit, the host user's uid / gid, only the build folder mounted; ``/tmp`` is a tmpfs with
  ``exec`` (needed by biber's PAR::Packer unpacking), ``nosuid``, ``nodev``; ``TMPDIR=/tmp``.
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
    "TEMPLATE_PROGRAMS",
    "RunOutcome",
    "TexEngine",
    "build_argv",
    "discover_engine",
    "docker_image",
    "docker_run_argv",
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
#: The TeX Live image (override with ``ORANGE_TEX_DOCKER_IMAGE``, ideally ``name@sha256:…``). The
#: ``TL<year>-historic`` tags hold a finished TeX Live release but are not frozen: Docker Hub rebuilds
#: them now and then (about monthly), so the tag pins the TeX Live year, not the bytes. Orange does not
#: pull it; every build records the digest it ran in (``BuildRecord.image_digest``).
#: Pinned by digest (``docs/dev/COMPONENTS.md`` §8): the TL2025-historic build of 2026-12-01, which
#: ``.github/workflows/tex-docker.yml`` passed with; a reference with a digest is used unchanged
#: (``tests/papers/test_tex_engines.py``). The ``texlive`` component carries the same digest
#: (``components/definitions.py``; ``tests/components/test_definitions.py`` keeps the two equal). To move
#: to a newer build: a digest that passed ``tex-docker.yml`` and is at least 7 days old, in both places.
DEFAULT_DOCKER_IMAGE = "texlive/texlive:TL2025-historic@sha256:3d914d7a71f700f1f77a6f4a4b357f05254218befd0e2c3fed14e872475f63c5"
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
    """Program → absolute path (``latexmk``, ``pdflatex``, ``xelatex``, ``xdvipdfmx``, ``bibtex``, ``biber``,
    ``kpsewhich``)."""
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
        if program == "xelatex":  # Orange converts XeTeX's XDV file with xdvipdfmx itself
            return "xelatex" in self.programs and "xdvipdfmx" in self.programs
        return program in self.programs

    def has_tex_file(self, name: str) -> bool:
        """Whether ``kpsewhich`` finds ``name`` (Docker / Tectonic: assumed, they carry a full tree)."""
        return self.kind != "texlive" or "kpsewhich" not in self.programs or self.find_tex_file(name) is not None

    def find_tex_file(self, name: str) -> Path | None:
        """Where the TeX Live of this computer has ``name``."""
        if self.kind != "texlive" or "kpsewhich" not in self.programs:
            return None
        try:
            res = subprocess.run(
                [self.programs["kpsewhich"], name],
                capture_output=True,
                timeout=15,
                env=tex_env(self, None),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        found = os.fsdecode(res.stdout).strip()
        return Path(found) if res.returncode == 0 and found else None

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


def _texlive_probe(which: Callable[[str], str | None]) -> tuple[TexEngine | None, dict[str, object]]:
    """TeX Live as a build would use it, plus what ``doctor`` reports: the programs found (on ``PATH``
    and in the usual TeX Live folders) and whether biber is ``missing``, ``works`` or ``broken``."""
    names = ("latexmk", "pdflatex", "xelatex", "xdvipdfmx", "lualatex", "bibtex", "biber", "kpsewhich")
    found = {name: path for name in names if (path := _which(name, which))}
    info: dict[str, object] = {
        "kind": "texlive",
        "available": False,
        "version": None,
        "programs": dict(found),
    }
    if not ({"pdflatex", "xelatex"} & set(found)):
        info["biber"] = "missing" if "biber" not in found else "unchecked"
        return None, info
    programs = dict(found)
    biber = "missing"
    if "biber" in programs:
        biber = "works" if _program_works(programs["biber"]) else "broken"
        if biber == "broken":
            programs.pop("biber")
    version = None
    probe = programs.get("pdflatex") or programs.get("xelatex")
    res = _run_quiet([probe, "--version"]) if probe else None
    if res is not None and res.returncode == 0:
        first = res.stdout.decode("utf-8", "replace").splitlines()[:1]
        version = first[0].strip()[:120] if first else None
    engine = TexEngine(kind="texlive", programs=programs, version=version)
    info.update({"available": True, "version": version, "biber": biber, "bin_dir": engine.bin_dir})
    return engine, info


def _texlive(which: Callable[[str], str | None]) -> TexEngine | None:
    return _texlive_probe(which)[0]


def _docker_probe(
    which: Callable[[str], str | None], image: str
) -> tuple[TexEngine | None, dict[str, object]]:
    """The Docker engine (only with the daemon answering and ``image`` already present: Orange never
    pulls it), plus what ``doctor`` reports about each step."""
    info: dict[str, object] = {
        "kind": "docker",
        "available": False,
        "docker": None,
        "daemon": False,
        "image": image,
        "image_present": False,
        "image_digest": None,
    }
    docker = which("docker")
    if not docker:
        return None, info
    info["docker"] = docker
    res = _run_quiet([docker, "version", "--format", "{{.Server.Version}}"], timeout=8)
    if res is None or res.returncode != 0:
        return None, info
    info["daemon"] = True
    res = _run_quiet([docker, "image", "inspect", "--format", "{{index .RepoDigests 0}}", image], timeout=8)
    if res is None or res.returncode != 0:
        return None, info
    digest = res.stdout.decode("utf-8", "replace").strip() or None
    info.update({"available": True, "image_present": True, "image_digest": digest, "version": image})
    return TexEngine(kind="docker", docker=docker, image=image, image_digest=digest, version=image), info


def _docker(which: Callable[[str], str | None], image: str) -> TexEngine | None:
    return _docker_probe(which, image)[0]


def _tectonic_probe(which: Callable[[str], str | None]) -> tuple[TexEngine | None, dict[str, object]]:
    """Tectonic, if installed. ``doctor`` reports that builds with it are refused: it writes no recorder
    file and runs in no container, so what a build read cannot be checked (``inputs_unverified``)."""
    info: dict[str, object] = {
        "kind": "tectonic",
        "available": False,
        "path": None,
        "version": None,
        "builds_refused": True,
        "reason": "inputs_unverified",
    }
    path = which("tectonic")
    if not path:
        return None, info
    res = _run_quiet([path, "--version"])
    version = (
        res.stdout.decode("utf-8", "replace").strip()[:120]
        if res is not None and res.returncode == 0
        else None
    )
    info.update({"available": True, "path": path, "version": version})
    return TexEngine(kind="tectonic", tectonic=path, version=version), info


def _tectonic(which: Callable[[str], str | None]) -> TexEngine | None:
    return _tectonic_probe(which)[0]


def _can_run(engine: TexEngine | None, program: str, bib_backend: str | None) -> bool:
    """Whether ``engine`` (``None``: not found) can build with ``program`` and ``bib_backend`` (the D10
    choice of :func:`discover_engine`; a Tectonic build is still refused later, ``inputs_unverified``)."""
    if engine is None:
        return False
    if engine.kind == "texlive":
        return engine.has(program) and (bib_backend is None or engine.has(bib_backend))
    if engine.kind == "docker":
        return True
    return program in ("pdflatex", "xelatex") and bib_backend in (None, "bibtex")


def docker_image() -> str:
    return os.environ.get("ORANGE_TEX_DOCKER_IMAGE") or DEFAULT_DOCKER_IMAGE


#: TeX programs of the built-in templates (``content/templates``): pdfLaTeX (English), XeLaTeX (Chinese).
TEMPLATE_PROGRAMS: tuple[str, ...] = ("pdflatex", "xelatex")


def engine_report(which: Callable[[str], str | None] = shutil.which) -> dict[str, object]:
    """What each engine kind looks like on this machine (``orange doctor``, error details):

    * ``engines`` — one entry per kind in D10 order: TeX Live (``version``, ``programs`` found with their
      paths, ``biber``: ``missing`` | ``works`` | ``broken``, or ``unchecked`` without a TeX engine),
      Docker (``docker``, ``daemon`` answering, ``image`` reference, ``image_present``,
      ``image_digest``), Tectonic (``path``, ``version``, ``builds_refused``);
    * ``auto`` — the engine kind an ``auto`` build of each template program would use (``None``: none);
    * ``usable`` — the programs an engine that builds (TeX Live or Docker) can run.

    Every probe is bounded by a timeout (the Docker ones by a few seconds)."""
    texlive, texlive_info = _texlive_probe(which)
    docker, docker_info = _docker_probe(which, docker_image())
    tectonic, tectonic_info = _tectonic_probe(which)
    engines = {"texlive": texlive, "docker": docker, "tectonic": tectonic}
    auto: dict[str, str | None] = {}
    for program in TEMPLATE_PROGRAMS:
        auto[program] = next((kind for kind in ENGINE_KINDS if _can_run(engines[kind], program, None)), None)
    return {
        "engines": [texlive_info, docker_info, tectonic_info],
        "auto": auto,
        "usable": [program for program, kind in auto.items() if kind in ("texlive", "docker")],
    }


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
        elif kind == "docker":
            engine = _docker(which, docker_image())
        else:
            engine = _tectonic(which)
        if _can_run(engine, program, bib_backend):
            assert engine is not None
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


def _source_date_env(source_date_epoch: int | None) -> dict[str, str]:
    """``SOURCE_DATE_EPOCH`` / ``FORCE_SOURCE_DATE`` of a reproducible build (none without an epoch)."""
    if source_date_epoch is None:
        return {}
    if isinstance(source_date_epoch, bool) or not isinstance(source_date_epoch, int) or source_date_epoch < 0:
        raise ValueError(f"SOURCE_DATE_EPOCH must be a non-negative integer: {source_date_epoch!r}")
    return {"SOURCE_DATE_EPOCH": str(source_date_epoch), "FORCE_SOURCE_DATE": "1"}


def tex_env(
    engine: TexEngine, workdir: Path | None, *, source_date_epoch: int | None = None
) -> dict[str, str]:
    """The clean, paranoid environment of a TeX run. ``source_date_epoch``: the fixed time TeX uses
    for the PDF's dates and for ``\\today`` (``SOURCE_DATE_EPOCH``, ``FORCE_SOURCE_DATE=1``)."""
    env = _base_env()
    if engine.bin_dir and engine.bin_dir not in env["PATH"].split(os.pathsep):
        env["PATH"] = engine.bin_dir + os.pathsep + env["PATH"]
    env.update(
        {
            "openin_any": "p",
            "openout_any": "p",
            "shell_escape": "f",
            "MKTEXTFM": "0",  # no mktextfm: it writes into the user's TeX tree
            "max_print_line": "1000",
            "error_line": "254",
            "half_error_line": "238",
            **_source_date_env(source_date_epoch),
        }
    )
    return env


_LATEXMK_MODE = {"pdflatex": "-pdf", "xelatex": "-xelatex", "lualatex": "-lualatex"}
_TEX_FLAGS = ("-interaction=nonstopmode", "-halt-on-error", "-file-line-error", "-no-shell-escape")


def _wrapper_prefix() -> list[str]:
    from orange_core.papers.recorder import WRAPPER

    return [sys.executable, "-I", "-S", str(WRAPPER)]


def _unwrapped(argv: Sequence[str]) -> Sequence[str]:
    """The program's command of ``argv`` (without the :mod:`~orange_core.papers._texpass` prefix)."""
    prefix = _wrapper_prefix()
    return argv[len(prefix) :] if list(argv[: len(prefix)]) == prefix else argv


def _wrapped(engine: TexEngine, program: str) -> list[str] | None:
    """The command of one pass of ``program`` through :mod:`~orange_core.papers._texpass` (``None`` when
    a path contains ``%``, which latexmk would read as a placeholder)."""
    parts = [*_wrapper_prefix(), engine.programs.get(program, program)]
    return None if any("%" in part for part in parts) else parts


def _latexmk_record_args(engine: TexEngine, program: str) -> list[str] | None:
    """latexmk options that run every pass through :mod:`~orange_core.papers._texpass`: the TeX engine
    (``-xelatex=…``) and BibTeX and biber (``-e``; the command hex-encoded, so no path needs Perl
    quoting). ``None``: a path contains ``%``."""
    tex = _wrapped(engine, program)
    if tex is None:
        return None
    args = [f"-{program}={shlex.join(tex)} %O %S"]
    for var in ("bibtex", "biber"):
        bib = _wrapped(engine, var)
        if bib is None:
            return None
        args += ["-e", f"${var} = pack('H*', '{shlex.join(bib).encode().hex()}') . ' %O %S';"]
    return args


def _convert_argv(engine: TexEngine, stem: str) -> list[str]:
    """xdvipdfmx as XeTeX runs it (quiet, ``-E`` embeds every font, the XDV file on standard input):
    xdvipdfmx derives the font subset tags from the file names it is given, so the same names give
    the same PDF — the one XeTeX itself would write."""
    return [engine.programs.get("xdvipdfmx", "xdvipdfmx"), "-q", "-E", "-o", f"{stem}.pdf"]


def docker_run_argv(
    engine: TexEngine,
    workdir: Path,
    *,
    container: str | None = None,
    source_date_epoch: int | None = None,
) -> list[str]:
    """The ``docker run …`` prefix for the Docker TeX Live build sandbox — up to and including the
    image name (the same prefix the tool probe test runs to check the sandbox)."""
    assert engine.docker and engine.image
    uid = getattr(os, "getuid", lambda: 1000)()
    gid = getattr(os, "getgid", lambda: 1000)()
    envs: list[str] = []
    for key, value in (
        ("HOME", "/tmp"),
        ("TMPDIR", "/tmp"),  # biber/PAR unpacks shared libraries into /tmp; Docker tmpfs is noexec by default
        ("openin_any", "p"),
        ("openout_any", "p"),
        ("shell_escape", "f"),
        ("MKTEXTFM", "0"),  # no mktextfm: it writes into the user's TeX tree
        ("max_print_line", "1000"),
        *_source_date_env(source_date_epoch).items(),
    ):
        envs += ["-e", f"{key}={value}"]
    return [
        engine.docker, "run", "--rm", "--name", container or "orange-tex-build", "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "2g",
        "--user", f"{uid}:{gid}", *envs, "-v", f"{workdir}:/work", "-w", "/work", engine.image,
    ]  # fmt: skip


def build_argv(
    engine: TexEngine,
    *,
    program: str,
    bib_backend: str | None,
    main: str = "main.tex",
    workdir: Path | None = None,
    container: str | None = None,
    record: bool = False,
    source_date_epoch: int | None = None,
) -> list[list[str]]:
    """The command(s) of one build, in order (one ``latexmk`` call, or engine / bib / engine passes;
    then, for XeLaTeX on TeX Live, the conversion of the XDV file). ``record``: every pass runs through
    :mod:`~orange_core.papers._texpass` (``ORANGE_TEX_RECORD``, TeX Live only). ``source_date_epoch``
    goes into the container's environment (TeX Live and Tectonic get it from :func:`tex_env`)."""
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
    bib_flag = "-bibtex" if bib_backend else "-bibtex-"
    if engine.kind == "docker":
        assert workdir is not None
        prefix = docker_run_argv(engine, workdir, container=container, source_date_epoch=source_date_epoch)
        return [
            [*prefix, "latexmk", "-norc", _LATEXMK_MODE[program], *_TEX_FLAGS, "-recorder", bib_flag, main]
        ]  # fmt: skip
    stem = main.removesuffix(".tex")
    xdv = program == "xelatex"  # Orange converts the XDV file itself (after the caller's check)
    tail = [_convert_argv(engine, stem)] if xdv else []
    record_args = _latexmk_record_args(engine, program) if record and "latexmk" in engine.programs else None
    if "latexmk" in engine.programs and (record_args is not None or not record):
        mode = "-xdv" if xdv else _LATEXMK_MODE[program]
        args = ["-norc", *(record_args or []), mode, *_TEX_FLAGS, "-recorder", bib_flag, main]
        return [[engine.programs["latexmk"], *args], *tail]
    wrap = _wrapper_prefix() if record else []
    tex = [*wrap, engine.programs[program], *_TEX_FLAGS, "-recorder", *(["-no-pdf"] if xdv else []), main]
    passes = [tex]
    if bib_backend:
        passes += [[*wrap, engine.programs[bib_backend], stem], tex, tex]
    else:
        passes.append(tex)
    return [list(p) for p in passes] + tail


@dataclass
class RunOutcome:
    returncode: int
    timed_out: bool = False
    duration_s: float = 0.0
    stdout_tail: str = ""
    stderr_tail: str = ""
    argv: list[list[str]] = field(default_factory=list)
    refused: list[object] = field(default_factory=list)
    """What ``check_xdv`` found: the XDV file was not converted (no PDF)."""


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
    source_date_epoch: int | None = None,
    check_xdv: Callable[[bytes], Sequence[object]] | None = None,
) -> RunOutcome:
    """Run the build in ``workdir`` (see the module docstring); never raises for a failing build.
    ``record_dir`` (outside ``workdir``) receives the records of every pass; ``source_date_epoch``
    makes the run reproducible (:func:`tex_env`). ``check_xdv`` gets the XDV file of a XeLaTeX build
    before xdvipdfmx converts it: when it finds anything (``RunOutcome.refused``), there is no
    conversion and no PDF. xdvipdfmx reads the bytes that were checked (on standard input)."""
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
        source_date_epoch=source_date_epoch,
    )
    env = tex_env(engine, workdir, source_date_epoch=source_date_epoch)
    if record and record_dir is not None:
        env[RECORD_ENV] = str(record_dir)
    converts = engine.kind == "texlive" and program == "xelatex"
    bib_program = engine.programs.get(bib_backend or "")
    deadline = time.monotonic() + max(1.0, min(float(timeout_s), MAX_TIMEOUT_S))
    started = time.monotonic()
    out_path = workdir / "orange-build.out"
    err_path = workdir / "orange-build.err"
    outcome = RunOutcome(returncode=0, argv=commands)
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        for index, argv in enumerate(commands):
            data: bytes | None = None
            if converts and index == len(commands) - 1:  # xdvipdfmx: only an XDV file that was checked
                xdv = workdir / (main.removesuffix(".tex") + ".xdv")
                if xdv.is_symlink() or not xdv.is_file():
                    break  # TeX wrote no page
                data = xdv.read_bytes()
                if check_xdv is not None:
                    outcome.refused = list(check_xdv(data))
                    if outcome.refused:
                        outcome.returncode = 1
                        break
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
                    stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            except OSError as exc:
                err.write(f"cannot start {argv[0]}: {exc}\n".encode())
                outcome.returncode = 127
                break
            try:
                if data is None:
                    code = proc.wait(timeout=remaining)
                else:
                    proc.communicate(data, timeout=remaining)
                    code = proc.returncode
            except subprocess.TimeoutExpired:
                outcome.timed_out = True
                _kill(proc, engine, container)
                outcome.returncode = -1
                break
            outcome.returncode = code
            if (
                code != 0
                and engine.kind == "texlive"
                and bib_program is not None
                and _unwrapped(argv)[:1] == [bib_program]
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
