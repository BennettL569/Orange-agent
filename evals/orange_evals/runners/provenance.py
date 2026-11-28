"""provenance: unsourced numbers in papers Orange writes (plan §5.14). Paper writing arrives in M1b,
so v0 has no items and the set is reported as skipped; the metric itself
(:func:`orange_evals.metrics.count_unsourced_numbers`) is implemented and unit-tested."""

from __future__ import annotations

from typing import Any

from orange_evals.datasets import Dataset
from orange_evals.runners.base import RunContext, SetResult, Stopwatch, finish

SET = "provenance"


async def run(ds: Dataset[Any], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    result = SetResult(
        set=SET,
        version=ds.header.version,
        status="skipped",
        reason="placeholder until M1b: Orange does not write papers yet (no generated text to check)",
        n_items=len(ds),
    )
    return finish(result, ctx, watch)
