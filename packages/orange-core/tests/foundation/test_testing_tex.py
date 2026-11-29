"""The TeX test markers (:mod:`orange_core.testing_tex`): without TeX a ``needs_tex`` test is skipped
and a ``uses_tex`` test runs; with ``ORANGE_REQUIRE_TEX=1`` (the CI job ``tex``) no TeX test can pass
by not running. Each case runs pytest in a subprocess on a throwaway test folder, with ``PATH``
holding only the programs the case gives it."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from orange_core.testing_tex import missing_tex, tex_installed

TESTS = """
import pytest

@pytest.mark.needs_tex
def test_compiles():
    pass

@pytest.mark.needs_tex("xelatex")
def test_compiles_chinese():
    pass

@pytest.mark.parametrize("lang", ["en", pytest.param("zh", marks=pytest.mark.needs_tex("xelatex"))])
def test_param_marked(lang):
    pass

@pytest.mark.uses_tex
def test_uses():
    pass

@pytest.mark.needs_tex
@pytest.mark.skipif(True, reason="another reason")
def test_skipped_otherwise():
    pass

@pytest.mark.uses_tex
def test_skips_itself():
    pytest.skip("not today")

def test_not_tex():
    pytest.skip("unrelated")
"""


def _run(tmp_path: Path, programs: tuple[str, ...], *, require: bool) -> dict[str, str]:
    """``nodeid`` (or module name for a collection report) → passed / skipped / failed."""
    root = tmp_path / ("require" if require else "plain") / "-".join(programs or ("none",))
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True)
    for name in programs:
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
    suite = root / "suite"
    suite.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (suite / "conftest.py").write_text('pytest_plugins = ["orange_core.testing_tex"]\n', encoding="utf-8")
    (suite / "test_inner.py").write_text(TESTS, encoding="utf-8")
    (suite / "test_gone.py").write_text(
        'import pytest\npytest.importorskip("no_such_module_x")\n', encoding="utf-8"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("ORANGE_REQUIRE_TEX", "PYTEST_ADDOPTS")}
    env["PATH"] = str(bin_dir)
    if require:
        env["ORANGE_REQUIRE_TEX"] = "1"
    xml = root / "report.xml"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(suite / "pytest.ini"),
         "--rootdir", str(suite), "--continue-on-collection-errors", f"--junitxml={xml}", str(suite)],
        cwd=suite, env=env, capture_output=True, timeout=120, check=False,
    )  # fmt: skip
    outcomes: dict[str, str] = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        kinds = {child.tag for child in case}
        outcome = "failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"
        outcomes[case.get("name", "")] = outcome
    return outcomes


@pytest.mark.skipif(os.name != "posix", reason="needs executable shell scripts on PATH")
def test_without_tex_needs_tex_skips_and_uses_tex_runs(tmp_path: Path) -> None:
    assert _run(tmp_path, (), require=False) == {
        "test_compiles": "skipped",
        "test_compiles_chinese": "skipped",
        "test_param_marked[en]": "passed",
        "test_param_marked[zh]": "skipped",
        "test_uses": "passed",
        "test_skipped_otherwise": "skipped",
        "test_skips_itself": "skipped",
        "test_not_tex": "skipped",
        "test_gone": "skipped",
    }


@pytest.mark.skipif(os.name != "posix", reason="needs executable shell scripts on PATH")
def test_orange_require_tex_turns_every_tex_skip_into_a_failure(tmp_path: Path) -> None:
    assert _run(tmp_path, (), require=True) == {
        "test_compiles": "failed",  # latexmk and pdflatex missing
        "test_compiles_chinese": "failed",
        "test_param_marked[en]": "passed",  # not a TeX test
        "test_param_marked[zh]": "failed",
        "test_uses": "failed",  # runs without TeX elsewhere, but not in the TeX job
        "test_skipped_otherwise": "failed",  # a TeX test skipped for any reason
        "test_skips_itself": "failed",
        "test_not_tex": "skipped",  # other tests may still skip
        "test_gone": "failed",  # a module skipped as a whole may hold TeX tests
    }
    # TeX without XeTeX: only what needs xelatex fails
    with_tex = _run(tmp_path, ("latexmk", "pdflatex"), require=True)
    assert {k: v for k, v in with_tex.items() if v != "passed"} == {
        "test_compiles_chinese": "failed",
        "test_param_marked[zh]": "failed",
        "test_skipped_otherwise": "failed",
        "test_skips_itself": "failed",
        "test_not_tex": "skipped",
        "test_gone": "failed",
    }


def test_missing_tex_lists_the_base_programs_and_the_ones_asked_for() -> None:
    have = {"latexmk", "xelatex"}
    which = lambda name: f"/t/{name}" if name in have else None  # noqa: E731
    assert missing_tex(which=which) == ["pdflatex"]
    assert missing_tex("xelatex", "lualatex", "pdflatex", which=which) == ["pdflatex", "lualatex"]
    have.add("pdflatex")
    assert missing_tex("xelatex", which=which) == []
    assert tex_installed("no-such-tex-program-x") is False
