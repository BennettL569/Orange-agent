"""Payload models of the foundation-owned events (``workspace.*``, ``config.changed``).

Registered when :mod:`orange_core.events.foundation` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload

__all__ = [
    "ConfigChangedData",
    "WorkspaceIdChangedData",
    "WorkspaceImportedData",
    "WorkspaceInitializedData",
    "WorkspaceJudgementClaimedData",
    "WorkspaceMigratedData",
    "WorkspaceRolledBackData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class WorkspaceInitializedData(BaseModel):
    """``data`` of ``workspace.initialized`` (written once by ``init_workspace``)."""

    model_config = _CONFIG

    workspace_id: str
    """Stable UUID of the workspace."""
    name: str
    """Project name."""
    locale: str
    """UI locale chosen at init (``en`` / ``zh-CN``)."""
    schema_version: int
    """Workspace format version written into ``orange.toml``."""
    orange_version: str
    """Orange version that created the workspace."""
    git: str | None = None
    """Result of ``git init``: initialized / existing / unavailable / failed / skipped."""


class ConfigChangedData(BaseModel):
    """``data`` of ``config.changed`` (``orange.toml`` saved or reloaded)."""

    model_config = _CONFIG

    changed: list[str]
    """Dotted config keys that changed."""
    source: Literal["api", "file"]
    """``api`` = saved through Orange; ``file`` = a hand edit taken in."""
    name: str | None = None
    """New project name, only when ``project.name`` changed."""


class WorkspaceImportedData(BaseModel):
    """``data`` of ``workspace.imported`` (written once by ``orange import``)."""

    model_config = _CONFIG

    workspace_id: str
    """Id of the imported copy (a new one when this machine knew the archived id)."""
    archive: str
    """File name of the archive imported."""
    orange_version: str
    """Orange version that performed the import."""
    schema_version: int
    """Workspace format version after the import (migrated forward when older)."""
    jobs_marked: list[str]
    """Ids of active jobs marked ``failed`` with ``jobs.needs_restart``."""
    exported_at: str | None = None
    """When the archive was exported (from its manifest)."""
    export_orange_version: str | None = None
    """Orange version that exported the archive."""
    from_workspace_id: str | None = None
    """The archived id, when the import gave the copy a new one."""
    migrated_from: int | None = None
    """Older format version the archive was migrated from."""


class WorkspaceIdChangedData(BaseModel):
    """``data`` of ``workspace.id_changed`` (written by ``orange workspace new-id`` in a copied folder)."""

    model_config = _CONFIG

    workspace_id: str
    """The new id of the copy."""
    from_workspace_id: str
    """The id it was copied with (the original keeps it)."""
    jobs_marked: list[str]
    """Ids of active jobs marked ``failed`` with ``jobs.needs_restart``."""
    orange_version: str
    """Orange version that gave the new id."""


class WorkspaceMigratedData(BaseModel):
    """``data`` of ``workspace.migrated`` (written by ``orange migrate``)."""

    model_config = _CONFIG

    from_: int = Field(alias="from")
    """Format version before the migration."""
    to: int
    """Format version after the migration."""
    steps: list[str]
    """Descriptions of the steps run, in order."""
    orange_version: str
    """Orange version that migrated the workspace."""
    backup: str | None = None
    """File name of the backup archive made before the migration."""


class WorkspaceRolledBackData(BaseModel):
    """``data`` of ``workspace.rolled_back`` (a rollback to an automatic snapshot)."""

    model_config = _CONFIG

    to_commit: str
    """Full git commit sha of the rollback target."""
    to_seq: int
    """Last complete event seq at the target version."""
    before_commit: str
    """Full sha of the snapshot taken before the rollback."""
    effective: list[list[int]]
    """Inclusive ``[start_seq, end_seq]`` ranges of events that stay in effect."""


class WorkspaceJudgementClaimedData(BaseModel):
    """``data`` of ``workspace.judgement_claimed`` (the user says whose the opinions from before the import are)."""

    model_config = _CONFIG

    mine: bool
    """``true``: the user wrote them; ``false``: somebody else did, and they are not used."""


def register_payloads() -> None:
    register_payload("workspace.initialized", WorkspaceInitializedData)
    register_payload("config.changed", ConfigChangedData)
    register_payload("workspace.imported", WorkspaceImportedData)
    register_payload("workspace.id_changed", WorkspaceIdChangedData)
    register_payload("workspace.migrated", WorkspaceMigratedData)
    register_payload("workspace.rolled_back", WorkspaceRolledBackData)
    register_payload("workspace.judgement_claimed", WorkspaceJudgementClaimedData)
