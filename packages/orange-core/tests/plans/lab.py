"""A point with a locked plan and results that were really imported, on a clock that the test moves."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from orange_core.clock import FrozenClock
from orange_core.experiments import ExperimentService
from orange_core.plans import PlanService
from orange_core.plans.comparison import Comparison
from orange_core.points.experiment_evidence import EvidenceRequest, collect_evidence
from orange_core.points.model import ExperimentEvidence
from orange_core.points.service import PointService
from orange_core.shared_types import RigorItem
from orange_core.workspace import Workspace

HOUR = timedelta(hours=1)
#: The lock, the start of the runs on the next day, and the day on which they are imported.
LOCK = datetime(2026, 12, 31, 17, 12, tzinfo=UTC)
START = LOCK + 16 * HOUR
IMPORT = LOCK + 72 * HOUR
YES = dict.fromkeys(RigorItem, True)
PRE, SWAP = RigorItem.PREREGISTERED_METRIC, RigorItem.NO_POST_HOC_METRIC_SWAP

PLAN: dict[str, Any] = {
    "hypothesis": "H1",
    "metrics": [{"name": "acc", "better": "higher"}],
    "baselines": [{"name": "Dense transformer"}],
    "datasets": [{"name": "CIFAR-100"}],
    "seeds": 3,
    "ablations": [{"name": "without the gate"}],
    "success": "better",
    "stop": "40 hours",
}

Values = Callable[[int, bool], Any]


def acc(seed: int, ours: bool) -> Any:
    return {"acc": (0.93 if ours else 0.90) + seed / 1000}


def metric(name: str, better: str = "higher") -> dict[str, str]:
    return {"name": name, "better": better}


class Lab:
    def __init__(self, ws: Workspace, tmp: Path, clock: FrozenClock) -> None:
        self.ws, self.tmp, self.clock = ws, tmp, clock
        self.points, self.plans, self.experiments = PointService(ws), PlanService(ws), ExperimentService(ws)
        self.pid = self.points.add_user_point("does sparse attention keep accuracy?", hypothesis="H1", method="M").id
        self.folders: dict[str, Path] = {}

    def lock(self, at: datetime = LOCK, *, count_earlier_runs: bool = False, **changes: Any) -> None:
        self.clock.set(at)
        now = self.plans.get(self.pid)
        last = now.locked.plan.model_dump() if now.locked else deepcopy(PLAN)
        self.plans.lock(
            self.pid,
            plan={**last, **changes},
            draft_seq=now.draft_seq,
            plan_seq=now.plan_seq,
            reason="a reason" if now.locked else "",
            count_earlier_runs=count_earlier_runs,
        )

    def run(
        self,
        plan: str | None,
        seed: int | None,
        metrics: Any,
        *,
        start: datetime | str | float | None = START,
        end: datetime | str | None = None,
        dataset: str | None = "cifar100",
        imported: datetime = IMPORT,
        **record: Any,
    ) -> str:
        folder = self.tmp / f"result-{len(self.folders) + 1}"
        folder.mkdir()
        if isinstance(start, datetime):
            end = end or start + HOUR
        labels = {k: v for k, v in (("plan", plan), ("dataset", dataset)) if v}
        record = {"exit_code": 0, "labels": labels, "seed": seed, "started_at": start, "ended_at": end, **record}
        record = {k: v.timestamp() if isinstance(v, datetime) else v for k, v in record.items() if v is not None}
        (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
        (folder / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        (folder / "stdout.log").write_text(folder.name, encoding="utf-8")
        return self.bring(folder, imported)

    def bring(self, folder: Path, imported: datetime = IMPORT) -> str:
        self.clock.set(imported)
        rid = self.experiments.import_run(folder, point_id=self.pid, title="results").run.id
        self.folders[rid] = folder
        return rid

    def all(self, values: Values = acc, **options: Any) -> list[str]:
        """Everything the plan asks for: three seeds of the method and of the baseline, one ablation."""
        ours = [self.run("method", seed, values(seed, True), **options) for seed in (1, 2, 3)]
        theirs = [self.run("Dense-Transformer", seed, values(seed, False), **options) for seed in (1, 2, 3)]
        return [*ours, *theirs, self.run("without the gate", 1, values(0, True), **options)]

    def say(self, runs: Mapping[str, Any] | None = None, values: Mapping[str, Any] | None = None) -> None:
        self.plans.match(self.pid, plan_seq=self.plans.get(self.pid).plan_seq, runs=runs, values=values)

    def page(self) -> Comparison:
        comparison = self.plans.view(self.pid).comparison
        assert comparison is not None
        return comparison

    def request(self, metric: str = "acc", better: str = "higher", split: str | None = None, **over: Any) -> EvidenceRequest:
        """Evidence from every run that is something in the plan, unless ``over`` names the runs."""
        known = self.page().runs
        arms = {arm: [r.run for r in known if r.kind == arm] for arm in ("method", "baseline", "ablation")}
        return EvidenceRequest(**{"metric": metric, "better": better, "split": split, "rigor": YES, **arms, **over})

    def evidence(self, *args: Any, **over: Any) -> ExperimentEvidence:
        return collect_evidence(self.ws, self.points.get(self.pid), self.request(*args, **over))
