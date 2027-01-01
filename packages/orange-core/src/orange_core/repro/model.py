"""``manifest.json`` of a reproduction package (``schemas/repro/manifest.schema.json``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "REPRO_FORMAT",
    "REPRO_VERSION",
    "ReproArtifact",
    "ReproCode",
    "ReproExcluded",
    "ReproFigure",
    "ReproManifest",
    "ReproPlan",
    "ReproRun",
    "ReproScope",
    "ReproTable",
    "ReproValue",
]

REPRO_FORMAT = "orange-repro"
REPRO_VERSION = 1

FileStatus = Literal["match", "differs", "missing", "not_recorded"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReproScope(_Model):
    paper: str | None = None
    """Paper id (``W0001``) when the package is for a paper."""
    runs: list[str] = Field(default_factory=list)
    """Runs named explicitly."""


class ReproCode(_Model):
    commit: str | None = None
    dirty: bool | None = None
    snapshot: Literal[
        "included", "no_repo", "missing_commit", "too_large", "excluded", "not_recorded", "failed"
    ]
    file: str | None = None
    """``experiments/<E>/code-<commit12>.tar`` when included."""


class ReproArtifact(_Model):
    path: str
    bytes: int
    sha256: str


class ReproRun(_Model):
    id: str
    experiment: str
    point: str | None = None
    mark: str
    provenance: Literal["complete", "partial"]
    missing_provenance: list[str] = Field(default_factory=list)
    command: list[str] | None = None
    seeds: dict[str, int] | None = None
    data_manifest: Literal["match", "differs", "not_recorded", "no_manifest"]
    env_lock: FileStatus
    env_lock_file: str | None = None
    """Path in the package of the environment lock included for the run (``env/<sha12>/<name>`` or
    ``experiments/<E>/...``); ``None`` when no lock was included."""
    contract: FileStatus | Literal["excluded"] | None = None
    """Whether the run recorded the hash of its experiment plan: ``match`` for any version, ``excluded`` when the
    plan was left out on request; ``None`` (left out of the JSON) when there is neither a plan nor a hash. It says
    nothing about the order: a script may write the hash at its end."""
    contract_file: str | None = None
    """Path in the package of the plan: the version whose hash the run recorded, else the one in force when it
    started, else the latest. Not one of ``plans``: a ``contract.yaml`` in the folder of the experiment that was not
    locked in Orange. ``None`` when none was included."""
    plan_at_start: list[int] | None = None
    """The versions that may have been in force when the run started, by its start time in ``run.json`` and the log
    number of its import; 0: none was locked yet. More than one: it cannot be told."""
    plan_left_out: Literal[True] | None = None
    """The user said that the run is not part of the plan."""
    code: ReproCode
    files: list[str] = Field(default_factory=list)
    """Files of the run copied into ``runs/<R>/``."""
    files_changed: list[str] = Field(default_factory=list)
    """Copied files whose SHA-256 is no longer the one ``run.json`` records."""
    artifacts: list[ReproArtifact] = Field(default_factory=list)
    """Files under ``artifacts/`` (not copied: verify them with these sizes and hashes)."""


class ReproPlan(_Model):
    """One locked version of the experiment plan of a research point."""

    point: str
    version: int
    locked_at: datetime
    sha256: str
    file: str
    """``experiments/<E>/contract.yaml`` for the latest version, else ``contract-v<n>.yaml``."""


class ReproValue(_Model):
    key: str
    entry: str
    run: str


class ReproFigure(_Model):
    path: str
    """Path in the package (``figures/<name>``)."""
    source: str
    """Workspace-relative path of the figure."""
    generator: str | None = None
    tool: str | None = None
    script: str | None = None
    script_included: bool = False
    runs: list[str] = Field(default_factory=list)
    ledger_entries: list[str] = Field(default_factory=list)
    status: str


class ReproTable(_Model):
    path: str
    source: str
    runs: list[str] = Field(default_factory=list)
    keys: list[str] = Field(default_factory=list)


class ReproExcluded(_Model):
    item: str
    reason: str


class ReproManifest(_Model):
    format: Literal["orange-repro"] = REPRO_FORMAT
    version: int = REPRO_VERSION
    orange_version: str
    created_at: datetime
    language: str
    scope: ReproScope
    runs: list[ReproRun] = Field(default_factory=list)
    plans: list[ReproPlan] = Field(default_factory=list)
    values: list[ReproValue] = Field(default_factory=list)
    figures: list[ReproFigure] = Field(default_factory=list)
    tables: list[ReproTable] = Field(default_factory=list)
    datasets: int = 0
    paper_build: dict[str, Any] | None = None
    excluded: list[ReproExcluded] = Field(default_factory=list)
    files: dict[str, str] = Field(default_factory=dict)
    """Every file of the package except ``manifest.json`` and ``CHECKSUMS.sha256`` → SHA-256."""
