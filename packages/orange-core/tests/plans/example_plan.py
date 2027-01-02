"""A complete plan, and short ways to lock one and to bring a run."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from orange_core.experiments import ExperimentService
from orange_core.plans import PlanService, PointPlan
from orange_core.points.service import PointService
from orange_core.workspace import Workspace

TITLE = "Sparse attention keeps accuracy at half the memory"
PLAN: dict[str, Any] = {
    "hypothesis": "Top-k sparse attention keeps the accuracy of a dense transformer at half the memory.",
    "steps": "Train both models for 100 epochs.",
    "metrics": [
        {"name": "peak memory", "better": "lower", "note": "GB, training"},
        {"name": "accuracy", "better": "higher", "note": "%, test set"},
    ],
    "baselines": [{"name": "Dense transformer", "note": "official code"}],
    "datasets": [{"name": "CIFAR-100"}],
    "seeds": 3,
    "ablations": [{"name": "without the gate"}],
    "success": "Accuracy at most 0.5 points below, with half the memory.",
    "stop": "After 40 GPU hours.",
}


def plan(**changes: Any) -> dict[str, Any]:
    return {**deepcopy(PLAN), **changes}


def add_point(ws: Workspace, title: str = TITLE) -> str:
    return PointService(ws).add_user_point(title).id


def lock(ws: Workspace, pid: str, content: dict[str, Any] | None = None, **options: Any) -> PointPlan:
    """Lock ``content`` with the numbers as they are now."""
    service = PlanService(ws)
    now = service.get(pid)
    content = PLAN if content is None else content
    return service.lock(pid, plan=content, draft_seq=now.draft_seq, plan_seq=now.plan_seq, **options)


def bring_run(ws: Workspace, folder: Path, pid: str | None, **options: Any) -> str:
    folder.mkdir(parents=True)
    (folder / "metrics.json").write_text(json.dumps({"acc": 0.93}), encoding="utf-8")
    (folder / "stdout.log").write_text(folder.name, encoding="utf-8")
    options = options or {"title": folder.name}
    return ExperimentService(ws).import_run(folder, point_id=pid, **options).run.id
