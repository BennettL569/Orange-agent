"""Payload models of the ``venue.*`` events.

Registered when :mod:`orange_core.venues.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload

__all__ = ["VenueImportedData", "VenueProfileChangedData", "VenueTargetData", "VenueTargetsChangedData"]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class VenueImportedData(BaseModel):
    """``data`` of ``venue.imported`` (a rank list imported into ``~/.orange/venues/imports``)."""

    model_config = _CONFIG

    system: str
    edition: str
    count: int
    """Records written by this import."""
    total: int
    """Records in the file after the import."""
    sources: list[str] = Field(default_factory=list)
    license: str | None = None
    retrieved_at: str
    path: str
    """Absolute path of the imports ``.jsonl`` file."""
    warnings: list[str] = Field(default_factory=list)
    """Warning codes."""


class VenueTargetData(BaseModel):
    """One selected venue target."""

    model_config = _CONFIG

    id: str
    """Canonical profile id (``venue/neurips``)."""
    priority: str = "primary"


class VenueTargetsChangedData(BaseModel):
    """``data`` of ``venue.targets_changed``."""

    model_config = _CONFIG

    targets: list[VenueTargetData] = Field(default_factory=list)
    save_threshold: Literal["borderline", "meets"] | None = None
    systems: list[str] = Field(default_factory=list)
    revision: int | None = None


class VenueProfileChangedData(BaseModel):
    """``data`` of ``venue.profile_changed`` (one of the user's own profiles was written or deleted)."""

    model_config = _CONFIG

    layer: Literal["user", "workspace"]
    action: Literal["created", "updated", "imported", "deleted"]
    profile_version: str | None = None
    previous_version: str | None = None
    digest: str | None = None
    """Content digest of the saved profile (16 hex)."""
    file: str = ""
    """File name inside the layer's folder."""


def register_payloads() -> None:
    from orange_core.venues import events as ev

    register_payload(ev.IMPORTED, VenueImportedData)
    register_payload(ev.TARGETS_CHANGED, VenueTargetsChangedData)
    register_payload(ev.PROFILE_CHANGED, VenueProfileChangedData)
