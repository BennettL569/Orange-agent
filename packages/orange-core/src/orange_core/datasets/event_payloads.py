"""Payload models of the ``dataset.*`` events (the dataset registry).

Registered when :mod:`orange_core.datasets.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload

__all__ = ["DatasetCreatedData", "DatasetRehashedData", "DatasetRemovedData", "DatasetUpdatedData"]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class DatasetCreatedData(BaseModel):
    """``data`` of ``dataset.created``."""

    model_config = _CONFIG

    display_id: str
    """Dataset id (``D0001``)."""
    slug: str = ""
    name: str = ""
    kind: Literal["raw", "processed"] = "raw"
    path: str
    """Workspace-relative path (``data/<kind>/<slug>``)."""
    source: str = ""
    license: str = ""
    version: str = ""
    description: str = ""
    citation: str = ""
    files: int = 0
    bytes: int = 0
    sha256: str = ""
    imported: bool = False
    original_name: str | None = None


class DatasetUpdatedData(BaseModel):
    """``data`` of ``dataset.updated``."""

    model_config = _CONFIG

    changed: dict[str, str] = Field(default_factory=dict)
    """Editable fields → their new values."""


class DatasetRehashedData(BaseModel):
    """``data`` of ``dataset.rehashed``."""

    model_config = _CONFIG

    sha256: str
    files: int = 0
    bytes: int = 0
    previous: str = ""


class DatasetRemovedData(BaseModel):
    """``data`` of ``dataset.removed`` (unregistered; the files stay)."""

    model_config = _CONFIG

    path: str


def register_payloads() -> None:
    from orange_core.datasets import events as ev

    register_payload(ev.DATASET_CREATED, DatasetCreatedData)
    register_payload(ev.DATASET_UPDATED, DatasetUpdatedData)
    register_payload(ev.DATASET_REHASHED, DatasetRehashedData)
    register_payload(ev.DATASET_REMOVED, DatasetRemovedData)
