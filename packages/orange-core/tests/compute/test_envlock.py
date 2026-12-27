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
        "--extra-index-url=https://x/?a=b\n--no-binary :all:\n--no-index\nnumpy==1.26.4\n",
        "numpy==1.26.4 # a note\n",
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
        # each of these makes pip install something that is not pinned
        "--index-url https://pypi.org/simple -r unpinned.txt\nnumpy==1.26.4\n",
        "--no-index -e .\nnumpy==1.26.4\n",
        "--no-index \\\n-e .\nnumpy==1.26.4\n",
        "--edit .\nnumpy==1.26.4\n",
        "--requirem unpinned.txt\nnumpy==1.26.4\n",
        "# note\x0cflask\nnumpy==1.26.4\n",
        "# note\u2028flask\nnumpy==1.26.4\n",
        "# note\x85flask\nnumpy==1.26.4\n",
        "# note \\\nflask\nnumpy==1.26.4\n",
        "p @ git+https://github.com/a/b@main#@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        "p @ git+https://github.com/a/b#egg=p&x=@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        "p @ git+https://github.com/a/b?x=@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        "numpy --hash=sha256:abc ==1.0",
        "numpy==${VERSION}",
        "numpy==1.0 -e .",
        "p @ git+https://user@deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",  # that is the host name
        "numpy==1.26.4 --hash= -runpinned.txt",
        "numpy===",
        "numpy==1.0>=0.5",
    ],
)
def test_not_pinned_requirements(text: str) -> None:
    assert is_pinned_requirements(text) is False


def test_env_lock_names() -> None:
    assert all(is_env_lock_name(name) for name in LOCK_NAMES + ENVIRONMENT_NAMES)
    assert not is_env_lock_name("env/uv.lock") and not is_env_lock_name("notes.txt")
