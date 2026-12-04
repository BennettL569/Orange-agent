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


def test_a_probed_program_that_does_not_run_counts_as_missing() -> None:
    """biber can be installed and still not start (its self-extraction fails on the development Mac):
    a test that names it is then skipped (a failure in the CI job ``tex``)."""
    which = lambda name: f"/t/{name}"  # noqa: E731
    assert missing_tex("xelatex", "biber", which=which, works=lambda path: False) == ["biber"]
    assert missing_tex("xelatex", "biber", which=which, works=lambda path: True) == []
    assert missing_tex("xelatex", which=which, works=lambda path: False) == []  # only biber is probed


DOCKER_TESTS = """
import pytest

@pytest.mark.needs_docker_tex
def test_in_docker():
    pass

def test_plain():
    pass
"""

_NO_DAEMON = "#!/bin/sh\nexit 1\n"
_NO_IMAGE = '#!/bin/sh\ncase "$1" in version) echo 27.0; exit 0;; esac\nexit 1\n'
_IMAGE = (
    '#!/bin/sh\ncase "$1" in version) echo 27.0;; image) echo "texlive/texlive@sha256:abc";; esac\nexit 0\n'
)


def _run_docker(tmp_path: Path, docker: str | None, *, require: bool) -> dict[str, str]:
    """Like :func:`_run` for a ``needs_docker_tex`` test; ``docker`` is the fake ``docker`` script."""
    variant = {None: "none", _NO_DAEMON: "no-daemon", _NO_IMAGE: "no-image", _IMAGE: "image"}[docker]
    root = tmp_path / f"docker-{'require' if require else 'plain'}-{variant}"
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True)
    if docker is not None:
        exe = bin_dir / "docker"
        exe.write_text(docker, encoding="utf-8")
        exe.chmod(0o755)
    suite = root / "suite"
    suite.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (suite / "conftest.py").write_text('pytest_plugins = ["orange_core.testing_tex"]\n', encoding="utf-8")
    (suite / "test_docker.py").write_text(DOCKER_TESTS, encoding="utf-8")
    drop = ("ORANGE_REQUIRE_TEX", "ORANGE_REQUIRE_DOCKER_TEX", "PYTEST_ADDOPTS", "ORANGE_TEX_DOCKER_IMAGE")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["PATH"] = f"{bin_dir}{os.pathsep}/bin{os.pathsep}/usr/bin"
    if require:
        env["ORANGE_REQUIRE_DOCKER_TEX"] = "1"
    xml = root / "report.xml"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(suite / "pytest.ini"),
         "--rootdir", str(suite), f"--junitxml={xml}", str(suite)],
        cwd=suite, env=env, capture_output=True, timeout=120, check=False,
    )  # fmt: skip
    outcomes: dict[str, str] = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        kinds = {child.tag for child in case}
        outcome = "failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"
        outcomes[case.get("name", "")] = outcome
    return outcomes


@pytest.mark.skipif(os.name != "posix", reason="needs executable shell scripts on PATH")
def test_docker_tex_tests_run_only_with_the_image_present(tmp_path: Path) -> None:
    for docker in (None, _NO_DAEMON, _NO_IMAGE):
        assert _run_docker(tmp_path, docker, require=False) == {
            "test_in_docker": "skipped",
            "test_plain": "passed",
        }
        # the workflow tex-docker.yml: a Docker TeX test that does not run is a failure
        assert _run_docker(tmp_path, docker, require=True) == {
            "test_in_docker": "failed",
            "test_plain": "passed",
        }
    assert _run_docker(tmp_path, _IMAGE, require=True) == {"test_in_docker": "passed", "test_plain": "passed"}
