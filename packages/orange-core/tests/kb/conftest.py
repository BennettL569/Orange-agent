"""Helpers for knowledge-base tests: a minimal PDF writer (:func:`orange_core.kb.testing.build_pdf`) and a
deterministic embedder."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.kb.testing import HIDDEN_STYLES, HashEmbedder, build_pdf

__all__ = ["HIDDEN_STYLES", "build_pdf"]


@pytest.fixture
def make_pdf() -> Callable[..., bytes]:
    return build_pdf


@pytest.fixture
def hash_embedder() -> HashEmbedder:
    return HashEmbedder()


@pytest.fixture
def write(tmp_path: Path) -> Callable[[Path, str | bytes], Path]:
    """``write(path, content)`` creating parent folders; str is written as UTF-8."""

    def _write(path: Path, content: str | bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    return _write
