"""Experiments, runs and ledger entries as Orange stores and shows them (plan §5.10)."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.compute.record import RunCost

__all__ = [
    "EXPERIMENT_PREFIX",
    "LEDGER_VERSION",
    "METRIC_NAME_RE",
    "RUN_PREFIX",
    "Experiment",
    "LedgerEntry",
    "LedgerSource",
    "RunMark",
    "RunSummary",
]

EXPERIMENT_PREFIX = "E"
RUN_PREFIX = "R"
LEDGER_VERSION = 1

#: Metric names: printable, no control characters, at most 200 characters.
METRIC_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,200}$")


class RunMark(StrEnum):
    """How a run may be used (plan §5.10 "标记"). ``void`` is final: a void run can never be cited."""

    NONE = "none"
    FOR_PAPER = "for_paper"
    VOID = "void"


class Experiment(BaseModel):
    """One experiment (``experiments/E0012-<slug>/``)."""

    model_config = ConfigDict(frozen=True)

    id: str
    slug: str = ""
    title: str = ""
    point_id: str | None = None
    dir: str
    """Path relative to the workspace root, ``experiments/E0012-<slug>``."""
    created_at: datetime | None = None
    run_ids: tuple[str, ...] = ()
    revision: int = 0
    updated_seq: int = 0


class RunSummary(BaseModel):
    """What run lists show; the full record is ``run.json`` (:class:`~orange_core.compute.RunRecord`)."""

    model_config = ConfigDict(frozen=True)

    id: str
    experiment_id: str
    point_id: str | None = None
    dir: str
    """Path relative to the workspace root, ``experiments/E0012-<slug>/runs/R0003``."""
    origin: Literal["import", "executor"] = "import"
    import_id: str | None = None
    """Opaque id shared by the run's ledger entries (entries of a failed import are ignored)."""
    status: str = "unknown"
    exit_code: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    backend_id: str | None = None
    backend_host: str | None = None
    provenance: Literal["complete", "partial"] = "partial"
    missing_provenance: tuple[str, ...] = ()
    seeds: dict[str, int] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    cost: RunCost | None = None
    """Cost recorded in ``run.json`` at import (runs imported before it was projected: ``None``;
    their ``run.json`` still has it)."""
    ledger_count: int = 0
    content_sha256: str | None = None
    """Fingerprint of the imported files (duplicate imports are refused unless allowed)."""
    mark: RunMark = RunMark.NONE
    mark_reason: str | None = None
    marked_at: datetime | None = None
    imported_at: datetime | None = None
    revision: int = 0
    updated_seq: int = 0

    @property
    def citable(self) -> bool:
        """A run may be cited unless it is void."""
        return self.mark is not RunMark.VOID

    def as_json(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["citable"] = self.citable
        return data


class LedgerSource(BaseModel):
    """Where a ledger value comes from."""

    model_config = ConfigDict(extra="forbid")

    file: str
    """Path relative to the workspace root (the copy inside the run directory)."""
    sha256: str
    line: int | None = None
    """1-based line in a ``.jsonl`` file."""
    key: str | None = None
    """Key in a ``.json`` file."""


class LedgerEntry(BaseModel):
    """One line of ``results/ledger.jsonl`` (append-only; written by Orange code paths only)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = LEDGER_VERSION
    id: str
    """``led_<ULID>``."""
    run_id: str
    experiment_id: str
    point_id: str | None = None
    import_id: str | None = None
    name: str = Field(max_length=200)
    value: float
    unit: str | None = Field(None, max_length=32)
    split: str | None = Field(None, max_length=64)
    seed: int | None = None
    step: int | None = None
    origin: Literal["import", "analysis"] = "import"
    source: LedgerSource
    imported_at: datetime
