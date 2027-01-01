"""Payload models of the ``experiment.*`` and ``run.*`` events.

Registered when :mod:`orange_core.experiments.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload
from orange_core.experiments.model import RunMark, StartCheck

__all__ = ["ExperimentCreatedData", "RunBackendData", "RunImportedData", "RunMarkedData"]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class ExperimentCreatedData(BaseModel):
    """``data`` of ``experiment.created``."""

    model_config = _CONFIG

    display_id: str
    """Experiment id (``E0001``)."""
    slug: str = ""
    title: str = ""
    point_id: str | None = None
    dir: str | None = None


class RunBackendData(BaseModel):
    """The compute backend a run was imported from (any subset of the fields)."""

    model_config = _CONFIG

    id: str | None = None
    kind: str | None = None
    host: str | None = None


class RunImportedData(BaseModel):
    """``data`` of ``run.imported``."""

    model_config = _CONFIG

    display_id: str
    """Run id (``R0003``)."""
    experiment_id: str = ""
    point_id: str | None = None
    dir: str = ""
    folder: str = ""
    """Name of the folder it was imported from."""
    import_id: str | None = None
    status: str = "unknown"
    """``succeeded`` / ``failed`` / ``cancelled`` / ``unknown``."""
    exit_code: int | None = None
    started_at: str | None = None
    ended_at: str | None = None
    start_check: StartCheck | None = None
    """Absent without a start time. ``no_zone``: it has no time zone and was read as UTC; ``date_only``: it has no
    minutes; ``impossible``: it is before the year 2000, or the start or the end is later than the import."""
    backend: RunBackendData = Field(default_factory=RunBackendData)
    provenance: str | None = None
    """``complete`` / ``partial``."""
    missing_provenance: list[str] = Field(default_factory=list)
    seeds: dict[str, int] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    ledger_count: int = 0
    content_sha256: str | None = None
    imported_at: str | None = None
    warnings: list[str] = Field(default_factory=list)


class RunMarkedData(BaseModel):
    """``data`` of ``run.marked``."""

    model_config = _CONFIG

    mark: RunMark
    previous: RunMark | None = None
    reason: str | None = None
    experiment_id: str | None = None
    point_id: str | None = None


def register_payloads() -> None:
    from orange_core.experiments import events as ev

    register_payload(ev.EXPERIMENT_CREATED, ExperimentCreatedData)
    register_payload(ev.RUN_IMPORTED, RunImportedData)
    register_payload(ev.RUN_MARKED, RunMarkedData)
