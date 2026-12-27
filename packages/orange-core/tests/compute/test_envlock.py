"""Environment-lock names and the pinned-requirements check."""

from __future__ import annotations

import pytest
from orange_core.compute.envlock import (
    ENVIRONMENT_NAMES,
    LOCK_NAMES,
    is_env_lock_name,
    is_pinned_requirements,
)


@pytest.mark.parametrize(
    "text",
    [
        "numpy==1.26.4",
        "torch==2.4.0+cu121 ; python_version<'4'",
        "uvicorn[standard]==0.3",
        "pkg @ https://x/y.whl",
        "numpy==1.26.4 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n",
        "--index-url https://pypi.org/simple\nnumpy==1.26.4\n",
        "p @ git+https://github.com/a/b@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        "p @ git+https://github.com/a/b@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef#egg=p",
        "p @ HTTPS://x/y.whl",
    ],
)
def test_pinned_requirements(text: str) -> None:
    assert is_pinned_requirements(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "numpy",
        "numpy>=1",
        "numpy==1.*",
        "a==1,<2",
        "p @ file:///tmp/x",
        "-r base.txt",
        "-e .",
        "",
        "# only a comment\n\n",
        "p @ git+https://github.com/a/b",
        "p @ git+https://github.com/a/b@main",
        "p @ ./x.whl",
        "p @ File:///x",
        "p @ git+file:///x",
    ],
)
def test_not_pinned_requirements(text: str) -> None:
    assert is_pinned_requirements(text) is False


def test_env_lock_names() -> None:
    assert all(is_env_lock_name(name) for name in LOCK_NAMES + ENVIRONMENT_NAMES)
    assert not is_env_lock_name("env/uv.lock") and not is_env_lock_name("notes.txt")
