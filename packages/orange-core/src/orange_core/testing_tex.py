"""Pytest plugin for the tests that compile with TeX (enabled by the repository's root ``conftest.py``;
``docs/dev/CI.md`` §2, job ``tex``).

Markers:

* ``@pytest.mark.needs_tex`` / ``@pytest.mark.needs_tex("xelatex", …)``: the test compiles with TeX
  Live — ``latexmk`` and ``pdflatex`` plus the programs named — and is skipped where one is missing;
* ``@pytest.mark.uses_tex`` / ``@pytest.mark.uses_tex("xelatex", …)``: the test runs without TeX too
  and checks the compiled result where those programs are installed (``if tex_installed(…)``).

Programs are looked up on ``PATH`` (:func:`shutil.which`). With ``ORANGE_REQUIRE_TEX=1`` (the CI job
``tex``, which selects ``-m "needs_tex or uses_tex"``) the TeX tests cannot pass by not running: a
marked test whose programs are missing fails in its setup, a marked test skipped for any other
reason (a ``skipif``, ``pytest.skip`` in the body) is reported as failed, and a test module skipped
as a whole (``pytest.importorskip`` at module level) is a collection error — it may hold TeX tests.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Generator

import pytest

__all__ = ["BASE_PROGRAMS", "REQUIRE_ENV", "missing_tex", "tex_installed", "tex_required"]

REQUIRE_ENV = "ORANGE_REQUIRE_TEX"
#: What every TeX test needs (the English template: latexmk + pdfLaTeX; BibTeX comes with them).
BASE_PROGRAMS = ("latexmk", "pdflatex")
_MARKERS = ("needs_tex", "uses_tex")


def missing_tex(*programs: str, which: Callable[[str], str | None] = shutil.which) -> list[str]:
    """The programs of :data:`BASE_PROGRAMS` + ``programs`` that are not on ``PATH``, in order."""
    return [name for name in dict.fromkeys((*BASE_PROGRAMS, *programs)) if which(name) is None]


def tex_installed(*programs: str) -> bool:
    """Whether TeX Live with ``programs`` is installed (the condition of a ``uses_tex`` test)."""
    return not missing_tex(*programs)


def tex_required() -> bool:
    """``ORANGE_REQUIRE_TEX=1``: a TeX test that does not run is a failure."""
    return os.environ.get(REQUIRE_ENV) == "1"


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


def pytest_runtest_setup(item: pytest.Item) -> None:
    programs = _programs(item)
    if programs is None:
        return
    missing = missing_tex(*programs)
    if not missing:
        return
    if tex_required():
        pytest.fail(f"{REQUIRE_ENV}=1 but {', '.join(missing)} not found on PATH", pytrace=False)
    if item.get_closest_marker("needs_tex") is not None:
        pytest.skip(f"TeX Live is not installed ({', '.join(missing)} not found)")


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
