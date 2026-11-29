"""novelty-prior under a real runtime also measures the pipeline's search-term expansion
(``recall_at_10_expanded``, informational); under the demo runtime it is not computed."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.literature import Work, WorkIds
from orange_core.literature.testing import FakeLiteratureService
from orange_evals.datasets import load_set
from orange_evals.runners import novelty
from orange_evals.runners.base import RunContext


def _fake_literature(items: list[Any]) -> Any:
    corpus = [
        Work(
            ids=WorkIds(doi=f"10.1000/src{n}"),
            title=item.source_title,
            year=item.source_year,
            abstract=f"{item.idea.problem} {item.idea.method}",
            sources_seen=["arxiv"],
        )
        for n, item in enumerate(items)
    ]
    service = FakeLiteratureService(corpus)

    async def aclose() -> None:
        return None

    return SimpleNamespace(
        service=service,
        mode="live",
        describe=lambda: {"mode": "fake"},
        notes=lambda: [],
        aclose=aclose,
        misses=[],
        http=None,
    )


def _ctx(tmp_path: Path, runtime: str) -> RunContext:
    from orange_core.explore.demo import build_demo_runtime, demo_app_config
    from orange_evals.runtime import EvalEnv

    ctx = RunContext(runtime=runtime, literature_mode="live", scratch=tmp_path / "scratch", log=lambda _m: None, limit=2)
    # a "real" runtime that answers like the demo one (no provider, no network)
    ctx._env = EvalEnv(kind=runtime, app_config=demo_app_config(), runtime=build_demo_runtime())  # type: ignore[arg-type]
    return ctx


@pytest.mark.parametrize("runtime", ["real", "demo"])
async def test_expanded_recall_only_under_a_real_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    ds = load_set("novelty-prior")
    lit = _fake_literature(list(ds.items))
    monkeypatch.setattr(novelty, "open_literature", lambda *a, **k: lit)
    result = await novelty.run_prior(ds, _ctx(tmp_path, runtime))
    assert result.status == "ok", result.reason
    if runtime == "real":
        assert result.metrics["recall_at_10_expanded"] is not None
        assert result.metrics["expansion_errors"] == 0
        for row in result.items:
            assert row["expanded_queries"]  # the scout's keyword queries, reduced to keywords
            assert all(len(q.split()) <= 5 for q in row["expanded_queries"])
        assert result.llm_calls >= 2 * len(result.items)  # critic + scout per item
    else:
        assert "recall_at_10_expanded" not in result.metrics
        assert all("expanded_queries" not in row for row in result.items)
