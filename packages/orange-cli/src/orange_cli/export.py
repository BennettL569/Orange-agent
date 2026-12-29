"""``orange export`` helpers: re-exported from :mod:`orange_core.archive`, where export and import live.

Kept so existing imports (``from orange_cli.export import export_workspace``) keep working.
"""

from __future__ import annotations

import logging
from pathlib import Path

from orange_core.archive import (
    EXCLUDED_PATTERNS,
    EXPORT_FORMAT,
    EXPORT_SUFFIX,
    MANIFEST_NAME,
    ExportResult,
    default_export_path,
    export_workspace,
    is_excluded,
)

__all__ = [
    "EXCLUDED_PATTERNS",
    "EXPORT_FORMAT",
    "EXPORT_SUFFIX",
    "MANIFEST_NAME",
    "ExportResult",
    "default_export_path",
    "export_workspace",
    "is_excluded",
]

log = logging.getLogger(__name__)


def project_profiles(root: Path, *, missing: bool) -> list[str] | None:
    """The profiles the project uses that are in the user layer (``missing=False``) or cannot be read
    here (``missing=True``); ``None``: this could not be checked. Called after the export or import is
    done, so a failure here never fails the command. Replays read-only: nothing is modified or
    registered."""
    from orange_core.config import load_project_config
    from orange_core.errors import OrangeError
    from orange_core.events import load_all_slices
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.own import workspace_uses
    from orange_core.workspace import Workspace

    try:
        load_all_slices()
        with Workspace(root, load_project_config(root / "orange.toml"), read_only=True) as ws:
            registry = VenueRegistry.for_workspace(ws)
            ids = {
                ref
                for ref, uses in workspace_uses(ws, registry).items()
                if uses["targets"] or uses["points"] or uses["papers"]
            }
            if missing:
                return sorted(ref for ref in ids if not registry.has(ref))
            return sorted(ref for ref in ids if registry.has(ref) and registry.layer_of(ref) == "user")
    except (OrangeError, OSError, ValueError) as exc:
        log.warning("cannot check the venue profiles of %s: %s", root, exc)
        return None
