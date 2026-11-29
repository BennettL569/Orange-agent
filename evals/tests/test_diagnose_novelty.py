"""The novelty-retrieval diagnosis script (``evals/diagnose_novelty.py``): its miss classes and its
refusal to write raw recordings (with abstracts) into the repository."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "diagnose_novelty.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("diagnose_novelty", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_miss_classes() -> None:
    d = _load()
    assert d.classify({"baseline": {"rank": 3}}) == "found"
    assert d.classify({"baseline": {"rank": 14}}) == "ranking"
    deep_hit = [{"match": "all", "rank": 40, "missing_in_source": []}]
    assert d.classify({"baseline": {"rank": None}, "deep": deep_hit, "source_text_words": 200}) == "pool_depth"
    missing = [{"match": "all", "rank": None, "missing_in_source": ["subgrid"]}]
    assert d.classify({"baseline": {"rank": None}, "deep": missing, "source_text_words": 200}) == "vocabulary"
    present = [*missing, {"match": "all", "rank": None, "missing_in_source": []}]
    assert d.classify({"baseline": {"rank": None}, "deep": present, "source_text_words": 200}) == "engine_or_coverage"
    assert d.classify({"baseline": {"rank": None}}) == "not_in_pool"


def test_raw_recordings_stay_outside_the_repository() -> None:
    d = _load()
    inside = SCRIPT.parent / "fixtures" / "http"
    with pytest.raises(SystemExit) as exc:
        asyncio.run(d.main(["novelty-prior", "--raw-dir", str(inside)]))
    assert exc.value.code == 2
