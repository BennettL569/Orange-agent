"""Paper builds in the TeX Live Docker image (plan D10's second engine; ``docs/dev/WRITING.md`` §6).

Every test here is ``needs_docker_tex`` (:mod:`orange_core.testing_tex`): it runs only where ``docker``
answers and the image of :func:`orange_core.papers.engine.docker_image` is already present — Orange
never pulls it. The workflow ``.github/workflows/tex-docker.yml`` pulls the image first and runs these
tests with ``ORANGE_REQUIRE_DOCKER_TEX=1``, under which a skip is a failure. There is no Docker daemon
on the development machine: that workflow is where they run.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from orange_core.papers import PaperService
from orange_core.papers.engine import docker_image
from orange_core.workspace import Workspace

pytestmark = pytest.mark.needs_docker_tex


def _write(folder: Path, rel: str, text: str) -> None:
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("language", "program", "bibliography"),
    [
        ("en", "pdflatex", "natbib/plainnat (bibtex)"),
        ("zh-CN", "xelatex", "biblatex/gb7714-2015 (biber)"),
    ],
)
def test_the_template_papers_build_in_the_docker_image(
    workspace: Workspace, paper_ws: dict[str, Any], language: str, program: str, bibliography: str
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
    assert first.ok, [e.model_dump() for e in first.errors]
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
    assert second.ok and second.pdf_sha256 == first.pdf_sha256
    assert (folder / "build" / "main.pdf").read_bytes() == pdf
