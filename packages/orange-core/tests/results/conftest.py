"""Runs with ledger values for the figure / table tests."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.workspace import Workspace


@pytest.fixture
def make_run(workspace: Workspace, tmp_path: Path) -> Callable[..., Any]:
    """``make_run(name, [{"name", "value", "split"?, "seed"?}], labels=?, mark=?, point_id=?)`` → run."""
    exp = ExperimentService(workspace)
    counter = {"n": 0}

    def make(name: str, values: list[dict[str, Any]], **kwargs: Any) -> Any:
        counter["n"] += 1
        folder = tmp_path / "runs" / f"{counter['n']}-{name}"
        folder.mkdir(parents=True)
        record = {
            "commit": "0123456789abcdef0123456789abcdef01234567",
            "exit_code": 0,
            "started_at": "2026-11-27T10:00:00Z",
            "ended_at": "2026-11-27T11:00:00Z",
        }
        (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
        (folder / "metrics.jsonl").write_text("".join(json.dumps(v) + "\n" for v in values), encoding="utf-8")
        (folder / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
        mark = kwargs.pop("mark", "for_paper")
        outcome = exp.import_run(folder, title=kwargs.pop("title", "Sweep"), **kwargs)
        if mark:
            exp.mark_run(outcome.run.id, mark, reason="test" if mark == "void" else None)
        return exp.get_run(outcome.run.id)

    return make
