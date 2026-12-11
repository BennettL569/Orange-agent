"""What ``orange doctor`` reports about the TeX engines (:func:`orange_core.papers.engine.engine_report`):
found as a build finds them (``PATH`` plus the usual TeX Live folders), biber that does not start,
Docker step by step, Tectonic refused — with fake programs, no TeX needed."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.papers import TexEngineNotFound
from orange_core.papers.engine import (
    DEFAULT_DOCKER_IMAGE,
    build_argv,
    discover_engine,
    docker_run_argv,
    engine_report,
)


def _bin(folder: Path, *names: str, script: str = "#!/bin/sh\necho 'fake 1.0'\nexit 0\n") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        path = folder / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
    return folder


def _which(*folders: Path) -> Callable[[str], str | None]:
    def which(name: str) -> str | None:
        for folder in folders:
            if (folder / name).exists():
                return str(folder / name)
        return None

    return which


@pytest.fixture
def no_extra_dirs(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.engine as engine_mod

    monkeypatch.setattr(engine_mod, "_EXTRA_BIN_DIRS", ())
    monkeypatch.delenv("ORANGE_TEX_DOCKER_IMAGE", raising=False)


def _engines(report: dict[str, object]) -> dict[str, dict[str, object]]:
    return {str(e["kind"]): e for e in report["engines"]}  # type: ignore[attr-defined]


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs shell scripts")
def test_report_of_texlive_with_a_broken_biber_and_tectonic(tmp_path: Path, no_extra_dirs: None) -> None:
    tex = _bin(
        tmp_path / "tex", "latexmk", "pdflatex", "xelatex", "xdvipdfmx", "bibtex", "kpsewhich", "tectonic"
    )
    _bin(tex, "biber", script="#!/bin/sh\nexit 2\n")  # installed, but does not start
    report = engine_report(_which(tex))
    engines = _engines(report)
    texlive = engines["texlive"]
    assert texlive["available"] is True and texlive["version"] == "fake 1.0"
    assert texlive["biber"] == "broken" and "biber" in texlive["programs"]  # type: ignore[operator]
    assert texlive["bin_dir"] == str(tex)
    assert engines["docker"]["available"] is False and engines["docker"]["docker"] is None
    assert engines["docker"]["image"] == DEFAULT_DOCKER_IMAGE
    tectonic = engines["tectonic"]
    assert tectonic["available"] is True and tectonic["builds_refused"] is True
    assert tectonic["reason"] == "inputs_unverified"
    assert report["auto"] == {"pdflatex": "texlive", "xelatex": "texlive"}
    assert report["usable"] == ["pdflatex", "xelatex"]
    # a build that needs biber does not get this TeX (biber does not start): Tectonic has no biber
    with pytest.raises(TexEngineNotFound):
        discover_engine("auto", program="xelatex", bib_backend="biber", which=_which(tex))


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs shell scripts")
def test_texlive_outside_path_is_found_like_a_build_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MacTeX's /Library/TeX/texbin and /usr/local/texlive/<year>/bin/<platform>/ are searched even
    when they are not on PATH (a server started from a GUI often has a short PATH)."""
    import orange_core.papers.engine as engine_mod

    year = tmp_path / "texlive" / "2026" / "bin"
    platform = _bin(year / "universal-darwin", "latexmk", "pdflatex", "bibtex")
    monkeypatch.setattr(engine_mod, "_EXTRA_BIN_DIRS", (str(year),))
    report = engine_report(lambda name: None)
    texlive = _engines(report)["texlive"]
    assert texlive["available"] is True and texlive["bin_dir"] == str(platform)
    assert texlive["biber"] == "missing"
    # pdfLaTeX only: XeLaTeX has no engine at all (no Docker, no Tectonic)
    assert report["auto"] == {"pdflatex": "texlive", "xelatex": None}
    assert report["usable"] == ["pdflatex"]


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs shell scripts")
def test_report_of_docker_step_by_step(tmp_path: Path, no_extra_dirs: None) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    docker = folder / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$1" in version) [ -f "$(dirname "$0")/daemon" ] && echo 27.0 && exit 0; exit 1;; '
        'image) [ -f "$(dirname "$0")/image" ] && echo "texlive/texlive@sha256:abc" && exit 0; exit 1;; esac\n'
        "exit 1\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    which = _which(folder)
    info = _engines(engine_report(which))["docker"]
    assert info["docker"] == str(docker) and info["daemon"] is False and info["available"] is False
    (folder / "daemon").write_text("", encoding="utf-8")
    report = engine_report(which)
    info = _engines(report)["docker"]
    assert info["daemon"] is True and info["image_present"] is False and report["usable"] == []
    (folder / "image").write_text("", encoding="utf-8")
    report = engine_report(which)
    info = _engines(report)["docker"]
    assert info["available"] is True and info["image_digest"] == "texlive/texlive@sha256:abc"
    assert report["auto"] == {"pdflatex": "docker", "xelatex": "docker"}
    assert report["usable"] == ["pdflatex", "xelatex"]


PINNED = "texlive/texlive:TL2025-historic@sha256:" + "0123456789abcdef" * 4


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs shell scripts")
@pytest.mark.parametrize("via", ["env", "default"])
def test_a_digest_pinned_image_reference_is_used_unchanged(
    tmp_path: Path, no_extra_dirs: None, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    """Pinning the default image (or the override) by digest is a one-line change: a ``name:tag@sha256:…``
    reference reaches ``docker image inspect`` and ``docker run`` as it is, and nothing is pulled."""
    import orange_core.papers.engine as engine_mod

    if via == "env":
        monkeypatch.setenv("ORANGE_TEX_DOCKER_IMAGE", PINNED)
    else:
        monkeypatch.setattr(engine_mod, "DEFAULT_DOCKER_IMAGE", PINNED)
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = tmp_path / "calls.txt"
    docker = folder / "docker"
    docker.write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\ncase "$1" in version) echo 27.0; exit 0;; '
        'image) echo "texlive/texlive@sha256:' + "0123456789abcdef" * 4 + '"; exit 0;; esac\nexit 1\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    engine = discover_engine("docker", program="xelatex", bib_backend="biber", which=_which(folder))
    assert (
        engine.image == PINNED and engine.image_digest == "texlive/texlive@sha256:" + "0123456789abcdef" * 4
    )
    assert f"image inspect --format {{{{index .RepoDigests 0}}}} {PINNED}" in calls.read_text(
        encoding="utf-8"
    )
    argv = build_argv(engine, program="xelatex", bib_backend="biber", workdir=tmp_path, container="c1")[0]
    assert argv[argv.index(PINNED) + 1 : argv.index(PINNED) + 3] == ["latexmk", "-norc"]
    assert _engines(engine_report(_which(folder)))["docker"]["image"] == PINNED
    assert "pull" not in calls.read_text(encoding="utf-8")


def test_report_without_any_engine(no_extra_dirs: None) -> None:
    report = engine_report(lambda name: None)
    assert [e["available"] for e in report["engines"]] == [False, False, False]  # type: ignore[attr-defined]
    assert report["auto"] == {"pdflatex": None, "xelatex": None} and report["usable"] == []


def test_docker_run_argv_has_all_the_expected_sandbox_flags(tmp_path: Path) -> None:
    from orange_core.papers.engine import TexEngine

    engine = TexEngine(kind="docker", docker="/usr/bin/docker", image="texlive/texlive:TL2025-historic",
                       image_digest="texlive/texlive@sha256:abc")  # fmt: skip
    workdir = tmp_path / "build"
    workdir.mkdir()
    argv = docker_run_argv(engine, workdir, container="test-ctr")
    assert argv[0] == "/usr/bin/docker" and argv[1] == "run"
    assert "--network" in argv and "none" in argv[argv.index("--network") + 1]
    assert "--read-only" in argv
    idx = argv.index("--tmpfs")
    assert argv[idx + 1] == "/tmp:rw,exec,nosuid,nodev,size=256m"
    assert "--cap-drop" in argv and "ALL" in argv[argv.index("--cap-drop") + 1]
    assert "--security-opt" in argv and "no-new-privileges" in argv[argv.index("--security-opt") + 1]
    assert "--pids-limit" in argv and "512" in argv[argv.index("--pids-limit") + 1]
    assert "--memory" in argv and "2g" in argv[argv.index("--memory") + 1]
    assert "--user" in argv
    assert "-v" in argv and f"{workdir}:/work" in argv[argv.index("-v") + 1]
    assert "-w" in argv and "/work" in argv[argv.index("-w") + 1]
    assert "-e" in argv and "TMPDIR=/tmp" in argv
    envs = list(argv)
    write_mounts = [i for i, a in enumerate(envs) if a == "-v"]
    assert len(write_mounts) == 1, "only the build dir is mounted"
