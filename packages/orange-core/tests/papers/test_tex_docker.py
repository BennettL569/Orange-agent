"""Paper builds in the TeX Live Docker image (plan D10's second engine; ``docs/dev/WRITING.md`` §6).

Every test here is ``needs_docker_tex`` (:mod:`orange_core.testing_tex`): it runs only where ``docker``
answers and the image of :func:`orange_core.papers.engine.docker_image` is already present — Orange
never pulls it. The workflow ``.github/workflows/tex-docker.yml`` pulls the image first and runs these
tests with ``ORANGE_REQUIRE_DOCKER_TEX=1``, under which a skip is a failure. There is no Docker daemon
on the development machine: that workflow is where they run.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from orange_core.papers import PaperService
from orange_core.papers.engine import docker_image, docker_run_argv
from orange_core.testing_tex import docker_tex_missing

pytestmark = pytest.mark.needs_docker_tex


def _write(folder: Path, rel: str, text: str) -> None:
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _fail_with_diagnostics(errors: list[Any], label: str, *, build_dir: Path | None = None) -> None:
    """Fail with every error listed in full, plus the last lines of the build output files."""
    lines = [label]
    for i, e in enumerate(errors):
        detail = f" ({e.code or '?'}, {e.detail or ''})" if hasattr(e, "code") else ""
        msg = getattr(e, "message", None) or ""
        file = str(getattr(e, "file", "") or "")
        ln = str(getattr(e, "line", "") or "")
        loc = f" {file}:{ln}" if file else ""
        lines.append(f"  [{i}] {e!r}{detail}{loc}")
        if msg:
            lines.append(f"      {msg}")
    if build_dir is not None:
        for name in ("orange-build.err", "orange-build.out", "main.blg", "main.log"):
            path = build_dir / name
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                tail = "\n".join(text.strip().splitlines()[-60:])
                lines.append(f"--- {name} (last 60 lines) ---\n{tail}")
    pytest.fail("\n".join(lines), pytrace=False)


@pytest.mark.parametrize(
    ("language", "program", "bibliography"),
    [
        ("en", "pdflatex", "natbib/plainnat (bibtex)"),
        ("zh-CN", "xelatex", "biblatex/gb7714-2015 (biber)"),
    ],
)
def test_the_template_papers_build_in_the_docker_image(
    workspace: Any, paper_ws: dict[str, Any], language: str, program: str, bibliography: str
) -> None:
    """The English template (pdfLaTeX + BibTeX) and the Chinese one (XeLaTeX + biber: the image is a
    full TeX Live, so no fallback is needed) build in the container; the build reports the image and
    the digest it ran in, and two builds of the same sources give the same PDF bytes."""
    svc = PaperService(workspace)
    zh = language == "zh-CN"
    paper = svc.create(title="图迁移" if zh else "Graph transfer", paper_language=language,
                       authors=["张三" if zh else "Ada Lovelace"])  # fmt: skip
    folder = workspace.root / paper.dir
    cite = f"[@{paper_ws['good']}]"
    _write(folder, "sections/introduction.tex",
           f"\\section{{引言}}\n已有工作{cite}。写于 \\today。\n" if zh
           else f"\\section{{Introduction}}\nPrior work {cite}. Written on \\today.\n")  # fmt: skip
    first = svc.build(paper.id, engine="docker", timeout_s=900)
    if not first.ok:
        _fail_with_diagnostics(first.errors, "First build failed", build_dir=folder / "build")
    assert first.engine is not None and first.engine["kind"] == "docker"
    assert first.engine["image"] == docker_image()
    digest = str(first.engine["image_digest"] or "")
    assert "@sha256:" in digest, digest
    assert first.program == program and first.bibliography == bibliography
    assert first.cited == [paper_ws["good"]] and first.undefined_citations == 0
    pdf = (folder / "build" / "main.pdf").read_bytes()
    assert pdf.startswith(b"%PDF")
    recorded = svc.get(paper.id).last_build
    assert recorded is not None and recorded.engine == "docker" and recorded.image_digest == digest
    time.sleep(1.2)  # without SOURCE_DATE_EPOCH the dates TeX writes would differ
    second = svc.build(paper.id, engine="docker", timeout_s=900)
    if not second.ok:
        _fail_with_diagnostics(second.errors, "Second build failed", build_dir=folder / "build")
    assert second.ok and second.pdf_sha256 == first.pdf_sha256
    assert (folder / "build" / "main.pdf").read_bytes() == pdf


def test_every_tool_runs_in_the_build_sandbox() -> None:
    """Each tool the Docker builds use runs in the sandbox (``docker_run_argv``, the same prefix as
    the build); pinpoints the root cause on the next CI run."""
    miss = docker_tex_missing()
    if miss:
        pytest.fail(f"needs_docker_tex but {miss}", pytrace=False)

    from orange_core.papers.engine import _docker

    engine = _docker(shutil.which, docker_image())
    assert engine is not None, "Docker engine unexpectedly None"
    tools: dict[str, list[str]] = {
        "latexmk": ["-v"],
        "pdflatex": ["--version"],
        "xelatex": ["--version"],
        "xdvipdfmx": ["--version"],
        "bibtex": ["--version"],
        "biber": ["--version"],
        "kpsewhich": ["-var-value", "TEXMFVAR"],
    }
    with tempfile.TemporaryDirectory() as td:
        workdir = Path(td)
        for tool, flags in tools.items():
            argv = [*docker_run_argv(engine, workdir, container=f"orange-probe-{tool}"), tool, *flags]
            try:
                proc = subprocess.run(argv, capture_output=True, timeout=60, check=False)
            except (OSError, subprocess.SubprocessError) as exc:
                pytest.fail(f"failed to run {tool} in the sandbox: {exc}\nargv: {argv}", pytrace=False)
            if proc.returncode != 0:
                stderr = (proc.stderr or b"").decode("utf-8", "replace")
                stdout = (proc.stdout or b"").decode("utf-8", "replace")
                pytest.fail(
                    f"{tool} in the sandbox exited {proc.returncode}\n"
                    f"stdout:\n{stdout[-4000:]}\n"
                    f"stderr:\n{stderr[-4000:]}",
                    pytrace=False,
                )


def test_docker_argv_keeps_the_build_sandbox(tmp_path: Path) -> None:
    """The docker argv preserves all sandbox flags expected in the build (runs everywhere)."""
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
    assert "TMPDIR=/tmp" in argv  # inside an -e entry
    mounts = [i for i, a in enumerate(argv) if a == "-v"]
    assert len(mounts) == 1, "only the build dir is mounted"
