"""Pytest marker for tests that run the external pandoc (never installed by CI)."""

from __future__ import annotations

import os

import pytest

__all__ = ["REQUIRE_ENV", "pandoc_missing", "pandoc_required"]

REQUIRE_ENV = "ORANGE_REQUIRE_PANDOC"
_MARKER = "needs_pandoc"


def pandoc_missing() -> str | None:
    from orange_core.papers.errors import PandocNotFound
    from orange_core.papers.word import find_pandoc

    try:
        find_pandoc()
    except PandocNotFound as exc:
        return str(exc.details.get("reason") or "missing")
    return None


def pandoc_required() -> bool:
    return os.environ.get(REQUIRE_ENV) == "1"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", f"needs_pandoc: runs the external pandoc 3.1+ with Lua; skipped without it, a failure with {REQUIRE_ENV}=1"
    )


def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker(_MARKER) is None:
        return
    reason = pandoc_missing()
    if reason is None:
        return
    if pandoc_required():
        pytest.fail(f"{REQUIRE_ENV}=1 but pandoc is not usable ({reason})", pytrace=False)
    pytest.skip(f"pandoc 3.1+ with Lua is not installed ({reason})")
