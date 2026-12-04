"""Shared types of the set runners."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from orange_evals.gates import evaluate_gates
from orange_evals.literature import LiteratureMode, Privacy
from orange_evals.runtime import LLM_FIXTURES, EvalEnv, RuntimeKind, make_env, recording_env

__all__ = [
    "MAX_RUN_ERROR_RATIO",
    "LedgerUsage",
    "RunContext",
    "SetResult",
    "Stopwatch",
    "finish",
    "items_digest",
]

#: More failed units (LLM calls, pipeline runs) than this share turns a set into ``status=error``:
#: the numbers then describe the outage, not the system (a bad API key must not "pass").
MAX_RUN_ERROR_RATIO = 0.1


@dataclass
class RunContext:
    runtime: RuntimeKind
    literature_mode: LiteratureMode
    privacy: Privacy = "keywords_only"
    limit: int | None = None
    scratch: Path = field(default_factory=lambda: Path("."))
    log: Callable[[str], None] = print
    fixtures_dir: Path | None = None
    record_llm: bool = False
    """Real runtime: record every LLM answer to :meth:`llm_set_dir` (for ``--runtime replay``)."""
    llm_dir: Path | None = None
    """Root of the LLM recordings (default ``evals/fixtures/llm``); one directory per set."""
    current_set: str | None = None
    """The set being run (``run_sets`` sets it): recordings are per set."""
    _env: EvalEnv | None = None
    _envs: dict[str, EvalEnv] = field(default_factory=dict)

    def llm_set_dir(self) -> Path:
        return (self.llm_dir or LLM_FIXTURES) / (self.current_set or "default")

    def env(self) -> EvalEnv:
        """The runtime environment (built once - per set when recording or replaying LLM answers;
        raises RuntimeUnavailable)."""
        if self.runtime != "replay" and not self.record_llm:
            if self._env is None:
                self._env = make_env(self.runtime)
            return self._env
        key = self.current_set or "default"
        env = self._envs.get(key)
        if env is None:
            if self.runtime == "replay":
                env = make_env("replay", llm_dir=self.llm_set_dir())
            else:
                base = self._envs.get("") or make_env(self.runtime)
                self._envs[""] = base
                env = recording_env(base, self.llm_set_dir(), set_name=self.current_set)
            self._envs[key] = env
        self._env = env
        return env


def items_digest(ids: Sequence[str]) -> str:
    """Short fingerprint of an item sample (which items a run measured)."""
    return hashlib.sha256("\n".join(sorted(ids)).encode("utf-8")).hexdigest()[:16]


class SetResult(BaseModel):
    set: str
    version: str = ""
    status: Literal["ok", "skipped", "error"] = "ok"
    reason: str | None = None
    runtime: str = ""
    n_items: int = 0
    item_ids: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    gates: list[dict[str, Any]] = Field(default_factory=list)
    failures: list[dict[str, Any]] = Field(default_factory=list)
    """Items the system got wrong (precise, for the report)."""
    items: list[dict[str, Any]] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    """Caveats a reader of the numbers must see (shown in summary.md)."""
    duration_s: float = 0.0
    llm_cost_usd: float | None = None
    llm_calls: int = 0
    """Calls charged to the scratch workspaces' budget ledgers (a failed call is not charged)."""
    run_errors: int = 0
    """Units (``run_unit``) that failed to run; counted against the metrics, see MAX_RUN_ERROR_RATIO."""
    run_units: int = 0
    run_unit: str = ""

    @property
    def gate_failed(self) -> bool:
        """A gate failed, or an enforced gate could not be computed (``n/a``)."""
        return any(
            g["status"] == "fail" or (g["status"] == "n/a" and g.get("enforced", True)) for g in self.gates
        )

    @property
    def digest(self) -> str | None:
        return items_digest(self.item_ids) if self.item_ids else None


@dataclass
class LedgerUsage:
    """LLM calls and spend of a set, read from the budget ledgers of its scratch workspaces (the
    MeteredRuntime of the explore services charges every call there, priced by the runtime or the
    model catalog)."""

    calls: int = 0
    cost_usd: float | None = None
    estimated_cost_usd: float = 0.0
    unknown_cost_calls: int = 0

    def add(self, services: Any) -> None:
        total = services.budget.summary().total
        self.calls += total.calls
        self.unknown_cost_calls += total.unknown_cost_calls
        self.estimated_cost_usd = round(self.estimated_cost_usd + total.estimated_cost_usd, 8)
        if total.calls > total.unknown_cost_calls:
            self.cost_usd = round((self.cost_usd or 0.0) + total.cost_usd, 8)

    def apply(self, result: SetResult) -> None:
        result.llm_calls, result.llm_cost_usd = self.calls, self.cost_usd
        result.config["llm_usage"] = asdict(self)


class Stopwatch:
    def __init__(self) -> None:
        self.start = time.monotonic()

    def elapsed(self) -> float:
        return round(time.monotonic() - self.start, 2)


def finish(result: SetResult, ctx: RunContext, watch: Stopwatch) -> SetResult:
    from orange_evals import adapters

    result.runtime = ctx.runtime
    result.duration_s = watch.elapsed()
    if ctx.runtime == "demo":
        result.llm_cost_usd = None  # the DEMO runtime's prices are simulated, not eval budget
    env = ctx._envs.get(ctx.current_set or "default") if (ctx.runtime == "replay" or ctx.record_llm) else None
    if env is not None and env.llm_dir is not None:
        if ctx.runtime == "replay":
            recorded = (env.recording or {}).get("recorded_at") or "?"
            result.notes.append(
                f"LLM answers replayed from {env.llm_dir} (recorded {recorded}): no model was called and the "
                "spend is 0; a prompt or routing change since then shows up as failed units (cache misses)"
            )
        else:
            result.notes.append(f"LLM answers recorded to {env.llm_dir} (for --runtime replay)")
    if adapters.uses_fallback and result.config.get("adapter_fallbacks"):
        result.notes.append(
            "orange_core.explore.pipelines no longer has "
            + ", ".join(result.config["adapter_fallbacks"])
            + ": the evals used their local copies, which may differ from the pipeline's prompt inputs "
            "(update evals/orange_evals/adapters.py; tests/test_adapters.py fails meanwhile)"
        )
    if result.status == "ok":
        result.gates = [g.to_json() for g in evaluate_gates(result.set, result.metrics, runtime=ctx.runtime)]
        if result.run_units and result.run_errors / result.run_units > MAX_RUN_ERROR_RATIO:
            result.status = "error"
            result.reason = (
                f"{result.run_errors} of {result.run_units} {result.run_unit or 'units'} failed "
                f"(more than {MAX_RUN_ERROR_RATIO:.0%}): the metrics describe the failures, not the "
                "system; see the failures list"
            )
    return result
