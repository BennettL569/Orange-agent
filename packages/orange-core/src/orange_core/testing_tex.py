"""Pytest plugin for the tests that compile with TeX (enabled by the repository's root ``conftest.py``;
``docs/dev/CI.md`` §2, job ``tex``).

Markers:

* ``@pytest.mark.needs_tex`` / ``@pytest.mark.needs_tex("xelatex", …)``: the test compiles with TeX
  Live — ``latexmk`` and ``pdflatex`` plus the programs named — and is skipped where one is missing;
* ``@pytest.mark.uses_tex`` / ``@pytest.mark.uses_tex("xelatex", …)``: the test runs without TeX too
  and checks the compiled result where those programs are installed (``if tex_installed(…)``);
* ``@pytest.mark.needs_docker_tex``: the test builds in the TeX Live Docker image
  (``orange_core.papers.engine.docker_image()``) and is skipped unless ``docker`` answers and that
  image is already present (Orange never pulls it; the CI workflow ``tex-docker.yml`` pulls it first).

Programs are looked up on ``PATH`` (:func:`shutil.which`). A program of :data:`PROBED_PROGRAMS`
(biber: a self-extracting binary that can be installed and still not start, as on the development
Mac) also has to answer ``--version``; one that does not counts as missing. With
``ORANGE_REQUIRE_TEX=1`` (the CI job ``tex``, which selects ``-m "needs_tex or uses_tex"``) the TeX
tests cannot pass by not running: a marked test whose programs are missing fails in its setup, a
marked test skipped for any other reason (a ``skipif``, ``pytest.skip`` in the body) is reported as
failed, and a test module skipped as a whole (``pytest.importorskip`` at module level) is a
collection error — it may hold TeX tests. ``ORANGE_REQUIRE_DOCKER_TEX=1`` (the workflow
``tex-docker.yml``) does the same for ``needs_docker_tex`` tests.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Generator

import pytest

__all__ = [
    "BASE_PROGRAMS",
    "DOCKER_REQUIRE_ENV",
    "PROBED_PROGRAMS",
    "REQUIRE_ENV",
    "docker_tex_missing",
    "docker_tex_required",
    "missing_tex",
    "tex_installed",
    "tex_required",
]

REQUIRE_ENV = "ORANGE_REQUIRE_TEX"
DOCKER_REQUIRE_ENV = "ORANGE_REQUIRE_DOCKER_TEX"
#: What every TeX test needs (the English template: latexmk + pdfLaTeX; BibTeX comes with them).
BASE_PROGRAMS = ("latexmk", "pdflatex")
#: Programs that must also run (``--version``) to count as installed.
PROBED_PROGRAMS = ("biber",)
_MARKERS = ("needs_tex", "uses_tex")
_DOCKER_MARKER = "needs_docker_tex"


def _works(path: str) -> bool:
    from orange_core.papers.engine import _program_works

    return _program_works(path)


def missing_tex(
    *programs: str,
    which: Callable[[str], str | None] = shutil.which,
    works: Callable[[str], bool] = _works,
) -> list[str]:
    """The programs of :data:`BASE_PROGRAMS` + ``programs`` that are not on ``PATH`` (or, for
    :data:`PROBED_PROGRAMS`, do not run), in order."""
    out = []
    for name in dict.fromkeys((*BASE_PROGRAMS, *programs)):
        path = which(name)
        if path is None or (name in PROBED_PROGRAMS and not works(path)):
            out.append(name)
    return out


def tex_installed(*programs: str) -> bool:
    """Whether TeX Live with ``programs`` is installed (the condition of a ``uses_tex`` test)."""
    return not missing_tex(*programs)


def tex_required() -> bool:
    """``ORANGE_REQUIRE_TEX=1``: a TeX test that does not run is a failure."""
    return os.environ.get(REQUIRE_ENV) == "1"


def docker_tex_required() -> bool:
    """``ORANGE_REQUIRE_DOCKER_TEX=1``: a Docker TeX test that does not run is a failure."""
    return os.environ.get(DOCKER_REQUIRE_ENV) == "1"


def docker_tex_missing(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """Why the TeX Live Docker image cannot build here (``None``: it can)."""
    from orange_core.papers.engine import _docker_probe, docker_image

    _, info = _docker_probe(which, docker_image())
    if not info["docker"]:
        return "docker is not installed"
    if not info["daemon"]:
        return "the Docker daemon does not answer"
    if not info["image_present"]:
        return f"the image {info['image']} is not present (Orange never pulls it: docker pull it first)"
    return None


def _programs(item: pytest.Item) -> tuple[str, ...] | None:
    """The programs a TeX test needs (``None``: not a TeX test)."""
    marks = [mark for name in _MARKERS for mark in item.iter_markers(name)]
    if not marks:
        return None
    return tuple(dict.fromkeys([*BASE_PROGRAMS, *(str(arg) for mark in marks for arg in mark.args)]))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "needs_tex(*programs): compiles with TeX Live (latexmk + pdflatex and the programs named); "
        f"skipped without them, a failure with {REQUIRE_ENV}=1",
    )
    config.addinivalue_line(
        "markers",
        "uses_tex(*programs): runs without TeX too, checks the compiled result where TeX Live is "
        f"installed; a failure without it with {REQUIRE_ENV}=1",
    )
    config.addinivalue_line(
        "markers",
        "needs_docker_tex: builds in the TeX Live Docker image; skipped unless docker answers and the "
        f"image is present, a failure with {DOCKER_REQUIRE_ENV}=1",
    )


def _docker_test(item: pytest.Item) -> bool:
    return item.get_closest_marker(_DOCKER_MARKER) is not None


def pytest_runtest_setup(item: pytest.Item) -> None:
    if _docker_test(item):
        reason = docker_tex_missing()
        if reason is not None:
            if docker_tex_required():
                pytest.fail(f"{DOCKER_REQUIRE_ENV}=1 but {reason}", pytrace=False)
            pytest.skip(f"no TeX Live Docker image: {reason}")
    programs = _programs(item)
    if programs is None:
        return
    missing = missing_tex(*programs)
    if not missing:
        return
    if tex_required():
        pytest.fail(
            f"{REQUIRE_ENV}=1 but {', '.join(missing)} not found on PATH (or not running)", pytrace=False
        )
    if item.get_closest_marker("needs_tex") is not None:
        pytest.skip(f"TeX Live is not installed ({', '.join(missing)} not found or not running)")


def _reason(longrepr: object) -> str:
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.skipped and not hasattr(report, "wasxfail") and tex_required() and _programs(item) is not None:
        report.outcome = "failed"
        report.longrepr = (
            f"{REQUIRE_ENV}=1: a TeX test must run, but it was skipped ({_reason(report.longrepr)})"
        )
    elif report.skipped and not hasattr(report, "wasxfail") and docker_tex_required() and _docker_test(item):
        report.outcome = "failed"
        report.longrepr = f"{DOCKER_REQUIRE_ENV}=1: a Docker TeX test must run, but it was skipped ({_reason(report.longrepr)})"
    return report


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    report = yield
    if report.skipped and tex_required() and isinstance(collector, pytest.Module):
        report.outcome = "failed"
        report.longrepr = (
            f"{REQUIRE_ENV}=1: {collector.nodeid} was skipped as a whole and may hold TeX tests "
            f"({_reason(report.longrepr)})"
        )
    return report
