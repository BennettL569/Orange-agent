"""Choosing the ledger values a chart or a table shows (plan §5.10 "从账本一键生成图表").

:func:`select_values` takes metric names, runs (explicit ids, or every **citable** run that has one of the
metrics) and an optional split, and returns one :class:`Cell` per (run, metric): the run's ledger
entries of that metric, one per seed. Void runs are never used (one named explicitly →
``run.not_citable``). A (run, metric) with entries for several splits and no split chosen →
``results.ambiguous_values`` with the splits. A seed with several entries uses the last one in ledger
order (the ledger is append-only) and says so in a warning.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from orange_core.experiments.errors import RunNotCitable
from orange_core.experiments.model import LedgerEntry, RunSummary
from orange_core.results.errors import AmbiguousValues, MetricNotFound, NoValues, ResultsInvalid

if TYPE_CHECKING:
    from orange_core.experiments import ExperimentService

__all__ = ["Cell", "Selection", "check_metrics", "select_values"]

METRIC_MAX = 200


@dataclass(frozen=True)
class Cell:
    run: RunSummary
    metric: str
    entries: tuple[LedgerEntry, ...]
    """One per seed, sorted by seed (``None`` first)."""

    @property
    def values(self) -> list[float]:
        return [e.value for e in self.entries]

    @property
    def mean(self) -> float:
        return math.fsum(self.values) / len(self.values)

    @property
    def std(self) -> float | None:
        """Sample standard deviation over the seeds (``None`` for one value)."""
        return statistics.stdev(self.values) if len(self.values) > 1 else None


@dataclass
class Selection:
    runs: list[RunSummary]
    metrics: list[str]
    split: str | None
    cells: dict[tuple[str, str], Cell] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def cell(self, run_id: str, metric: str) -> Cell | None:
        return self.cells.get((run_id, metric))

    @property
    def entries(self) -> list[LedgerEntry]:
        return [e for c in self.cells.values() for e in c.entries]

    @property
    def entry_ids(self) -> list[str]:
        return sorted({e.id for e in self.entries})

    @property
    def run_ids(self) -> list[str]:
        return sorted({c.run.id for c in self.cells.values()})

    def rows(self) -> list[dict[str, Any]]:
        """``[{run, metric, split, seed, value, entry}]`` in run, metric, seed order."""
        out = []
        for run in self.runs:
            for metric in self.metrics:
                cell = self.cell(run.id, metric)
                for e in cell.entries if cell else ():
                    out.append(
                        {"run": run.id, "metric": metric, "split": e.split, "seed": e.seed, "value": e.value,
                         "entry": e.id}
                    )  # fmt: skip
        return out


def check_metrics(metrics: list[str], *, most: int) -> list[str]:
    clean: list[str] = []
    for m in metrics:
        name = m.strip() if isinstance(m, str) else ""
        if not name or len(name) > METRIC_MAX:
            raise ResultsInvalid(
                "a metric name is empty or too long", details={"field": "metrics", "reason": "pattern"}
            )
        if name not in clean:
            clean.append(name)
    if not 1 <= len(clean) <= most:
        raise ResultsInvalid(
            f"give 1 to {most} metrics", details={"field": "metrics", "reason": "count", "limit": most}
        )
    return clean


def _seed_key(entry: LedgerEntry) -> tuple[int, int]:
    return (0, 0) if entry.seed is None else (1, entry.seed)


def select_values(
    svc: ExperimentService,
    metrics: list[str],
    runs: list[str] | None = None,
    *,
    split: str | None = None,
    max_metrics: int,
    max_runs: int = 40,
    entries: Collection[str] | None = None,
) -> Selection:
    """The ledger values of ``metrics`` for ``runs`` (see the module docstring); with ``entries`` only those."""
    metric_names = check_metrics(metrics, most=max_metrics)
    split = split.strip() if isinstance(split, str) and split.strip() else None
    ledger = svc.ledger()
    by_run: dict[str, list[LedgerEntry]] = {}
    for entry in ledger:
        if entries is None or entry.id in entries:
            by_run.setdefault(entry.run_id, []).append(entry)

    def matches(e: LedgerEntry) -> bool:
        return e.name in metric_names and (split is None or e.split == split)

    warnings: list[str] = []
    chosen: list[RunSummary] = []
    if runs:
        if len(runs) > max_runs:
            raise ResultsInvalid(
                f"give at most {max_runs} runs",
                details={"field": "runs", "reason": "count", "limit": max_runs},
            )
        for rid in runs:
            run = svc.get_run(rid)
            if not run.citable:
                raise RunNotCitable(f"run {run.id} is void and cannot be shown", details={"run": run.id})
            if run.id not in {r.id for r in chosen}:
                chosen.append(run)
    else:
        candidates = [
            r for r in sorted(svc.list_runs(), key=lambda r: r.id)
            if r.citable and any(matches(e) for e in by_run.get(r.id, ()))
        ]  # fmt: skip
        if len(candidates) > max_runs:
            warnings.append(f"runs_capped:{max_runs}")
        chosen = candidates[:max_runs]

    selection = Selection(runs=chosen, metrics=metric_names, split=split, warnings=warnings)
    for run in chosen:
        for metric in metric_names:
            found = [
                e for e in by_run.get(run.id, ()) if e.name == metric and (split is None or e.split == split)
            ]
            if not found:
                warnings.append(f"missing:{run.id}:{metric}")
                continue
            splits = sorted({e.split or "" for e in found})
            if split is None and len(splits) > 1:
                raise AmbiguousValues(
                    f"run {run.id} has values of {metric} for several splits; choose one",
                    details={"run": run.id, "metric": metric, "splits": splits, "split_names": ", ".join(
                        s or "—" for s in splits)},
                )  # fmt: skip
            per_seed: dict[int | None, LedgerEntry] = {}
            for e in found:  # ledger order: the last entry of a seed wins
                if e.seed in per_seed:
                    warnings.append(f"duplicate_entries:{run.id}:{metric}")
                per_seed[e.seed] = e
            selection.cells[(run.id, metric)] = Cell(
                run=run, metric=metric, entries=tuple(sorted(per_seed.values(), key=_seed_key))
            )
    for metric in metric_names:
        if not any(m == metric for _, m in selection.cells):
            raise MetricNotFound(
                f"no selected run has a value of {metric}", details={"metric": metric, "split": split or ""}
            )
    if not selection.cells:
        raise NoValues("there is no ledger value to show", details={})
    selection.warnings = list(dict.fromkeys(warnings))
    selection.runs = [r for r in chosen if any((r.id, m) in selection.cells for m in metric_names)]
    return selection
