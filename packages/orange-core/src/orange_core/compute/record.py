"""``run.json`` — the authoritative record of one run (plan §5.10 "evidence ledger", §5.19).

``experiments/E<NNNN>-<slug>/runs/R<NNNN>/run.json`` is written by Orange only (today by
``orange run import``, later by the executor). It carries the provenance the plan asks for: the
code's git commit and the hash of uncommitted changes, the config hash, the environment-lock hash,
the data-manifest hash, the seeds, hardware and driver information, start and end time, exit code,
cost and ``trace_id`` — plus where it ran (backend id / host) and a summary of its metrics. The
experiment's contract hash is stored when a record has one, but is not required. ``cmd.sh`` next
to it, when present, is only the human-readable version.

Provenance completeness
-----------------------
:data:`PROVENANCE_FIELDS` lists what a run needs to be reproducible. A run that lacks any of them is
still accepted (results computed elsewhere often come without them) but is marked
``provenance = "partial"`` with the missing names in ``missing_provenance``; every list and page
shows it. ``cost`` and ``trace_id`` are recorded when known but are not required (a run on your own
server has no metered cost; ``trace_id`` exists only for runs Orange started). Stored lists from
older versions (which required the contract hash) are corrected when read by
:func:`current_provenance`; nothing is rewritten.

The JSON Schema is exported to ``schemas/compute/run.schema.json``
(``uv run python scripts/export_schemas.py``); ``schema_version`` is bumped for incompatible changes.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orange_core.compute.spec import RunSpec, normalize_sha256

__all__ = [
    "PROVENANCE_FIELDS",
    "RETIRED_PROVENANCE_FIELDS",
    "RUN_RECORD_VERSION",
    "BackendRef",
    "FileEntry",
    "GpuInfo",
    "Hardware",
    "Provenance",
    "RunCost",
    "RunRecord",
    "RunSource",
    "RunStatus",
    "current_provenance",
    "missing_provenance",
    "status_from_exit_code",
]

RUN_RECORD_VERSION = 1

RunStatus = Literal["succeeded", "failed", "cancelled", "unknown"]

#: Fields of :class:`Provenance` (plus run times and exit code) a complete record has.
PROVENANCE_FIELDS: tuple[str, ...] = (
    "git_commit",
    "git_dirty",
    "config_sha256",
    "env_lock_sha256",
    "data_manifest_sha256",
    "seeds",
    "hardware",
    "started_at",
    "ended_at",
    "exit_code",
)

#: Names older versions required and listed as missing; dropped whenever a stored list is read.
RETIRED_PROVENANCE_FIELDS: frozenset[str] = frozenset({"contract_sha256"})


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class GpuInfo(_Model):
    """One accelerator."""

    name: str = Field(max_length=200)
    vendor: Literal["nvidia", "apple", "amd", "intel", "other"] = "other"
    memory_mb: int | None = Field(None, ge=0)
    """Device memory (Apple GPUs share the system memory: ``None``)."""


class Hardware(_Model):
    """Machine a run executed on (or that a backend check found)."""

    hostname: str | None = Field(None, max_length=253)
    os: str | None = Field(None, max_length=200)
    """Kernel / OS name and release, e.g. ``Linux 6.8.0`` or ``Darwin 25.1.0``."""
    arch: str | None = Field(None, max_length=50)
    cpu: str | None = Field(None, max_length=200)
    cpus: int | None = Field(None, ge=1)
    memory_gb: float | None = Field(None, ge=0)
    gpus: list[GpuInfo] = Field(default_factory=list, max_length=64)
    driver: str | None = Field(None, max_length=200)
    """GPU driver version (e.g. NVIDIA ``550.54.15``)."""
    cuda: str | None = Field(None, max_length=50)
    python: str | None = Field(None, max_length=50)

    def has_facts(self) -> bool:
        """True when something about the machine itself is known (OS, architecture, CPU, memory,
        GPUs, driver, CUDA). A host name or a Python version alone is not hardware information."""
        return bool(
            self.os
            or self.arch
            or self.cpu
            or self.cpus is not None
            or self.memory_gb is not None
            or self.gpus
            or self.driver
            or self.cuda
        )


class Provenance(_Model):
    """Hashes and facts that make a run reproducible (plan §5.10). ``None`` = not recorded."""

    contract_sha256: str | None = None
    """Optional: SHA-256 of the experiment's ``contract.yaml`` the run followed.
    Not required for complete provenance."""
    git_commit: str | None = Field(None, max_length=64)
    """Commit of the experiment code (``code/`` repository)."""
    git_dirty: bool | None = None
    """Whether the working tree had uncommitted changes (``False`` = clean)."""
    git_dirty_sha256: str | None = None
    """SHA-256 of ``git diff HEAD`` when ``git_dirty`` is true."""
    config_sha256: str | None = None
    """SHA-256 of the run's configuration file(s)."""
    env_lock_sha256: str | None = None
    """SHA-256 of the environment lock (``uv.lock``, ``pixi.lock``, ``requirements.txt`` …)."""
    env_lock_path: str | None = Field(None, max_length=1000)
    """As ``run.json`` gives it, or relative to the run folder when Orange found the file at import."""
    data_manifest_sha256: str | None = None
    """SHA-256 of the workspace's ``data/MANIFEST.sha256`` (``data/`` is at the workspace root)."""
    seeds: dict[str, int] | None = None
    """Random seeds by name (``{"seed": 1}``, ``{"torch": 1, "numpy": 1}``)."""
    hardware: Hardware | None = None
    trace_id: str | None = Field(None, max_length=200)
    """Orange trace id (runs started by Orange only)."""

    @field_validator(
        "contract_sha256", "git_dirty_sha256", "config_sha256", "env_lock_sha256", "data_manifest_sha256"
    )
    @classmethod
    def _sha(cls, v: str | None) -> str | None:
        return None if v is None else normalize_sha256(v)

    @field_validator("git_commit")
    @classmethod
    def _commit(cls, v: str | None) -> str | None:
        if v is None:
            return None
        text = v.strip().lower()
        if not (7 <= len(text) <= 64) or any(c not in "0123456789abcdef" for c in text):
            raise ValueError("git_commit must be a hex commit id (7-64 characters)")
        return text


class RunCost(_Model):
    amount: float | None = Field(None, ge=0)
    currency: str | None = Field(None, max_length=8)
    gpu_hours: float | None = Field(None, ge=0)


class BackendRef(_Model):
    """Where the run executed."""

    id: str | None = Field(None, max_length=64)
    """Compute backend id (``local``, an ``[compute.backends]`` id) when known."""
    kind: str | None = Field(None, max_length=32)
    host: str | None = Field(None, max_length=253)


class FileEntry(_Model):
    """A file stored in the run directory (relative path, size, SHA-256)."""

    path: str = Field(max_length=4096)
    bytes: int = Field(ge=0)
    sha256: str

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        return normalize_sha256(v)


class RunSource(_Model):
    """How the record came to Orange."""

    kind: Literal["import", "executor"] = "import"
    imported_at: datetime | None = None
    original_name: str | None = Field(None, max_length=255)
    """Name of the imported folder (not its full path)."""
    run_json_sha256: str | None = None
    """SHA-256 of the ``run.json`` that came with the import, stored unchanged as
    ``run.source.json`` in the run directory (unknown keys are also kept in ``extra``)."""
    content_sha256: str | None = None
    """Fingerprint of the imported files (sorted path, size, SHA-256): a second import of the same
    files is refused unless the user allows it."""

    @field_validator("run_json_sha256", "content_sha256")
    @classmethod
    def _sha(cls, v: str | None) -> str | None:
        return None if v is None else normalize_sha256(v)


class RunRecord(_Model):
    """``run.json`` (schema version :data:`RUN_RECORD_VERSION`)."""

    schema_version: int = Field(RUN_RECORD_VERSION, ge=1)
    run_id: str
    """Display id, ``R0003``."""
    experiment_id: str
    """Display id, ``E0012``."""
    point_id: str | None = None
    """Research point the run belongs to, if any (``P0007``)."""
    origin: Literal["import", "executor"] = "import"
    status: RunStatus = "unknown"
    spec: RunSpec | None = None
    """The run spec, when the run was described by one."""
    command: list[str] | None = Field(None, max_length=4096)
    """argv as it was run, when known and there is no spec."""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    exit_code: int | None = None
    cost: RunCost | None = None
    provenance: Provenance = Field(default_factory=Provenance)
    backend: BackendRef = Field(default_factory=BackendRef)
    metrics_summary: dict[str, float] = Field(default_factory=dict)
    """Final (or last logged) value per metric name."""
    labels: dict[str, str] = Field(default_factory=dict)
    notes: str | None = Field(None, max_length=20_000)
    files: list[FileEntry] = Field(default_factory=list)
    """Every file stored in the run directory except ``run.json`` itself (``run.source.json``, the
    imported original, included)."""
    source: RunSource = Field(default_factory=RunSource)
    provenance_status: Literal["complete", "partial"] = "partial"
    missing_provenance: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)
    """Keys of an imported ``run.json`` that Orange does not know (kept, never interpreted)."""

    def with_provenance_status(self) -> RunRecord:
        """Copy with ``provenance_status`` / ``missing_provenance`` recomputed."""
        missing = missing_provenance(self)
        return self.model_copy(
            update={"missing_provenance": missing, "provenance_status": "partial" if missing else "complete"}
        )


def missing_provenance(record: RunRecord) -> list[str]:
    """Names from :data:`PROVENANCE_FIELDS` the record does not have (in that order).

    ``git_dirty`` counts as missing when unknown, or when it is true without ``git_dirty_sha256``;
    ``hardware`` when nothing about the machine is known (:meth:`Hardware.has_facts`).
    """
    p = record.provenance
    have = {
        "git_commit": p.git_commit is not None,
        "git_dirty": p.git_dirty is False or (p.git_dirty is True and p.git_dirty_sha256 is not None),
        "config_sha256": p.config_sha256 is not None,
        "env_lock_sha256": p.env_lock_sha256 is not None,
        "data_manifest_sha256": p.data_manifest_sha256 is not None,
        "seeds": bool(p.seeds),
        "hardware": p.hardware is not None and p.hardware.has_facts(),
        "started_at": record.started_at is not None,
        "ended_at": record.ended_at is not None,
        "exit_code": record.exit_code is not None,
    }
    return [name for name in PROVENANCE_FIELDS if not have[name]]


def current_provenance(
    status: Literal["complete", "partial"], missing: Iterable[str]
) -> tuple[Literal["complete", "partial"], list[str]]:
    """A stored provenance status and missing list under today's rule (nothing is rewritten)."""
    names = list(missing)
    kept = [n for n in names if n not in RETIRED_PROVENANCE_FIELDS]
    if len(kept) == len(names):
        return status, kept
    return ("partial" if kept else "complete"), kept


def status_from_exit_code(exit_code: int | None) -> RunStatus:
    if exit_code is None:
        return "unknown"
    return "succeeded" if exit_code == 0 else "failed"
